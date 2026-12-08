"""Persist Codex research records in local NAOME Protocol archives."""

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import tempfile
import time
from contextlib import ExitStack
from functools import cache
from pathlib import Path

from claim_review import assess, document_at, initial_readings, review, review_correction
from evidence import CONTEXT_KINDS, ID, KINDS, REFUTED_ASSERTION, TARGET_KINDS, has_support, reading_value, record_details
from host_execution import PENDING_SHELL, reconcile_shells
from journal import AWAITING_ARCHIVE, latest_confirmed_receipts, open_journal
from local_paths import CONFIG_DIR, STATE_DIR
from native_checks import NativeChecks
from pinned_evidence import PinnedEvidence
from protocol_cli import DeliveryError, UnsupportedArchiveLayout, archive_command, archive_file, unsupported_archive, wrong_cli
from routing import configured_labs, lab_at, named_lab
from study import check_route, event_context, parent_reference

BRIDGE_ERRORS = (DeliveryError, OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.TimeoutExpired)


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def git_common_dir(directory):
    result = subprocess.run(
        ["git", "-C", str(directory), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True, encoding="utf-8", timeout=1,
    )
    return Path(result.stdout.strip()).resolve() if result.returncode == 0 else None


class Bridge:
    def __init__(self):
        self.config_path = Path(os.environ.get("NAOME_CODEX_CONFIG", str(CONFIG_DIR / "config.json"))).resolve()
        self.config_bytes = self.config_path.read_bytes() if self.config_path.is_file() else None
        self.config = json.loads(self.config_bytes) if self.config_bytes is not None else {}
        self.state = Path(os.environ.get("NAOME_CODEX_STATE", str(STATE_DIR / "journal.sqlite")))
        self.pinned_by_destination = {}
        self.projects = {}
        self.project_names = {}
        self.project_scopes = {}
        if not isinstance(self.config, dict):
            raise ValueError("Naome config.json must contain an object.")
        projects = self.config.get("projects", {})
        if not isinstance(projects, dict):
            raise ValueError("Naome config.json field projects must be an object keyed by project name.")
        for setting in ("provisioning", "search"):
            if setting in self.config and not isinstance(self.config[setting], dict):
                raise ValueError(f"Naome config.json field {setting} must be an object.")
        for name, project in projects.items():
            if not isinstance(project, dict):
                raise ValueError("Each configured Naome project must be an object.")
            if not isinstance(project.get("workspace"), str) or not Path(project["workspace"]).is_absolute():
                raise ValueError(f"Configure an absolute workspace path for Naome project {name}.")
            scope = project.get("archive_scope", name)
            if (not isinstance(scope, str) or not scope or scope in self.projects
                    or name.casefold() in self.project_scopes):
                raise ValueError("Configured Naome project names and archive scopes must be distinct.")
            self.projects[scope] = project
            self.project_names[scope] = name
            self.project_scopes[name.casefold()] = scope
        configured = self.config.get("nao")
        if configured is None:
            executable = shutil.which("nao")
            self.nao = Path(executable).resolve() if executable else Path.home() / ".cargo/bin" / ("nao.exe" if os.name == "nt" else "nao")
        else:
            self.nao = Path(configured)
            if not self.nao.is_absolute():
                raise ValueError("The nao path must be absolute.")

    def project_at(self, cwd):
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not self.projects:
            return None
        location = Path(cwd).resolve()
        repository_at = cache(git_common_dir)
        matched = [name for name, project in self.projects.items()
                   if self.owns_workspace(project, location, repository_at)]
        return matched[0] if len(matched) == 1 else None

    @staticmethod
    def owns_workspace(project, location, repository_at):
        root = Path(project["workspace"]).resolve()
        if root == location:
            return True
        owner = repository_at(root)
        # A nested Git repository is a different workspace.
        return owner == repository_at(location) if owner is not None else root in location.parents

    def open(self):
        return open_journal(self.state)

    def call(self, lab, *args, executable=None, input_text=None, input_bytes=None, after_input=(), timeout=2):
        executable = executable or self.nao
        try:
            with ExitStack() as cleanup:
                if input_text is not None:
                    input_bytes = input_text.encode("utf-8")
                if input_bytes is not None:
                    if os.name == "nt":
                        # Windows removes a delete-on-close file even if the hook is terminated.
                        directory = STATE_DIR / "Inputs"
                        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                        document = cleanup.enter_context(tempfile.NamedTemporaryFile(dir=directory, suffix=".json"))
                        document.write(input_bytes)
                        document.flush()
                        args = (*args, document.name, *after_input)
                        input_bytes = None
                    else:
                        args = (*args, "/dev/stdin", *after_input)
                result = subprocess.run(archive_command(executable, lab, *args), input=input_bytes,
                                        capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise DeliveryError(f"The standalone NAOME Protocol CLI at {executable} is unavailable or timed out.") from error
        if result.returncode:
            try:
                failure = json.loads(result.stderr)
            except ValueError:
                failure = None
            if unsupported_archive(failure) or result.stderr.strip() == b"Error: unsupported archive layout":
                raise UnsupportedArchiveLayout()
            if b"unexpected argument '--db'" in result.stderr:
                raise DeliveryError(wrong_cli(executable))
            raise DeliveryError("NAOME Protocol did not accept the command. Queued records are retained.")
        try:
            return json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError as error:
            raise DeliveryError("NAOME Protocol returned an unreadable response.") from error

    def configured_lab(self, binding):
        scope = binding["project"]
        if scope in self.projects:
            labs, _ = self.project_labs(scope)
            return lab_at(labs, binding["lab"])

    def configured_snapshot(self, binding, *, required=False):
        lab = self.configured_lab(binding)
        if lab is None:
            raise DeliveryError("The selected lab is no longer configured.")
        head = lab["search_head"]
        if head is not None and (not isinstance(head, str) or not ID.fullmatch(head)):
            raise DeliveryError("The selected lab's search_head must be an approved snapshot ID.")
        scope = lab["search_scope"]
        if scope is None:
            scope = binding["project"]
        elif not isinstance(scope, str) or not scope.strip() or "\0" in scope:
            raise ValueError("The selected lab's search_scope must be a nonempty Protocol scope string.")
        if required and head is None:
            raise DeliveryError("The selected lab has no approved search snapshot. Configure its search_head.")
        return head, scope, lab["nao"] or self.nao

    def pinned_evidence(self, binding):
        # A Bridge handles one MCP request or hook. Reuse the same approved inventory within it.
        key = (binding["project"], binding["lab"])
        if key not in self.pinned_by_destination:
            lab = self.configured_lab(binding)
            pinned = None
            if lab and lab["search_head"] is not None:
                pinned = PinnedEvidence(self, binding["lab"], self.configured_snapshot(binding, required=True))
            self.pinned_by_destination[key] = pinned
        return self.pinned_by_destination[key]

    def lab_allowed(self, binding):
        return self.configured_lab(binding) is not None

    @staticmethod
    def route(db, where, parameters):
        # The binding session identifies an enduring journal for a chat and lab.
        # The route supplies the Codex session and its selected destination.
        return db.execute(
            "SELECT b.session, COALESCE(b.project,c.project) AS project, b.lab, t.session AS codex_session, t.turn, "
            "t.lab_name, t.token, t.cwd, c.project AS workspace_project FROM turn_route t "
            "JOIN conversation c ON t.session=c.session LEFT JOIN binding b ON t.destination=b.session "
            f"WHERE t.token IS NOT NULL AND {where}", parameters,
        ).fetchone()

    def turn_binding(self, cwd, session, turn):
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not self.projects or not self.state.is_file():
            return None
        with self.open() as db:
            row = self.route(db, "t.session=? AND t.turn=?", (session, turn))
        if row and row["lab"] and row["workspace_project"] in self.projects:
            location = Path(cwd).resolve()
            if self.owns_workspace(self.projects[row["workspace_project"]], location, git_common_dir):
                return self.resolve_binding(row)

    def shell_invocation(self, cwd, session, call_id):
        # A later turn can collect a running command. Its call ID still identifies the original start.
        if not self.state.is_file():
            return None
        with self.open() as db:
            rows = db.execute("""
                SELECT t.turn,t.cwd FROM turn_route t WHERE t.session=? AND (
                    EXISTS (SELECT 1 FROM tool_start s WHERE s.session=t.destination AND s.turn=t.turn
                            AND s.call_id=? AND s.tool='Bash') OR
                    EXISTS (SELECT 1 FROM entry e WHERE e.session=t.destination AND e.event='tool:'||t.turn||':'||?
                            AND json_extract(e.document,'$.fields.tool_name')='Bash')) LIMIT 2
            """, (session, call_id, call_id)).fetchall()
        if len(rows) == 1:
            return self.turn_binding(cwd, session, rows[0]["turn"])

    def authorized(self, token):
        if not isinstance(token, str) or not self.projects:
            return None
        with self.open() as db:
            row = self.route(db, "t.token=? AND c.active_turn=t.turn", (token,))
        return self.resolve_binding(row)

    def resolve_binding(self, row):
        if row and row["project"] == row["workspace_project"] and row["project"] in self.projects:
            if row["lab"] is None or self.lab_allowed(row):
                return {**dict(row), "project_name": self.project_names[row["project"]]}

    def project_labs(self, scope):
        try:
            return configured_labs(self.projects[scope])
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as error:
            raise ValueError(f"Invalid lab configuration for Naome project {self.project_names[scope]}: {error}") from error

    def project_catalog(self):
        catalog = {}
        for scope, name in self.project_names.items():
            try:
                labs, _ = self.project_labs(scope)
            except ValueError:
                catalog[name] = []
            else:
                catalog[name] = [lab["name"] for lab in labs.values()]
        return catalog

    def read_destination(self, binding, arguments):
        project = binding["project"]
        if "project" in arguments:
            name = arguments["project"]
            if not isinstance(name, str) or name.casefold() not in self.project_scopes:
                raise ValueError("The specified project is not enrolled.")
            project = self.project_scopes[name.casefold()]
        labs, default = self.project_labs(project)
        if "lab" in arguments:
            lab = named_lab(labs, arguments["lab"])
        elif project == binding["project"] and binding["lab"]:
            lab = lab_at(labs, binding["lab"])
        else:
            lab = labs.get(default)
        if not lab:
            raise ValueError("Specify the lab argument for this project.")
        return {"project": project, "project_name": self.project_names[project],
                "lab": lab["path"], "lab_name": lab["name"]}

    def begin_turn(self, project, session, turn, cwd):
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            legacy = db.execute("SELECT project, lab FROM binding WHERE session=?", (session,)).fetchone()
            owner = legacy["project"] if legacy else project
            db.execute("INSERT OR IGNORE INTO conversation(session,project) VALUES (?,?)", (session, owner))
            chat = db.execute("SELECT * FROM conversation WHERE session=?", (session,)).fetchone()
            if chat["project"] != project:
                issue = "This Codex chat is enrolled in a different workspace project."
                self.note_turn(db, session, turn, issue=issue)
                return None, issue
            row = db.execute("SELECT * FROM turn_route WHERE session=? AND turn=?", (session, turn)).fetchone()
            if not row:
                try:
                    labs, default = self.project_labs(project)
                except ValueError as error:
                    issue = str(error)
                    self.note_turn(db, session, turn, issue=issue)
                    return None, issue
                lab = lab_at(labs, chat["default_lab"]) or labs.get(default)
                dest = self.register_destination(db, session, project, lab) if lab else None
                self.note_turn(db, session, turn, dest, lab["name"] if lab else None)
                row = db.execute("SELECT * FROM turn_route WHERE session=? AND turn=?", (session, turn)).fetchone()
            if row["issue"]:
                return None, row["issue"]
            binding = db.execute("SELECT * FROM binding WHERE session=?", (row["destination"],)).fetchone()
            if binding and (binding["project"] != project or not self.lab_allowed(binding)):
                return None, "This turn's workspace lab is no longer configured."
            db.execute("UPDATE turn_route SET cwd=? WHERE session=? AND turn=? AND cwd IS NULL",
                       (str(Path(cwd).resolve()), session, turn))
            if not row["token"]:
                db.execute("UPDATE turn_route SET token=? WHERE session=? AND turn=?",
                           (secrets.token_urlsafe(24), session, turn))
            row = self.route(db, "t.session=? AND t.turn=? AND c.active_turn=t.turn", (session, turn))
        bound = self.resolve_binding(row)
        return bound, None if bound else "This is no longer the active Codex turn."

    @staticmethod
    def register_destination(db, session, project, lab):
        path = lab["path"]
        legacy = db.execute("SELECT project, lab FROM binding WHERE session=?", (session,)).fetchone()
        if legacy and legacy["project"] == project and legacy["lab"] == path:
            return session
        destination = "lab:" + digest([session, path])
        db.execute("INSERT OR IGNORE INTO binding(session,project,lab,token) VALUES (?,?,?,?)",
                   (destination, project, path, destination))
        return destination

    def select_lab(self, binding, name, remember):
        project, session, turn = binding["project"], binding["codex_session"], binding["turn"]
        lab = named_lab(self.project_labs(project)[0], name)
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            active = self.route(db, "t.token=? AND c.active_turn=t.turn", (binding["token"],))
            if not self.resolve_binding(active):
                raise ValueError("The active Codex turn has no valid Naome lab token.")
            destination = self.register_destination(db, session, project, lab)
            if destination != active["session"]:
                captured = db.execute(
                    "SELECT 1 FROM entry WHERE session=? AND json_extract(document, '$.fields.codex_turn')=? LIMIT 1",
                    (active["session"], turn),
                ).fetchone()
                started = db.execute("SELECT 1 FROM tool_start WHERE session=? AND turn=? LIMIT 1",
                                     (active["session"], turn)).fetchone()
                if captured or started:
                    raise ValueError("Select the lab before recording evidence in this turn.")
                db.execute("UPDATE turn_route SET destination=?,lab_name=? WHERE session=? AND turn=?",
                           (destination, lab["name"], session, turn))
            if remember:
                db.execute("UPDATE conversation SET default_lab=? WHERE session=?", (lab["path"], session))
        return self.authorized(binding["token"])

    @staticmethod
    def note_turn(db, session, turn, destination=None, lab_name=None, issue=None):
        inserted = db.execute(
            "INSERT OR IGNORE INTO turn_route(session,turn,destination,lab_name,issue) VALUES (?,?,?,?,?)",
            (session, turn, destination, lab_name, issue),
        ).rowcount
        if inserted:
            db.execute("UPDATE conversation SET active_turn=? WHERE session=?", (turn, session))

    def leave_project(self, session, turn):
        if self.state.is_file():
            with self.open() as db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM conversation WHERE session=?", (session,)).fetchone():
                    self.note_turn(db, session, turn, issue="This turn has no enrolled project.")

    @staticmethod
    def require_lab(lab):
        if not archive_file(lab).is_file():
            raise DeliveryError("The selected laboratory archive is unavailable.")

    def validate_inputs(self, binding, category, inputs):
        if not inputs:
            return {}
        targets = sorted({edge["target"] for edge in inputs})
        placeholders = ",".join("?" for _ in targets)
        with self.open() as db:
            documents = {row[0]: json.loads(row[1]) for row in db.execute(
                f"SELECT e.record,e.document FROM entry e JOIN binding b USING(session) "
                f"WHERE b.project=? AND b.lab=? AND e.record IN ({placeholders})",
                (binding["project"], binding["lab"], *targets),
            )}
        missing = [target for target in targets if target not in documents]
        if missing:
            pinned = self.pinned_evidence(binding)
            for target in missing:
                document = pinned.document(target) if pinned else None
                if document is None:
                    raise ValueError("A typed input needs a confirmed lab receipt or a readable record in its approved scope.")
                documents[target] = document
        for edge in inputs:
            kind = documents[edge["target"]]["kind"]
            if edge["role"] in {"reading", "replacement-reading"}:
                reading_value(documents[edge["target"]])
            allowed = TARGET_KINDS.get(edge["role"])
            if allowed and kind not in allowed:
                raise ValueError(f"The {edge['role']} link cannot point to a {kind} record.")
            if edge["role"] == "evidence" and kind in CONTEXT_KINDS:
                raise ValueError("Cite the evidence behind the assertion as evidence.")
        if category == "claim" and not has_support(inputs, documents):
            raise ValueError("A claim needs supporting evidence beyond a question, plan, claim or notice.")

        return documents

    def enqueue(self, binding, event, category, subject, fields, inputs=(), *, replay_only=False,
                tool_reading=None, benchmark_report=None, payload=None):
        document = {
            "kind": KINDS[category], "subject": subject, "scope": binding["project"],
            "fields": {**fields, "category": category, "codex_session": binding["codex_session"],
                       "event_key": event},
            "inputs": list(inputs),
        }
        session = binding["session"]
        requested_event = event
        research = event.startswith("research:")
        reading = initial_readings(document)[0] if category == "claim" and fields.get("assertion") else None
        reviewed_version = None
        with self.open() as db:
            for attempt in range(4):
                db.execute("BEGIN IMMEDIATE")
                event = requested_event
                check_route(db, binding, active=research)
                call_id = fields.get("tool_call_id") if event.startswith("tool:") else None
                context, basis = event_context(db, binding, category, inputs, call_id, fields.get("tool_name"))
                edges = [{"role": role, "target": parent["record"]} for role, parent in context if parent["record"]]
                pending = [(role, parent["offset"]) for role, parent in context if not parent["record"]]
                old = db.execute("SELECT offset, document FROM entry WHERE session=? AND event=?",
                                 (session, event)).fetchone()
                if research and context:
                    # Preserve retries of entries created before automatic context was part of the identity.
                    if old and not pending:
                        saved = json.loads(old["document"])
                        if saved["inputs"] == [*inputs, *edges]:
                            return old["offset"], saved
                    event = "research:" + digest([event, [(role, parent_reference(parent)) for role, parent in context]])
                    old = db.execute("SELECT offset, document FROM entry WHERE session=? AND event=?",
                                     (session, event)).fetchone()
                if old:
                    saved = json.loads(old["document"])
                    if call_id:
                        identity = ("tool_name", "tool_input_sha256", "tool_response_sha256")
                        if any(saved["fields"].get(k) != fields[k] for k in identity):
                            raise ValueError("This event identity already refers to different content.")
                    elif not research and any(saved["fields"].get(k) != value for k, value in fields.items()):
                        raise ValueError("This event identity already refers to different content.")
                    return old["offset"], saved
                if replay_only:
                    raise ValueError("A direct measurement claim needs an assertion. Use evidence from a derivation for an interpreted result.")
                if reading is None:
                    break
                version = db.execute("PRAGMA data_version").fetchone()[0]
                if version == reviewed_version:
                    try:
                        current_config = self.config_path.read_bytes()
                    except FileNotFoundError:
                        current_config = None
                    if current_config != self.config_bytes:
                        raise ValueError("The research configuration changed during review. Retry with the current configuration.")
                    if notices:
                        raise ValueError("The cited reading has a correction. Review the evidence and cite the replacement.")
                    break
                if attempt == 3:
                    raise DeliveryError("The research journal changed during review. Retry this claim.")
                # Release SQLite before reading Protocol or starting a native check. The next
                # short write transaction rechecks the route, duplicate and concurrent commits.
                db.rollback()
                checked = review(self, db, binding, reading, {"fields": {}, "inputs": []}, self.pinned_evidence(binding))
                reviewed_version, notices = version, checked["notices"]
            document["fields"]["event_key"] = event
            if call_id:
                document["fields"]["context_basis"] = basis
                if context and tool_reading is not None:
                    document["subject"] = tool_reading.get("quantity") or tool_reading["gauge"]
                    document["fields"].update(tool_reading, category="measurement", acquisition="tool_structured_content")
                elif context and basis == "invocation" and benchmark_report is not None:
                    document["subject"], report_fields, payload = benchmark_report
                    document["fields"].update(report_fields, acquisition="tool_structured_content")
                elif context and basis == "invocation" and fields["tool_name"] == "Bash":
                    document["subject"] = "Observed research command"
                    document["fields"]["acquisition"] = "codex_shell"
                db.execute("DELETE FROM tool_start WHERE session=? AND turn=? AND call_id=?",
                           (session, binding["turn"], call_id))
            if not research and "acquisition" not in document["fields"]:
                document["journal_only"] = True
            if fields.get("hook_event") in ("Stop", "Interrupt"):
                outstanding = self.unmatched_starts(db, binding)
                if outstanding:
                    document["fields"]["unmatched_tool_starts"] = outstanding
            document["inputs"].extend(edges)
            body = encode(document)
            offset = db.execute("SELECT COALESCE(MAX(offset)+1,0) FROM entry WHERE session=?",
                                (session,)).fetchone()[0]
            db.execute("INSERT INTO entry(session,offset,event,document) VALUES (?,?,?,?)",
                       (session, offset, event, body))
            if (document["fields"].get("acquisition") == "codex_shell"
                    and "exit_code" not in fields):
                db.execute(PENDING_SHELL)
                db.execute("INSERT INTO pending_shell(session,offset) VALUES (?,?)", (session, offset))
            if payload is not None:
                db.execute("INSERT INTO queued_payload VALUES (?,?,?)", (session, offset, payload))
            db.executemany("INSERT INTO pending_context(session,child,parent,role) VALUES (?,?,?,?)",
                           ((session, offset, parent, role) for role, parent in pending))
        return offset, document

    @staticmethod
    def document(row):
        document = json.loads(row["document"])
        document["fields"]["captured_at"] = row["captured_at"].replace(" ", "T") + "Z"
        # Old queued documents used this field in their content-addressed bytes.
        if "job" in row.keys() and row["job"]:
            document["fields"]["naome_job"] = row["job"]
        return document

    @staticmethod
    def unmatched_starts(db, binding):
        return db.execute("SELECT count(*) FROM tool_start WHERE session=? AND turn=?",
                          (binding["session"], binding["turn"])).fetchone()[0]

    @staticmethod
    def tool_event(db, binding, call_id):
        events = db.execute(
            "SELECT offset,record,document,captured_at,local_rejection FROM entry "
            "WHERE session=? AND event GLOB 'tool:*' AND json_extract(document,'$.fields.tool_call_id')=? LIMIT 2",
            (binding["session"], call_id),
        ).fetchall()
        if len(events) != 1:
            raise ValueError("No unique tool observation for this ID in the selected chat and lab.")
        original = events[0]
        resolved = db.execute("SELECT offset,record,document,captured_at,local_rejection FROM entry "
                              "WHERE session=? AND event=?", (binding["session"], f"shell-result:{original['offset']}")).fetchone()
        return resolved or original

    def archive_tool_event(self, binding, call_id):
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            check_route(db, binding, active=True)
            row = self.tool_event(db, binding, call_id)
            db.execute("UPDATE entry SET document=json_remove(document,'$.journal_only') "
                       "WHERE session=? AND offset=? AND json_extract(document,'$.journal_only')=1",
                       (binding["session"], row["offset"]))
        return self.archive(binding, row["offset"])

    def status(self, binding):
        session = binding["session"]
        with self.open() as db:
            db.execute("BEGIN")
            pending = db.execute(
                "SELECT count(*) FROM entry WHERE session=? AND " + AWAITING_ARCHIVE.format(row="entry"), (session,),
            ).fetchone()[0]
            record = db.execute(
                "SELECT record FROM entry WHERE session=? AND record IS NOT NULL ORDER BY offset DESC LIMIT 1",
                (session,),
            ).fetchone()
            progress = {"pending_local": pending, "local_record": record[0] if record else None}
            rejected = db.execute("SELECT count(*) FROM entry WHERE session=? AND local_rejection IS NOT NULL",
                                  (session,)).fetchone()[0]
            if rejected:
                progress["rejected_local"] = rejected
            unmatched = self.unmatched_starts(db, binding)
            if unmatched:
                progress["unmatched_tool_starts"] = unmatched
            destinations = self.pending_destinations(db, binding)
            progress["chat_pending_reviews"] = db.execute(
                "SELECT count(*) FROM pending_review p JOIN binding b USING(session) WHERE b.project=? "
                "AND p.session IN (SELECT destination FROM turn_route WHERE session=? UNION SELECT ?)",
                (binding["project"], binding["codex_session"], binding["codex_session"])).fetchone()[0]
            progress["chat_pending_local"] = sum(row["pending_local"] for row in destinations)
        return progress

    def recent_research(self, binding, limit):
        """List locally acknowledged Codex research receipts for this project and lab."""
        self.require_lab(binding["lab"])
        with self.open() as db:
            rows = latest_confirmed_receipts(db, binding["project"], binding["lab"], limit)
            receipts = []
            for row in rows:
                document = json.loads(row["document"])
                fields = document["fields"]
                receipts.append({
                    "record_id": row["record"], "title": document["subject"],
                    "category": fields["category"],
                    "captured_at": row["captured_at"].replace(" ", "T") + "Z",
                    "summary": fields.get("summary"), "sources": fields.get("sources", []),
                    **{name: fields[name] for name in ("benchmark", "artifact", "evaluation") if name in fields},
                    **record_details(document),
                    **({"review": review(self, db, binding, row["record"], document, self.pinned_evidence(binding))} if document["kind"] == "claim" else {}),
                })
        return receipts

    def archive(self, binding, offset=None, budget=2, *, checked_difference=False):
        """Deposit queued evidence and return the receipt when a specific offset was requested."""
        session = binding["session"]
        with self.open() as db:
            if offset is None:
                offsets = [row[0] for row in db.execute(
                    "SELECT offset FROM entry WHERE session=? AND " + AWAITING_ARCHIVE.format(row="entry")
                    + " ORDER BY offset LIMIT 16", (session,))]
            else:
                offsets = [offset]
            result = {}
            deadline = time.monotonic() + budget
            for position in offsets:
                if time.monotonic() >= deadline:
                    break
                # A parent's acknowledgment atomically fills the child's inputs and removes its pending links.
                row = db.execute("SELECT entry.*, (SELECT bytes FROM queued_payload p WHERE p.session=entry.session "
                                 "AND p.offset=entry.offset) AS payload FROM entry "
                                 "WHERE session=? AND offset=? AND " + AWAITING_ARCHIVE.format(row="entry") + " AND NOT EXISTS "
                                 "(SELECT 1 FROM pending_context WHERE session=entry.session AND child=entry.offset)",
                                 (session, position)).fetchone()
                if row is None:
                    continue
                lab = self.configured_lab(binding)
                if not lab:
                    result["local_retry"] = "The original lab is no longer configured."
                    break
                try:
                    self.require_lab(lab["path"])
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    document = self.document(row)
                    assertion = document["fields"].get("assertion", {})
                    if document["kind"] == "claim" and "difference_above" in assertion and not checked_difference:
                        reading, = initial_readings(document)
                        observed = document_at(db, binding, reading)
                        if observed is None:
                            pin = self.pinned_evidence(binding)
                            observed = pin.document(reading) if pin else None
                        if observed is None:
                            raise DeliveryError("The queued claim is waiting for its exact reading.")
                        if not NativeChecks(self, binding, deadline).difference(assertion, reading_value(observed)):
                            with db:
                                db.execute("UPDATE entry SET local_rejection=? WHERE session=? AND offset=? AND record IS NULL",
                                           (REFUTED_ASSERTION, session, position))
                            result["local_rejection"] = REFUTED_ASSERTION
                            continue
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                    payload = row["payload"]
                    if payload is not None:
                        artifact = document["fields"]["artifact"]
                        descriptor = self.call(lab["path"], "capture", executable=lab["nao"], input_bytes=payload,
                                               after_input=(artifact.get("media_type", "application/json"),),
                                               timeout=min(1.5, remaining))
                        if not isinstance(descriptor, str) or not ID.fullmatch(descriptor):
                            raise DeliveryError("NAOME did not acknowledge the research artifact.")
                        artifact["descriptor"] = descriptor
                        document["inputs"].append({"role": "payload", "target": descriptor})
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                    record = self.call(lab["path"], "put", executable=lab["nao"], input_text=encode(document),
                                       timeout=min(1.5, remaining))
                    if not isinstance(record, str) or not ID.fullmatch(record):
                        raise DeliveryError("NAOME did not acknowledge the local record.")
                except UnsupportedArchiveLayout as error:
                    result["local_retry"] = str(error)
                    break
                except DeliveryError as error:
                    result["local_retry"] = str(error)
                    continue
                with db:
                    document["fields"].pop("captured_at")
                    db.execute("UPDATE entry SET record=?, document=? WHERE session=? AND offset=? AND record IS NULL",
                               (record, encode(document) if payload is not None else row["document"], session, position))
                    if payload is not None:
                        db.execute("DELETE FROM queued_payload WHERE session=? AND offset=?", (session, position))
            if offset is not None:
                saved = db.execute(
                    "SELECT record,document,local_rejection,(SELECT count(*) FROM entry pending "
                    "WHERE pending.session=e.session AND " + AWAITING_ARCHIVE.format(row="pending") + ") AS pending_local "
                    "FROM entry e WHERE e.session=? AND e.offset=?", (session, offset),
                ).fetchone()
                result.update(local_record=saved["record"], document=json.loads(saved["document"]),
                              pending_local=saved["pending_local"])
                if saved["local_rejection"] is not None:
                    result["local_rejection"] = saved["local_rejection"]
                if saved["record"] is not None or saved["local_rejection"] is not None:
                    result.pop("local_retry", None)
        return result

    @staticmethod
    def pending_destinations(db, binding):
        session = binding["codex_session"]
        return db.execute(
            "SELECT b.session, b.project, b.lab, count(*) AS pending_local "
            "FROM binding b JOIN entry e USING(session) "
            "WHERE b.project=? AND " + AWAITING_ARCHIVE.format(row="e") + " "
            "AND b.session IN (SELECT destination FROM turn_route WHERE session=? UNION SELECT ?) "
            "GROUP BY b.session, b.project, b.lab ORDER BY b.session", (binding["project"], session, session),
        ).fetchall()

    def finish_review(self, binding, identifier, category, deadline=None):
        if category == "correction":
            return review_correction(self, binding, identifier, deadline)
        with self.open() as db:
            work = db.execute("SELECT generation FROM pending_review WHERE session=? AND record=?",
                              (binding["session"], identifier)).fetchone()
        result = assess(self, binding, identifier, deadline=deadline)
        snapshot = self.pinned_evidence(binding)
        if work and not (snapshot and snapshot.retry):
            with self.open() as db:
                db.execute("DELETE FROM pending_review WHERE session=? AND record=? AND generation IS ?",
                           (binding["session"], identifier, work[0]))
        return {"review": result}

    def flush(self, binding):
        """Retry this chat's accepted records using their original lab."""
        with self.open() as db:
            reconcile_shells(self, db, binding)
            destinations = [row for row in self.pending_destinations(db, binding) if self.lab_allowed(row)]
        destinations.sort(key=lambda row: row["session"] != binding["session"])
        deadline = time.monotonic() + 2
        progress = {}
        for destination in destinations:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            local = self.archive(destination, budget=remaining)
            for state in ("local_retry", "local_rejection"):
                if state in local:
                    progress[state] = local[state]
        with self.open() as db:
            reviews = db.execute(
                "SELECT p.*, b.project, b.lab FROM pending_review p JOIN binding b USING(session) WHERE b.project=? "
                "AND p.session IN (SELECT destination FROM turn_route WHERE session=? UNION SELECT ?) ORDER BY p.rowid LIMIT 8",
                (binding["project"], binding["codex_session"], binding["codex_session"])).fetchall()
        for row in reviews:
            if time.monotonic() >= deadline:
                break
            if self.lab_allowed(row):
                try:
                    self.finish_review(row, row["record"], row["category"], deadline)
                except (DeliveryError, ValueError, OSError, sqlite3.Error, KeyError, TypeError):
                    progress["review_retry"] = "A confirmed record is waiting for claim review."
        return {**self.status(binding), **progress}
