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

import receipt_snapshots
import wire_json
from acquisition import MAX_SOURCES
from claim_review import document_at, documents_at, finish_review, initial_readings, linked, review
from evidence import (
    CONTEXT_KINDS, ID, KINDS, REFUTED_ASSERTION, TARGET_KINDS, assertion_statement, bind_assertion,
    has_support, reading_value, record_details, scalar_agrees,
)
from journal import (
    AWAITING_ARCHIVE, FINDING_ROOT, PENDING_FINDINGS, PENDING_RECORDS, RECEIPT_ROOT, insert_entry,
    latest_confirmed_receipts, open_journal, prior_entry,
)
from local_paths import CONFIG_DIR, STATE_DIR, data_root
from runtime_install import cached_runtime, runtime_ready
from native_checks import NativeChecks
from pinned_evidence import PinnedEvidence
from protocol_cli import (
    ArchiveUnavailable, DeliveryError, ProtocolError, UnsupportedArchiveLayout, UnsupportedRuntime, archive_file, assessment_frames,
    RUNTIME_QUERY, check_impact, check_runtime, response_data, wrong_cli,
)
from protocol_capture import archive_access, check_configuration, deliver_native, deposit
from research_card import reviewed_content
from research_privacy import check_research_bytes, check_research_input
from routing import SharedLab, configured_labs, lab_at, named_lab
from study import check_route, event_context, parent_reference, route_state, split_parents
from workspace import automatic_matches, directory_id, git_common_dir, workspace_root

BRIDGE_ERRORS = (DeliveryError, OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.TimeoutExpired)


def encode(value):
    return wire_json.dumps(value, sort_keys=True)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


class Bridge:
    def __init__(self, *, read_only=False):
        self.read_only = read_only
        self.config_path = Path(os.environ.get("NAOME_CODEX_CONFIG", str(CONFIG_DIR / "config.json"))).resolve()
        self.config_bytes = self.config_path.read_bytes() if self.config_path.is_file() else None
        self.config = json.loads(self.config_bytes) if self.config_bytes is not None else {}
        self.state = Path(os.environ.get("NAOME_CODEX_STATE", str(STATE_DIR / "journal.sqlite")))
        self.pinned_by_destination = {}
        self.shared_labs = {}
        self.setup_issue = None
        self.runtimes = {}
        self.difference_rules = {}
        self.projects = {}
        self.project_names = {}
        self.project_scopes = {}
        if not isinstance(self.config, dict):
            raise ValueError("Naome config.json must contain an object.")
        self.recording_paused = self.config.get("recording_paused", False)
        self.allow_download = self.config.get("allow_download", False)
        for setting in ("recording_paused", "allow_download"):
            if type(getattr(self, setting)) is not bool:
                raise ValueError(f"{setting} must be true or false.")
        self.approved_workspaces = self.workspace_paths("approved_workspaces")
        self.exclusions = self.workspace_paths("excluded_workspaces")
        projects = self.config.get("projects", {})
        if not isinstance(projects, dict):
            raise ValueError("Naome config.json field projects must be an object keyed by project name.")
        for setting in ("provisioning", "search"):
            if setting in self.config and not isinstance(self.config[setting], dict):
                raise ValueError(f"Naome config.json field {setting} must be an object.")
        self.managed_archives = {}
        for name, project in projects.items():
            if not isinstance(project, dict):
                raise ValueError("Each configured Naome project must be an object.")
            if not isinstance(project.get("workspace"), str) or not Path(project["workspace"]).is_absolute():
                raise ValueError(f"Configure an absolute workspace path for Naome project {name}.")
            for setting in ("recording_paused", "shared_research"):
                if setting in project and type(project[setting]) is not bool:
                    raise ValueError(f"{setting} must be true or false in project {name}.")
            if "workspace_identity" in project and not self.valid_identity(project["workspace_identity"]):
                raise ValueError("Invalid approved workspace identity.")
            if "managed_archive" in project:
                path, archive = project.get("lab"), project["managed_archive"]
                if (not isinstance(path, str) or not Path(path).is_absolute() or "labs" in project
                        or not isinstance(archive, dict) or type(archive.get("private_runtime")) is not bool
                        or not isinstance(archive.get("nao"), str) or not Path(archive["nao"]).is_absolute()
                        or not self.valid_identity(archive.get("directory_identity"))
                        or type(archive.get("initializing", False)) is not bool
                        or (not archive.get("initializing") and not self.valid_identity(archive.get("archive_identity")))):
                    raise ValueError("Restore the original managed lab configuration.")
                if archive["private_runtime"] and Path(archive["nao"]) != cached_runtime(data_root(self)):
                    raise ValueError("Restore this lab's pinned Protocol runtime configuration.")
                if path in self.managed_archives or project.get("shared_research"):
                    raise ValueError("Managed archives are private to the approved workspace.")
                self.managed_archives[path] = archive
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
        self.bundled = (Path(__file__).parent / "runtime").is_dir()
        self.use_private_runtime = ("nao" not in self.config and (self.bundled or not self.nao.is_file()))

    def workspace_paths(self, field):
        paths = self.config.get(field, [])
        if not isinstance(paths, list) or not all(isinstance(s, str) and Path(s).is_absolute() for s in paths):
            raise ValueError(f"{field} must contain absolute paths.")
        return {Path(path).resolve() for path in paths}

    @staticmethod
    def valid_identity(value):
        return (isinstance(value, list) and len(value) == 3 and all(type(i) is int for i in value[:2])
                and isinstance(value[2], (str, int, float, type(None))))

    def can_share(self, source, target):
        return source == target or (self.projects[source].get("shared_research") is True
                                    and self.projects[target].get("shared_research") is True
                                    and not self.excluded(Path(self.projects[target]["workspace"]).resolve()))

    def paused(self, project):
        return self.recording_paused or self.projects[project].get("recording_paused") is True

    def excluded(self, path):
        return any(path.is_relative_to(root) for root in self.exclusions)

    def matching_projects(self, location, *, descendants=False):
        if self.exclusions and (self.excluded(location) or self.excluded(workspace_root(location))):
            return []
        repository_at = cache(git_common_dir)
        manual = [name for name, project in self.projects.items() if "workspace_identity" not in project
                  and self.owns_workspace(project, location, repository_at)]
        matches = manual + automatic_matches(self.projects, location, descendants=descendants)
        return [key for key in matches if not self.excluded(Path(self.projects[key]["workspace"]).resolve())]

    def project_at(self, cwd):
        if not isinstance(cwd, str) or not Path(cwd).is_absolute() or not self.projects:
            return None
        matched = self.matching_projects(Path(cwd).resolve(), descendants=True)
        return matched[0] if len(matched) == 1 else None

    @staticmethod
    def owns_workspace(project, location, repository_at):
        root = Path(project["workspace"]).resolve()
        if root == location:
            return True
        owner = repository_at(root)
        # A nested Git repository is a different workspace.
        if owner is not None:
            return owner == repository_at(location)
        return root in location.parents and repository_at(location) is None

    def open(self, *, read_only=False):
        return open_journal(self.state, read_only=read_only or self.read_only)

    def configuration_current(self):
        try:
            return self.config_path.read_bytes() == self.config_bytes
        except FileNotFoundError:
            return self.config_bytes is None

    def capabilities(self, lab, executable=None):
        executable = executable or self.nao
        if executable not in self.runtimes:
            if (Path(executable).parent.parent == data_root(self) / "Runtime"
                    and (Path(executable) != cached_runtime(data_root(self)) or not runtime_ready(Path(executable)))):
                raise ArchiveUnavailable("The pinned Protocol runtime must be restored before delivery.")
            try:
                report = self.call(lab, *RUNTIME_QUERY, executable=executable)
            except (ArchiveUnavailable, UnsupportedArchiveLayout):
                raise
            except DeliveryError as error:
                raise UnsupportedRuntime(wrong_cli(executable)) from error
            check_runtime(report, executable)
            self.runtimes[executable] = report
        return self.runtimes[executable]

    def call(self, lab, *args, executable=None, data=None, input_bytes=None, after_input=(), timeout=2,
             database=None, reports=None):
        executable = executable or self.nao
        if args != RUNTIME_QUERY:
            runtime = self.capabilities(lab, executable)
        command = " ".join(args[:2]) if args[0] in ("science", "capture", "recover", "custody") else args[0]
        if command == "show" and "--output" in args:
            command = "show --output"
        if command == "custody append" and "--linear" in args:
            command = "custody append --linear"
        db_path = archive_file(lab) if database is None else database
        try:
            with ExitStack() as cleanup:
                if data is not None:
                    input_bytes = wire_json.dumps(data).encode("utf-8")
                if input_bytes is not None and command != "assess-session":
                    if args[0] not in ("capture", "blob"):
                        # Protocol accepts JSON on stdin. Binary commands open a file instead.
                        args = (*args, "-", *after_input)
                    elif os.name == "nt":
                        # Keep binary inputs delete-on-close even if the server is terminated.
                        directory = STATE_DIR / "Inputs"
                        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                        document = cleanup.enter_context(tempfile.NamedTemporaryFile(dir=directory))
                        document.write(input_bytes)
                        document.flush()
                        args = (*args, document.name, *after_input)
                        input_bytes = None
                    else:
                        args = (*args, "/dev/stdin", *after_input)
                result = subprocess.run([str(executable), "--db", str(db_path), "--full-ids", *args],
                                        input=input_bytes, capture_output=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as error:
            if command == "assess-session" and isinstance(error, subprocess.TimeoutExpired):
                return assessment_frames(error.stdout or b"", input_bytes.count(b"\n"), interrupted="timeout")
            raise ArchiveUnavailable(f"The standalone NAOME Protocol CLI at {executable} is unavailable or timed out.") from error
        if command == "assess-session" and (not result.returncode or result.stdout):
            return assessment_frames(result.stdout, input_bytes.count(b"\n"),
                                     interrupted="process_failed" if result.returncode else None)
        if result.returncode:
            try:
                failure = wire_json.loads(result.stderr)
            except ValueError:
                failure = None
            if isinstance(failure, dict) and failure.get("code") == "unsupported_archive_schema":
                raise UnsupportedArchiveLayout(source=database is not None)
            if args == RUNTIME_QUERY:
                raise UnsupportedRuntime(wrong_cli(executable))
            if isinstance(failure, dict) and isinstance(failure.get("code"), str):
                raise ProtocolError(failure)
            raise DeliveryError("NAOME Protocol did not accept the command. Queued records are retained.")
        try:
            value = wire_json.loads(result.stdout) if result.stdout.strip() else None
        except ValueError as error:
            raise DeliveryError("NAOME Protocol returned an unreadable response.") from error
        data = response_data(value, command, reports)
        if command == "impact":
            check_impact(args, data, value, runtime["assessment_limits"])
        return data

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
        # A Bridge handles one MCP request. Reuse the same approved inventory within it.
        key = (binding["project"], binding["lab"])
        if key not in self.pinned_by_destination:
            lab = self.configured_lab(binding)
            pinned = None
            if lab and lab["search_head"] is not None:
                pinned = PinnedEvidence(self, binding["lab"], self.configured_snapshot(binding, required=True))
            self.pinned_by_destination[key] = pinned
        return self.pinned_by_destination[key]

    def shared_lab(self, binding):
        key = (binding["project"], binding["lab"])
        if key not in self.shared_labs:
            self.shared_labs[key] = SharedLab(self, binding)
        return self.shared_labs[key]

    def lab_allowed(self, binding):
        return self.configured_lab(binding) is not None

    @staticmethod
    def active_route(db, where, parameters):
        # The binding session identifies an enduring journal for a chat and lab.
        # The route supplies the Codex session and its selected destination.
        return db.execute(
            "SELECT b.session, COALESCE(b.project,c.project) AS project, b.lab, t.session AS codex_session, t.turn, "
            "t.lab_name, t.token, t.cwd, c.project AS workspace_project FROM turn_route t "
            "JOIN conversation c ON t.session=c.session LEFT JOIN binding b ON t.destination=b.session "
            f"WHERE c.active_turn=t.turn AND t.token IS NOT NULL AND {where}", parameters,
        ).fetchone()

    def turn_directory(self, session, turn):
        if self.state.is_file():
            with self.open(read_only=True) as db:
                row = db.execute("SELECT cwd FROM turn_route WHERE session=? AND turn=?", (session, turn)).fetchone()
                return row["cwd"] if row else None

    def authorized(self, token):
        if not isinstance(token, str) or not self.projects:
            return None
        with self.open() as db:
            row = self.active_route(db, "t.token=?", (token,))
        return self.resolve_binding(row)

    def resolve_binding(self, row):
        if row and row["project"] == row["workspace_project"] and row["project"] in self.projects:
            if row["lab"] is None or self.lab_allowed(row):
                return {**dict(row), "project_name": self.project_names[row["project"]]}

    def project_labs(self, scope):
        try:
            project = self.projects[scope]
            labs, default = configured_labs(project)
            archive = project.get("managed_archive")
            if archive is None and ("workspace_identity" in project or project.get("managed")):
                raise ValueError("This project needs its original profile and reader. Its archive and queue are retained.")
            for lab in labs.values():
                if archive:
                    if lab["path"] != project["lab"]:
                        raise ValueError("The managed lab directory changed.")
                    lab["nao"] = archive["nao"]
                elif lab["path"] in self.managed_archives:
                    raise ValueError("A managed lab is private to its approved workspace.")
            return labs, default
        except (KeyError, TypeError, ValueError, OSError, RuntimeError) as error:
            raise ValueError(f"Invalid lab configuration for Naome project {self.project_names[scope]}: {error}") from error

    def read_destination(self, binding, arguments):
        project = binding["project"]
        if "project" in arguments:
            name = arguments["project"]
            if not isinstance(name, str) or name.casefold() not in self.project_scopes:
                raise ValueError("The specified project is not enrolled. Use research_status to check the active "
                                 "workspace's project name before retrying. Folder names can differ.")
            project = self.project_scopes[name.casefold()]
            if not self.can_share(binding["project"], project):
                raise ValueError("Cross-project research needs explicit sharing in both projects.")
        labs, default = self.project_labs(project)
        if "lab" in arguments:
            lab = named_lab(labs, arguments["lab"])
        elif project == binding["project"] and binding["lab"]:
            lab = lab_at(labs, binding["lab"])
        else:
            lab = labs.get(default)
        if not lab:
            raise ValueError("Specify the lab argument for this project.")
        if project != binding["project"] and lab["path"] != binding["lab"]:
            raise ValueError("Cross-project research requires an explicitly shared lab.")
        return {**binding, "project": project, "project_name": self.project_names[project],
                "lab": lab["path"], "lab_name": lab["name"]}

    @staticmethod
    def stale_turn(db, session, turn, started):
        active = db.execute("SELECT t.started_at FROM conversation c JOIN turn_route t USING(session) "
                            "WHERE c.session=? AND t.turn=c.active_turn AND t.turn!=?", (session, turn)).fetchone()
        return active and active[0] is not None and (started is None or started <= active[0])

    def begin_read(self, project, session, turn, cwd, started):
        """Use a saved selection or the current default without registering the read."""
        cwd = str(Path(cwd).resolve())
        with self.open(read_only=True) as db:
            db.execute("BEGIN")
            row = self.active_route(db, "t.session=? AND t.turn=?", (session, turn))
            if row:
                if row["workspace_project"] != project or row["cwd"] != cwd:
                    raise ValueError("The workspace changed during this Codex turn.")
                binding = self.resolve_binding(row)
                if binding is None:
                    raise ValueError("This turn's workspace lab is no longer configured.")
            else:
                chat = db.execute("SELECT * FROM conversation WHERE session=?", (session,)).fetchone()
                retired = db.execute("SELECT 1 FROM turn_route WHERE session=? AND turn=?", (session, turn)).fetchone()
                if retired or self.stale_turn(db, session, turn, started):
                    raise ValueError("This is no longer the active Codex turn.")
                if chat and chat["project"] != project:
                    raise ValueError("This Codex chat is enrolled in a different workspace project.")
                labs, default = self.project_labs(project)
                lab = (lab_at(labs, chat["default_lab"]) if chat else None) or labs.get(default)
                path = lab["path"] if lab else None
                binding = {"session": self.destination(session, path) if lab else None, "project": project,
                           "project_name": self.project_names[project], "lab": path,
                           "lab_name": lab["name"] if lab else None, "turn": turn,
                           "codex_session": session, "cwd": cwd, "token": None}
            binding["read_context"] = {"project": project, "lab": binding["lab"], "started": started,
                                       "route": route_state(db, session),
                                       "configuration": hashlib.sha256(self.config_bytes or b"").digest()}
        return binding

    def begin_turn(self, project, session, turn, cwd, started=None):
        # A stale enrollment cannot authorize creating a journal or changing its routes.
        labs, default = self.project_labs(project)
        with self.open() as db:
            # Reuse an existing route when a write retries in the same turn.
            row = self.active_route(db, "t.session=? AND t.turn=?", (session, turn))
            if row:
                if row["workspace_project"] != project or Path(row["cwd"] or "") != Path(cwd).resolve():
                    raise ValueError("The workspace changed during this Codex turn.")
                binding = self.resolve_binding(row)
                return binding, None if binding else "This turn's workspace lab is no longer configured."
            db.execute("BEGIN IMMEDIATE")
            db.execute("INSERT OR IGNORE INTO conversation(session,project) VALUES (?,?)", (session, project))
            chat = db.execute("SELECT * FROM conversation WHERE session=?", (session,)).fetchone()
            if self.stale_turn(db, session, turn, started):
                return None, "This is no longer the active Codex turn."
            if chat["project"] != project:
                issue = "This Codex chat is enrolled in a different workspace project."
                self.note_turn(db, session, turn, issue=issue, started=started)
                return None, issue
            row = db.execute("SELECT * FROM turn_route WHERE session=? AND turn=?", (session, turn)).fetchone()
            if not row:
                lab = lab_at(labs, chat["default_lab"]) or labs.get(default)
                dest = self.register_destination(db, session, project, lab) if lab else None
                self.note_turn(db, session, turn, dest, lab["name"] if lab else None, started=started)
                row = db.execute("SELECT * FROM turn_route WHERE session=? AND turn=?", (session, turn)).fetchone()
            location = Path(cwd).resolve()
            if row["cwd"] and Path(row["cwd"]) != location:
                raise ValueError("The workspace changed during this Codex turn.")
            if row["issue"]:
                return None, row["issue"]
            binding = db.execute("SELECT * FROM binding WHERE session=?", (row["destination"],)).fetchone()
            if binding and (binding["project"] != project or not self.lab_allowed(binding)):
                return None, "This turn's workspace lab is no longer configured."
            db.execute("UPDATE turn_route SET cwd=COALESCE(cwd,?),token=? WHERE session=? AND turn=?",
                       (str(location), row["token"] or secrets.token_urlsafe(24), session, turn))
            row = self.active_route(db, "t.session=? AND t.turn=?", (session, turn))
        bound = self.resolve_binding(row)
        return bound, None if bound else "This is no longer the active Codex turn."

    @staticmethod
    def destination(session, lab):
        return "lab:" + digest([session, lab])

    def register_destination(self, db, session, project, lab):
        path = lab["path"]
        destination = self.destination(session, path)
        db.execute("INSERT OR IGNORE INTO binding(session,project,lab,token) VALUES (?,?,?,?)",
                   (destination, project, path, destination))
        return destination

    def select_lab(self, binding, name, remember):
        project, session, turn = binding["project"], binding["codex_session"], binding["turn"]
        lab = named_lab(self.project_labs(project)[0], name)
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            active = self.active_route(db, "t.token=?", (binding["token"],))
            if not self.resolve_binding(active):
                raise ValueError("This is no longer the active Codex turn.")
            destination = self.register_destination(db, session, project, lab)
            if destination != active["session"]:
                captured = db.execute(
                    "SELECT 1 FROM entry WHERE session=? AND json_extract(document, '$.fields.codex_turn')=? LIMIT 1",
                    (active["session"], turn),
                ).fetchone()
                if captured:
                    raise ValueError("Select the lab before recording evidence in this turn.")
                db.execute("UPDATE turn_route SET destination=?,lab_name=? WHERE session=? AND turn=?",
                           (destination, lab["name"], session, turn))
            if remember:
                db.execute("UPDATE conversation SET default_lab=? WHERE session=?", (lab["path"], session))
        return self.authorized(binding["token"])

    @staticmethod
    def note_turn(db, session, turn, destination=None, lab_name=None, issue=None, started=None):
        inserted = db.execute(
            "INSERT OR IGNORE INTO turn_route(session,turn,destination,lab_name,issue,started_at) VALUES (?,?,?,?,?,?)",
            (session, turn, destination, lab_name, issue, started),
        ).rowcount
        if inserted:
            db.execute("UPDATE conversation SET active_turn=? WHERE session=?", (turn, session))

    def require_lab(self, lab, *, allow_initializing=False):
        """Return the verified archive path. Diagnostics may also accept unfinished setup."""
        managed = self.managed_archives.get(str(lab))
        initializing = managed and managed.get("initializing")
        if managed:
            directory = Path(lab)
            if directory.is_symlink() or not directory.is_dir() or directory_id(directory) != managed["directory_identity"]:
                raise ArchiveUnavailable("The original managed lab is unavailable. Its queue is retained.")
            if self.setup_issue or (initializing and not allow_initializing):
                raise ArchiveUnavailable(self.setup_issue or "Managed lab setup has not completed.")
        path = archive_file(lab)
        if path.is_file():
            if managed and (path.is_symlink() or directory_id(path) != managed.get("archive_identity")):
                raise ArchiveUnavailable("The managed archive was replaced. Restore the original to resume delivery.")
        elif not initializing:
            raise ArchiveUnavailable("The selected laboratory archive is unavailable.")
        return None if initializing else path

    def validate_inputs(self, db, binding, category, inputs, read_external=None):
        if not inputs:
            return {}
        targets = sorted({edge["target"] for edge in inputs})
        documents = documents_at(db, binding, targets)
        missing = [target for target in targets if target not in documents]
        if missing:
            if read_external is None:
                pinned = self.pinned_evidence(binding)
                read_external = pinned.document if pinned else None
            for target in missing:
                document = read_external(target) if read_external else None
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

    @staticmethod
    def research_document(binding, event, category, subject, fields, inputs=()):
        check_research_input((subject, fields, inputs))
        return {
            "kind": KINDS[category], "subject": subject, "scope": binding["project"],
            "fields": {**fields, "category": category, "codex_session": binding["codex_session"],
                       "event_key": event},
            "inputs": list(inputs),
        }

    def enqueue(self, db, binding, event, category, subject, fields, inputs=(), *, replay_only=False, payload=None):
        document = self.research_document(binding, event, category, subject, fields, inputs)
        session = binding["session"]
        requested_event = event
        reading = initial_readings(document)[0] if category == "claim" and fields.get("assertion") else None
        reviewed_version, notices = None, []
        with db:
            for attempt in range(4):
                db.execute("BEGIN IMMEDIATE")
                event = requested_event
                check_route(db, binding)
                check_configuration(self)
                context = event_context(db, binding, category, inputs)
                edges, pending = split_parents(context)
                if context:
                    event = "research:" + digest([event, [(role, parent_reference(parent)) for role, parent in context]])
                old = prior_entry(db, session, event)
                if old:
                    return old["offset"]
                if replay_only:
                    raise ValueError("A direct measurement claim needs an assertion. Use evidence from a derivation for an interpreted result.")
                if reading is None:
                    break
                version = db.execute("PRAGMA data_version").fetchone()[0]
                if version == reviewed_version:
                    if not self.configuration_current():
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
            document["inputs"].extend(edges)
            return insert_entry(db, session, event, encode(document), pending, payload)

    @staticmethod
    def document(row):
        document = wire_json.loads(row["document"])
        document["fields"]["captured_at"] = row["captured_at"].replace(" ", "T") + "Z"
        return document

    @staticmethod
    def pending_records(db, binding):
        return db.execute("SELECT COUNT(*)" + PENDING_RECORDS, (binding["project"], binding["lab"])).fetchone()[0]

    @staticmethod
    def pending_findings(db, binding):
        return db.execute("SELECT COUNT(*) FROM (SELECT DISTINCT e.session, substr(e.event,1,length('research:finding:')+64)"
                          + PENDING_FINDINGS + " AND " + FINDING_ROOT + ")",
                          (binding["project"], binding["lab"])).fetchone()[0]

    def retry_pending(self, db, binding, *, include_turn=False, findings_only=True, snapshot_limits=None,
                      allow_manual=False):
        """Recover accepted records at this exact destination, including from earlier chats."""
        if not (allow_manual or self.shared_lab(binding).targets):
            return {}
        check_route(db, binding)
        query = "SELECT b.session,b.project,b.lab,e.offset" + (PENDING_FINDINGS if findings_only else PENDING_RECORDS)
        args = [binding["project"], binding["lab"]]
        if not include_turn:
            query += " AND (b.session!=? OR json_extract(e.document,'$.fields.codex_turn')!=?)"
            args.extend((binding["session"], binding["turn"]))
        # Include the question, method, conclusion and checks alongside a full set of sources.
        entries = db.execute(query + " ORDER BY e.rowid LIMIT ?", (*args, MAX_SOURCES + 8)).fetchall()
        deadline = time.monotonic() + 2
        progress = {}
        for row in entries:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            result = self.archive(db, row, row["offset"], budget=remaining)
            if result.get("local_retry"):
                # Missing bytes or a revoked source in one chain should not
                # prevent delivery of unrelated findings in this batch.
                progress.setdefault("local_retry", result["local_retry"])
        if not findings_only:
            reviews = db.execute(
                "SELECT p.*, b.project, b.lab FROM pending_review p JOIN binding b USING(session) "
                "WHERE b.project=? AND b.lab=? ORDER BY p.rowid LIMIT 8",
                (binding["project"], binding["lab"])).fetchall()
            self.retry_reviews(db, reviews, deadline, progress)
        receipt_snapshots.repair(self, db, binding, deadline, progress, findings_only=findings_only,
                                 limits=snapshot_limits)
        return progress

    def status(self, db, binding):
        session = binding["session"]
        with db:
            db.execute("BEGIN")
            pending = db.execute(
                "SELECT count(*) FROM entry WHERE session=? AND " + AWAITING_ARCHIVE.format(row="entry"), (session,),
            ).fetchone()[0]
            record = db.execute(
                "SELECT record FROM entry WHERE session=? AND record IS NOT NULL ORDER BY offset DESC LIMIT 1",
                (session,),
            ).fetchone()
            progress = {"pending_local": pending, "local_record": record[0] if record else None}
            waiting = self.pending_findings(db, binding)
            if waiting:
                progress["pending_findings"] = waiting
            snapshots = receipt_snapshots.pending(self, db, binding)
            if snapshots:
                progress["pending_snapshots"] = snapshots
            captures = db.execute("SELECT offset, record, local_rejection, json_extract(document, '$.fields.operation') "
                                  "AS operation FROM entry WHERE session=? AND event GLOB 'protocol:*' "
                                  "ORDER BY offset DESC LIMIT 16", (session,)).fetchall()
            if captures:
                progress["native_captures"] = [dict(row) for row in captures]
            rejected = db.execute("SELECT count(*) FROM entry WHERE session=? AND local_rejection IS NOT NULL",
                                  (session,)).fetchone()[0]
            if rejected:
                progress["rejected_local"] = rejected
            destinations = self.pending_destinations(db, binding)
            progress["chat_pending_reviews"] = db.execute(
                "SELECT count(*) FROM pending_review p JOIN binding b USING(session) WHERE b.project=? "
                "AND p.session IN (SELECT destination FROM turn_route WHERE session=? UNION SELECT ?)",
                (binding["project"], binding["codex_session"], binding["codex_session"])).fetchone()[0]
            progress["chat_pending_local"] = sum(row["pending_local"] for row in destinations)
        return progress

    def recent_research(self, binding, limit, *, cards=None):
        """List locally acknowledged Codex research receipts for this project and lab."""
        self.require_lab(binding["lab"])
        with self.open() as db:
            db.execute("BEGIN")
            rows = latest_confirmed_receipts(db, binding["project"], binding["lab"], limit)
            receipts = []
            for row in rows:
                document = wire_json.loads(row["document"])
                fields = document["fields"]
                receipts.append({
                    "record_id": row["record"], "title": document["subject"],
                    "category": fields["category"],
                    "captured_at": row["captured_at"].replace(" ", "T") + "Z",
                    "summary": fields.get("summary"), "sources": fields.get("sources", []),
                    **{name: fields[name] for name in ("benchmark", "artifact", "evaluation") if name in fields},
                    **record_details(document),
                    **reviewed_content(self, db, binding, row["record"], document, self.pinned_evidence(binding),
                                       cards=cards),
                })
        return receipts

    def resolve_check(self, db, binding, document, deadline):
        """Resolve the queued request before deposition. A refusal is a notice on this result only."""
        fields = document["fields"]
        assertion = fields.pop("proposed_assertion")
        reading, = linked(document, "reading")
        target, = linked(document, "target")
        original = document_at(db, binding, reading)
        author = document_at(db, binding, target)
        if not original or not author:
            raise DeliveryError("The finding check is waiting for its exact reading.")
        checks = NativeChecks(self, binding, deadline)
        outcome = "inconclusive"
        try:
            measured = reading_value(original)
            statement = assertion_statement(assertion)
            status = review(self, db, binding, reading, original, self.pinned_evidence(binding), checks=checks)
            if status["notices"]:
                raise ValueError("The reading has a correction. Inspect it before using the assertion.")
            if status["limited_coverage"]:
                raise DeliveryError("The reading check is waiting for a complete correction review.")
            agrees = (checks.difference(assertion, measured) if "difference_above" in assertion
                      else scalar_agrees(assertion, measured))
            outcome = "supported" if agrees else "refuted"
            negative = author["fields"]["evaluation"]["outcome"] == "refuted"
            if negative and agrees:
                raise ValueError("The reading supports the assertion marked refuted by its author.")
            if not negative and not agrees:
                raise ValueError(REFUTED_ASSERTION)
        except ValueError as error:
            document.update(kind="notice", subject="Measurement check requires review",
                            inputs=[{"role": "target", "target": target}, {"role": "evidence", "target": reading}])
            fields.update(category="correction", summary=str(error), reason=str(error),
                          failed_check={"assertion": assertion, "outcome": outcome})
            return
        document["subject"] = original["subject"]
        document["inputs"] = [edge for edge in document["inputs"] if edge["role"] != "target"]
        summary = f"The reading refutes the following proposition. {statement}" if negative else statement
        fields.update(summary=summary, statement=statement, sources=[])
        bind_assertion(fields, document["inputs"], assertion, measured)

    def archive(self, db, binding, offset=None, budget=2, *, checked_difference=False):
        """Deposit queued evidence and return the receipt when a specific offset was requested."""
        session = binding["session"]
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
            row = db.execute("SELECT e.*, " + RECEIPT_ROOT + " AS snapshot_root, "
                             "(SELECT bytes FROM queued_payload p WHERE p.session=e.session "
                             "AND p.offset=e.offset) AS payload FROM entry e "
                             "WHERE session=? AND offset=? AND " + AWAITING_ARCHIVE.format(row="e") + " AND NOT EXISTS "
                             "(SELECT 1 FROM pending_context WHERE session=e.session AND child=e.offset)",
                             (session, position)).fetchone()
            if row is None:
                continue
            lab = self.configured_lab(binding)
            if not lab:
                result["local_retry"] = "The original lab is no longer configured."
                break
            event, payload = row["event"], row["payload"]
            finding = event.startswith("research:finding:")
            resolving = False
            try:
                self.require_lab(lab["path"])
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                if event.startswith("protocol:"):
                    try:
                        record = deliver_native(self, binding, lab, row, remaining)
                    except ProtocolError as error:
                        # Bad input will never succeed on retry. Keep it locally as a rejected proposal.
                        if error.failure["code"] not in {"invalid_json", "invalid_document", "invalid_record"}:
                            raise
                        with db:
                            db.execute("UPDATE entry SET local_rejection=? WHERE session=? AND offset=? AND record IS NULL",
                                       (encode(error.failure), session, position))
                        continue
                    document = None
                else:
                    document = self.document(row)
                    check_research_input(document)
                    artifact = document["fields"].get("artifact")
                    if artifact is not None or payload is not None:
                        if (not isinstance(artifact, dict) or payload is None
                                or hashlib.sha256(payload).hexdigest() != artifact.get("sha256")):
                            raise DeliveryError("The queued evidence bytes do not match the recorded file.")
                        # The acquisition built this source identity from the original bytes.
                        # Internally split evidence keeps the whole-source approval and its own extent digest.
                        check_research_bytes(self, binding, payload, verified_source=artifact.get("source_sha256"))
                    if finding:
                        shared = self.shared_lab(binding)
                        if not shared.targets or any(
                            not shared.reference(db, edge["target"])
                            for edge in document["inputs"] if edge["role"] == "references"
                        ):
                            raise DeliveryError("A queued finding is waiting for its original research permissions.")
                    assertion = document["fields"].get("assertion", {})
                    if document["kind"] == "claim" and "proposed_assertion" in document["fields"]:
                        resolving = True
                        self.resolve_check(db, binding, document, deadline)
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                    elif document["kind"] == "claim" and "difference_above" in assertion and not checked_difference:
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
                    if payload is not None:
                        descriptor = deposit(self, lab, "capture", payload, min(1.5, remaining),
                                             media_type=artifact.get("media_type", "application/json"))
                        artifact["descriptor"] = descriptor
                        document["inputs"].append({"role": "payload", "target": descriptor})
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            break
                    record = deposit(self, lab, "put", encode(document).encode(), min(1.5, remaining))
            except UnsupportedArchiveLayout as error:
                result["local_retry"] = str(error)
                break
            except DeliveryError as error:
                result["local_retry"] = str(error)
                continue
            head = None
            # Select only the submitted record and its inputs for scoped Protocol search.
            # Never seal a full inventory implicitly or advance an operator's approved pin.
            if row["snapshot_root"] and receipt_snapshots.eligible(lab, binding["project"]):
                try:
                    head = receipt_snapshots.seal(self, lab, [record], deadline)
                except (DeliveryError, OSError) as error:
                    # The deposit is confirmed. Do not retry a successful write
                    # or treat an unavailable readback pin as missing evidence.
                    result["snapshot_error"] = str(error)
            saved = row["document"]
            if document is not None and (resolving or payload is not None):
                document["fields"].pop("captured_at")
                saved = encode(document)
            with db:
                db.execute("UPDATE entry SET record=?, document=?, evidence_head=? "
                           "WHERE session=? AND offset=? AND record IS NULL", (record, saved, head, session, position))
                if payload is not None:
                    db.execute("DELETE FROM queued_payload WHERE session=? AND offset=?", (session, position))
            if head:
                receipt_snapshots.group_receipts(self, db, binding, lab, deadline)
        if offset is not None:
            saved = db.execute(
                "SELECT record,document,local_rejection,evidence_head," + RECEIPT_ROOT + " AS snapshot_root, "
                "(SELECT count(*) FROM entry pending "
                "WHERE pending.session=e.session AND " + AWAITING_ARCHIVE.format(row="pending") + ") AS pending_local "
                "FROM entry e WHERE e.session=? AND e.offset=?", (session, offset),
            ).fetchone()
            result.update(local_record=saved["record"], document=saved["document"],
                          pending_local=saved["pending_local"])
            if saved["local_rejection"] is not None:
                result["local_rejection"] = saved["local_rejection"]
            if saved["evidence_head"]:
                if archive_access(self.configured_lab(binding)):
                    result["evidence_head"] = saved["evidence_head"]
                result.pop("snapshot_error", None)
            elif (saved["record"] and saved["snapshot_root"]
                  and receipt_snapshots.eligible(self.configured_lab(binding), binding["project"])):
                result.setdefault("snapshot_error", "The deposit is confirmed. Its search snapshot is pending.")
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

    def flush(self, db, binding, *, snapshot_limits=None):
        """Retry this chat's accepted records using their original lab."""
        destinations = [row for row in self.pending_destinations(db, binding) if self.lab_allowed(row)]
        destinations.sort(key=lambda row: row["session"] != binding["session"])
        deadline = time.monotonic() + 2
        progress = {}
        for destination in destinations:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            local = self.archive(db, destination, budget=remaining)
            for state in ("local_retry", "local_rejection"):
                if state in local:
                    progress[state] = local[state]
        reviews = db.execute(
            "SELECT p.*, b.project, b.lab FROM pending_review p JOIN binding b USING(session) WHERE b.project=? "
            "AND p.session IN (SELECT destination FROM turn_route WHERE session=? UNION SELECT ?) ORDER BY p.rowid LIMIT 8",
            (binding["project"], binding["codex_session"], binding["codex_session"])).fetchall()
        self.retry_reviews(db, reviews, deadline, progress)
        receipt_snapshots.repair(self, db, binding, deadline, progress, chat=True, limits=snapshot_limits)
        return {**self.status(db, binding), **progress}

    def retry_reviews(self, db, reviews, deadline, progress):
        for row in reviews:
            if time.monotonic() >= deadline:
                break
            if self.lab_allowed(row):
                try:
                    finish_review(self, db, row, row["record"], row["category"], deadline)
                except (DeliveryError, ValueError, OSError, sqlite3.Error, KeyError, TypeError):
                    progress["review_retry"] = "A confirmed record is waiting for claim review."
