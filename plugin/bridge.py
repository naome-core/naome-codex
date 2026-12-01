"""Persist Codex research records in local NAOME Protocol archives."""

import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import time
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

from claim_review import assess, initial_readings, review, review_correction
from evidence import ID, KINDS, SUPPORT_ROLES, TARGET_KINDS, reading_value, record_details
from local_paths import CONFIG_DIR, STATE_DIR
from study import check_route, event_context, parent_reference
from routing import configured_labs, named_lab

PROTOCOL_VERSION = json.loads(Path(__file__).with_name("protocol-release.json").read_text())["protocol_version"]
RESEARCH_ENTRY = (
    "({row}.record IS NOT NULL AND ({row}.event GLOB 'research:*' "
    "OR json_extract({row}.document,'$.fields.acquisition')='tool_structured_content'))"
)
CONFIRMED_RESEARCH_FILTER = "b.project=? AND b.lab=? AND " + RESEARCH_ENTRY.format(row="e")
CONFIRMED_RESEARCH = " FROM binding b JOIN entry e USING(session) WHERE " + CONFIRMED_RESEARCH_FILTER


class DeliveryError(Exception):
    pass


class UnsupportedArchiveLayout(DeliveryError):
    def __init__(self):
        super().__init__("Unsupported archive layout. Keep this archive with its matching CLI. "
                         f"For nao v{PROTOCOL_VERSION}, initialize archive.sqlite in a new lab directory.")


def unsupported_archive(failure):
    return isinstance(failure, dict) and (
        failure.get("code") == "unsupported_archive_schema" or failure.get("error") == "unsupported archive layout"
    )


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def archive_file(lab):
    return Path(lab) / "archive.sqlite"


def archive_command(executable, lab, *args):
    return [str(executable), "--db", str(archive_file(lab)), *args]


def wrong_cli(executable):
    return (f"The executable at {executable} does not provide the standalone NAOME Protocol CLI. "
            f"Install nao v{PROTOCOL_VERSION} or set nao to a compatible standalone executable in the Naome Codex config.")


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
        self.review_snapshots = {}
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
        candidate = git_common_dir(location)
        matched = [name for name, project in self.projects.items() if self.owns_workspace(project, location, candidate)]
        return matched[0] if len(matched) == 1 else None

    @staticmethod
    def owns_workspace(project, location, candidate):
        root = Path(project["workspace"])
        if not root.is_absolute():
            raise ValueError("Workspace paths must be absolute.")
        root = root.resolve()
        if root == location:
            return True
        owner = git_common_dir(root)
        # A nested Git repository is a different workspace.
        return owner == candidate if owner is not None else root in location.parents

    @contextmanager
    def open(self):
        self.state.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        db = sqlite3.connect(self.state, timeout=1)
        db.row_factory = sqlite3.Row
        try:
            with db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS binding (
                        session TEXT PRIMARY KEY, project TEXT NOT NULL,
                        lab TEXT NOT NULL, token TEXT NOT NULL UNIQUE
                    );
                    CREATE INDEX IF NOT EXISTS binding_destination ON binding(project,lab,session);
                    CREATE TABLE IF NOT EXISTS entry (
                        session TEXT NOT NULL, offset INTEGER NOT NULL, event TEXT NOT NULL,
                        document TEXT NOT NULL, record TEXT,
                        captured_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        PRIMARY KEY(session, offset), UNIQUE(session, event)
                    );
                    CREATE INDEX IF NOT EXISTS entry_record ON entry(record) WHERE record IS NOT NULL;
                    CREATE INDEX IF NOT EXISTS entry_tool_call ON entry(session,json_extract(document,'$.fields.tool_call_id'))
                        WHERE event GLOB 'tool:*' AND record IS NOT NULL;
                    CREATE INDEX IF NOT EXISTS entry_turn_research ON entry(
                        session, json_extract(document,'$.fields.codex_turn'), json_extract(document,'$.kind'), offset
                    ) WHERE event GLOB 'research:*';
                    CREATE TABLE IF NOT EXISTS conversation (
                        session TEXT PRIMARY KEY, project TEXT NOT NULL, default_lab TEXT, active_turn TEXT
                    );
                    CREATE TABLE IF NOT EXISTS turn_route (
                        session TEXT NOT NULL, turn TEXT NOT NULL, destination TEXT, lab_name TEXT,
                        token TEXT UNIQUE, issue TEXT, cwd TEXT, PRIMARY KEY(session, turn)
                    );
                """)
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS measurement_payload (
                        session TEXT, offset INTEGER, bytes BLOB NOT NULL, PRIMARY KEY(session,offset)
                    ) WITHOUT ROWID;
                    CREATE TABLE IF NOT EXISTS resumed_study (
                        session TEXT, turn TEXT, question NOT NULL, plan INTEGER, after_offset INTEGER NOT NULL,
                        PRIMARY KEY(session,turn)
                    ) WITHOUT ROWID;
                    CREATE TABLE IF NOT EXISTS tool_start (
                        session TEXT, turn TEXT, call_id TEXT, tool TEXT NOT NULL, question, plan INTEGER,
                        PRIMARY KEY(session,turn,call_id)
                    ) WITHOUT ROWID;
                    CREATE TABLE IF NOT EXISTS pending_context (
                        session TEXT NOT NULL, child INTEGER NOT NULL, parent INTEGER NOT NULL, role TEXT NOT NULL,
                        PRIMARY KEY(session,child,role), CHECK(parent < child)
                    ) WITHOUT ROWID;
                    CREATE INDEX IF NOT EXISTS context_parent ON pending_context(session,parent);
                    CREATE TRIGGER IF NOT EXISTS resolve_context AFTER UPDATE OF record ON entry
                    WHEN OLD.record IS NULL AND NEW.record IS NOT NULL BEGIN
                        UPDATE entry SET document = json_insert(document, '$.inputs[#]', json_object(
                            'role', (SELECT role FROM pending_context WHERE session=NEW.session
                                     AND parent=NEW.offset AND child=entry.offset), 'target', NEW.record))
                        WHERE session=NEW.session AND record IS NULL AND offset IN
                            (SELECT child FROM pending_context WHERE session=NEW.session AND parent=NEW.offset);
                        DELETE FROM pending_context WHERE session=NEW.session AND parent=NEW.offset;
                    END;
                    CREATE TABLE IF NOT EXISTS journal_link (
                        owner TEXT, role TEXT, target TEXT, qualifier TEXT,
                        PRIMARY KEY(owner,role,target,qualifier)
                    ) WITHOUT ROWID;
                    CREATE INDEX IF NOT EXISTS link_incoming ON journal_link(target,role,owner);
                    CREATE TRIGGER IF NOT EXISTS index_confirmed_inputs AFTER UPDATE OF record ON entry
                    WHEN NEW.record IS NOT NULL BEGIN
                        INSERT OR IGNORE INTO journal_link
                        SELECT NEW.record, json_extract(i.value,'$.role'), json_extract(i.value,'$.target'), coalesce(json_extract(i.value,'$.qualifier'),'')
                        FROM json_each(NEW.document,'$.inputs') i;
                    END;
                    CREATE TABLE IF NOT EXISTS journal_migration (name TEXT PRIMARY KEY);
                    CREATE TABLE IF NOT EXISTS pending_review (
                        session TEXT, record TEXT, category TEXT NOT NULL, PRIMARY KEY(session,record)
                    );
                    CREATE TABLE IF NOT EXISTS native_review (
                        project TEXT, lab TEXT, claim TEXT, reading TEXT, notice TEXT,
                        receipt TEXT NOT NULL, horizon TEXT NOT NULL, standing TEXT,
                        PRIMARY KEY(project,lab,claim,reading,notice)
                    );
                """)
                if "cwd" not in {row[1] for row in db.execute("PRAGMA table_info(turn_route)")}:
                    db.execute("BEGIN IMMEDIATE")
                    if "cwd" not in {row[1] for row in db.execute("PRAGMA table_info(turn_route)")}:
                        db.execute("ALTER TABLE turn_route ADD COLUMN cwd TEXT")
                    db.commit()
                if not db.execute("SELECT 1 FROM journal_migration WHERE name='input-links'").fetchone():
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("""INSERT OR IGNORE INTO journal_link
                        SELECT e.record,json_extract(i.value,'$.role'),json_extract(i.value,'$.target'),
                               coalesce(json_extract(i.value,'$.qualifier'),'')
                        FROM entry e,json_each(e.document,'$.inputs') i WHERE e.record IS NOT NULL""")
                    db.execute("INSERT OR IGNORE INTO journal_migration VALUES ('input-links')")
                    db.commit()
                if not db.execute("SELECT 1 FROM journal_migration WHERE name='review-generation'").fetchone():
                    db.execute("BEGIN IMMEDIATE")
                    if "generation" not in {row[1] for row in db.execute("PRAGMA table_info(pending_review)")}:
                        db.execute("ALTER TABLE pending_review ADD COLUMN generation BLOB")
                    db.execute("DROP TRIGGER IF EXISTS queue_confirmed_review")
                    db.execute("""CREATE TRIGGER queue_confirmed_review AFTER UPDATE OF record ON entry
                        WHEN OLD.record IS NULL AND NEW.record IS NOT NULL
                        AND (json_extract(NEW.document,'$.fields.category')='correction'
                             OR json_extract(NEW.document,'$.fields.assertion.difference_above') IS NOT NULL)
                        BEGIN
                            INSERT OR IGNORE INTO pending_review(session,record,category) VALUES (
                                NEW.session,NEW.record,json_extract(NEW.document,'$.fields.category'));
                        END""")
                    # Earlier versions could retire a notice after its first 16 claims.
                    db.execute("""INSERT OR IGNORE INTO pending_review(session,record,category)
                        SELECT session,record,'correction' FROM entry WHERE record IS NOT NULL
                        AND json_extract(document,'$.fields.category')='correction'
                        AND NOT EXISTS (SELECT 1 FROM journal_migration WHERE name='review-generation')""")
                    db.execute("INSERT OR IGNORE INTO journal_migration VALUES ('review-generation')")
                    db.commit()
                yield db
        finally:
            db.close()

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
            return next((lab for lab in labs.values() if lab["path"] == binding["lab"]), None)

    def review_snapshot(self, binding):
        # A Bridge handles one MCP request or hook. Reuse the same approved inventory within it.
        key = (binding["project"], binding["lab"])
        if key not in self.review_snapshots:
            from pinned_evidence import PinnedEvidence
            lab = self.configured_lab(binding)
            self.review_snapshots[key] = PinnedEvidence(self, binding) if lab and lab["search_head"] is not None else None
        return self.review_snapshots[key]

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
            if self.owns_workspace(self.projects[row["workspace_project"]], location, git_common_dir(location)):
                return self.resolve_binding(row)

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
            lab = self.configured_lab(binding)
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
                lab = next((lab for lab in labs.values() if lab["path"] == chat["default_lab"]), labs.get(default))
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
        typed = [edge for edge in inputs if edge["role"] != "references"]
        if not typed:
            return {}
        targets = sorted({edge["target"] for edge in typed})
        placeholders = ",".join("?" for _ in targets)
        with self.open() as db:
            documents = {row[0]: json.loads(row[1]) for row in db.execute(
                f"SELECT e.record,e.document FROM entry e JOIN binding b USING(session) "
                f"WHERE b.project=? AND b.lab=? AND e.record IN ({placeholders})",
                (binding["project"], binding["lab"], *targets),
            )}
        lab = self.configured_lab(binding)
        for target in targets:
            if target in documents:
                continue
            head = lab["search_head"] if lab else None
            if isinstance(head, str) and ID.fullmatch(head):
                try:
                    document = self.call(lab["path"], "show", head, target, executable=lab["nao"])
                except DeliveryError:
                    document = None
                if isinstance(document, dict) and document.get("scope") == (lab["search_scope"] or binding["project"]):
                    documents[target] = document
            if target not in documents:
                raise ValueError("A typed input needs a confirmed lab receipt or a readable record in its approved scope.")
        contextual_kinds = {"question", "plan", "claim", "notice"}
        for edge in typed:
            kind = documents[edge["target"]]["kind"]
            if edge["role"] in {"reading", "replacement-reading"}:
                reading_value(documents[edge["target"]])
            allowed = TARGET_KINDS.get(edge["role"])
            if allowed and kind not in allowed:
                raise ValueError(f"The {edge['role']} link cannot point to a {kind} record.")
            if edge["role"] == "evidence" and kind in contextual_kinds:
                raise ValueError("Cite the evidence behind the assertion as evidence.")
        if category == "claim" and not any(
            edge["role"] in SUPPORT_ROLES and documents[edge["target"]]["kind"] not in contextual_kinds
            for edge in typed
        ):
            raise ValueError("A claim needs supporting evidence beyond a question, plan, claim or notice.")

        return documents

    def enqueue(self, binding, event, category, subject, fields, inputs=(), *, replay_only=False, tool_reading=None, payload=None):
        document = {
            "kind": KINDS[category], "subject": subject, "scope": binding["project"],
            "fields": {**fields, "category": category, "codex_session": binding["codex_session"],
                       "event_key": event},
            "inputs": list(inputs),
        }
        session = binding["session"]
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            research = event.startswith("research:")
            check_route(db, binding, active=research)
            call_id = fields.get("tool_call_id") if event.startswith("tool:") else None
            context, basis = event_context(db, binding, category, inputs, call_id, fields.get("tool_name"))
            edges = [{"role": role, "target": parent["record"]} for role, parent in context if parent["record"]]
            pending = [(role, parent["offset"]) for role, parent in context if not parent["record"]]
            old = db.execute("SELECT offset, document FROM entry WHERE session=? AND event=?",
                             (session, event)).fetchone()
            if research and context:
                # Preserve retries of entries created before automatic context was part of the identity.
                if old and not pending and json.loads(old["document"])["inputs"] == [*inputs, *edges]:
                    return old["offset"]
                event = "research:" + digest([event, [(role, parent_reference(parent)) for role, parent in context]])
                document["fields"]["event_key"] = event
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
                return old["offset"]
            if replay_only:
                raise ValueError("A direct measurement claim needs an assertion. Use evidence from a derivation for an interpreted result.")
            if category == "claim" and fields.get("assertion"):
                reading = initial_readings(document)[0]
                checked = review(db, binding, reading, {"fields": {}, "inputs": []}, self.review_snapshot(binding))
                if checked["notices"]:
                    raise ValueError("The cited reading has a correction. Review the evidence and cite the replacement.")
            if call_id:
                document["fields"]["context_basis"] = basis
                if context and tool_reading is not None:
                    document["subject"] = tool_reading.get("quantity") or tool_reading["gauge"]
                    document["fields"].update(tool_reading, category="measurement", acquisition="tool_structured_content")
                db.execute("DELETE FROM tool_start WHERE session=? AND turn=? AND call_id=?",
                           (session, binding["turn"], call_id))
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
            if payload is not None:
                db.execute("INSERT INTO measurement_payload VALUES (?,?,?)", (session, offset, payload))
            db.executemany("INSERT INTO pending_context(session,child,parent,role) VALUES (?,?,?,?)",
                           ((session, offset, parent, role) for role, parent in pending))
        return offset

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

    def status(self, binding, offset=None, *, include_chat=False):
        session = binding["session"]
        with self.open() as db:
            if include_chat:
                db.execute("BEGIN")
            local = db.execute(
                "SELECT count(*) FROM entry WHERE session=? AND record IS NULL", (session,),
            ).fetchone()[0]
            if offset is None:
                record = db.execute(
                    "SELECT record FROM entry WHERE session=? AND record IS NOT NULL ORDER BY offset DESC LIMIT 1",
                    (session,),
                ).fetchone()
            else:
                record = db.execute("SELECT record FROM entry WHERE session=? AND offset=?", (session, offset)).fetchone()
            progress = {"pending_local": local, "local_record": record[0] if record else None}
            if include_chat:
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
            rows = db.execute(
                "SELECT e.record, e.document, e.captured_at" + CONFIRMED_RESEARCH +
                " ORDER BY e.captured_at DESC, e.rowid DESC LIMIT ?",
                (binding["project"], binding["lab"], limit),
            ).fetchall()
            receipts = []
            for row in rows:
                document = json.loads(row["document"])
                fields = document["fields"]
                receipts.append({
                    "record_id": row["record"], "title": document["subject"],
                    "category": fields["category"],
                    "captured_at": row["captured_at"].replace(" ", "T") + "Z",
                    "summary": fields.get("summary"), "sources": fields.get("sources", []),
                    **record_details(document),
                    **({"review": review(db, binding, row["record"], document, self.review_snapshot(binding))} if document["kind"] == "claim" else {}),
                })
        return receipts

    def archive(self, binding, offset=None, budget=2):
        """Deposit queued evidence and return the receipt when a specific offset was requested."""
        session = binding["session"]
        with self.open() as db:
            if offset is None:
                offsets = [row[0] for row in db.execute(
                    "SELECT offset FROM entry WHERE session=? AND record IS NULL ORDER BY offset LIMIT 16", (session,))]
            else:
                offsets = [offset]
            result = {}
            deadline = time.monotonic() + budget
            for position in offsets:
                if time.monotonic() >= deadline:
                    break
                # A parent's acknowledgment atomically fills the child's inputs and removes its pending links.
                row = db.execute("SELECT entry.*, (SELECT bytes FROM measurement_payload p WHERE p.session=entry.session "
                                 "AND p.offset=entry.offset) AS payload FROM entry "
                                 "WHERE session=? AND offset=? AND record IS NULL AND NOT EXISTS "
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
                    payload = row["payload"]
                    if payload:
                        descriptor = self.call(lab["path"], "capture", executable=lab["nao"], input_bytes=payload,
                                               after_input=("application/json",), timeout=min(1.5, remaining))
                        if not isinstance(descriptor, str) or not ID.fullmatch(descriptor):
                            raise DeliveryError("NAOME did not acknowledge the measurement artifact.")
                        document["fields"]["artifact"]["descriptor"] = descriptor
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
                               (record, encode(document) if payload else row["document"], session, position))
                    if payload:
                        db.execute("DELETE FROM measurement_payload WHERE session=? AND offset=?", (session, position))
            if offset is not None:
                saved = db.execute("SELECT record,document FROM entry WHERE session=? AND offset=?", (session, offset)).fetchone()
                result.update(local_record=saved["record"], document=json.loads(saved["document"]))
        return result

    @staticmethod
    def pending_destinations(db, binding):
        session = binding["codex_session"]
        return db.execute(
            "SELECT b.session, b.project, b.lab, count(*) AS pending_local "
            "FROM binding b JOIN entry e USING(session) "
            "WHERE b.project=? AND e.record IS NULL "
            "AND b.session IN (SELECT destination FROM turn_route WHERE session=? UNION SELECT ?) "
            "GROUP BY b.session, b.project, b.lab ORDER BY b.session", (binding["project"], session, session),
        ).fetchall()

    def finish_review(self, binding, identifier, category, deadline=None):
        if category == "correction":
            return review_correction(self, binding, identifier, deadline)
        with self.open() as db:
            work = db.execute("SELECT generation FROM pending_review WHERE session=? AND record=?",
                              (binding["session"], identifier)).fetchone()
        result = assess(self, binding, identifier)
        snapshot = self.review_snapshot(binding)
        if work and not (snapshot and snapshot.retry):
            with self.open() as db:
                db.execute("DELETE FROM pending_review WHERE session=? AND record=? AND generation IS ?",
                           (binding["session"], identifier, work[0]))
        return {"review": result}

    def flush(self, binding):
        """Retry this chat's accepted records using their original lab."""
        with self.open() as db:
            destinations = [row for row in self.pending_destinations(db, binding) if self.lab_allowed(row)]
        destinations.sort(key=lambda row: row["session"] != binding["session"])
        deadline = time.monotonic() + 2
        progress = {}
        for destination in destinations:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            local = self.archive(destination, budget=remaining)
            if "local_retry" in local:
                progress["local_retry"] = local["local_retry"]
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
        return {**self.status(binding, include_chat=True), **progress}
