"""Create the Codex delivery journal without modifying other formats."""

import sqlite3
from contextlib import ExitStack, closing, contextmanager

from protocol_cli import PROTOCOL_VERSION


# Routes retain host ordering so a delayed MCP call cannot supersede a newer turn.
SCHEMA_VERSION = 8
SOURCE_DIGEST = ("coalesce(json_extract(document,'$.fields.artifact.source_sha256'),"
                 "json_extract(document,'$.fields.artifact.sha256'))")
RESEARCH_ENTRY = (
    "({row}.record IS NOT NULL AND ({row}.event GLOB 'research:*' "
    "OR json_extract({row}.document,'$.fields.acquisition')='tool_structured_content'))"
)
AWAITING_ARCHIVE = ("{row}.record IS NULL AND {row}.local_rejection IS NULL "
                    "AND COALESCE(json_extract({row}.document,'$.journal_only'),0)=0")
PENDING_RECORDS = (
    " FROM binding b JOIN entry e USING(session) WHERE b.project=? AND b.lab=? "
    "AND " + AWAITING_ARCHIVE.format(row="e")
)
PENDING_FINDINGS = PENDING_RECORDS + " AND e.event GLOB 'research:finding:*'"
FINDING_ROOT = ("(e.event GLOB '*:result' OR e.event GLOB '*:checkpoint' OR e.event GLOB '*:check-*' "
                "OR e.event GLOB '*:correction')")
# A finding's question, plan and attachments are inputs of its selected roots.
RECEIPT_ROOT = ("(e.event GLOB 'research:*' AND (e.event NOT GLOB 'research:finding:*' OR "
                + FINDING_ROOT + "))")
CONFIRMED_RESEARCH_FILTER = "b.project=? AND b.lab=? AND " + RESEARCH_ENTRY.format(row="e")
CONFIRMED_RESEARCH = " FROM binding b JOIN entry e USING(session) WHERE " + CONFIRMED_RESEARCH_FILTER
RESEARCH_RECEIPTS_INDEX = (
    "CREATE INDEX entry_research_receipts ON entry(session,captured_at) WHERE "
    + RESEARCH_ENTRY.format(row="entry")
)
SCHEMA = (
    """
    CREATE TABLE binding (
        session TEXT PRIMARY KEY, project TEXT NOT NULL,
        lab TEXT NOT NULL, token TEXT NOT NULL UNIQUE
    );
    """,
    "CREATE INDEX binding_destination ON binding(project,lab,session);",
    """
    CREATE TABLE entry (
        session TEXT NOT NULL, offset INTEGER NOT NULL, event TEXT NOT NULL,
        document TEXT NOT NULL, record TEXT, local_rejection TEXT, evidence_head TEXT, search_group TEXT,
        captured_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(session, offset), UNIQUE(session, event)
    );
    """,
    "CREATE INDEX entry_record ON entry(record) WHERE record IS NOT NULL;",
    f"CREATE INDEX entry_source ON entry({SOURCE_DIGEST},session) "
    f"WHERE record IS NOT NULL AND {SOURCE_DIGEST} IS NOT NULL;",
    RESEARCH_RECEIPTS_INDEX,
    """
    CREATE INDEX entry_turn_research ON entry(
        session, json_extract(document,'$.fields.codex_turn'), json_extract(document,'$.kind'), offset
    ) WHERE event GLOB 'research:*';
    """,
    """
    CREATE TABLE conversation (
        session TEXT PRIMARY KEY, project TEXT NOT NULL, default_lab TEXT, active_turn TEXT
    );
    """,
    """
    CREATE TABLE turn_route (
        session TEXT NOT NULL, turn TEXT NOT NULL, destination TEXT, lab_name TEXT,
        token TEXT UNIQUE, issue TEXT, cwd TEXT, started_at INTEGER, PRIMARY KEY(session, turn)
    );
    """,
    """
    CREATE TABLE resumed_study (
        session TEXT, turn TEXT, question NOT NULL, plan INTEGER, after_offset INTEGER NOT NULL,
        PRIMARY KEY(session,turn)
    ) WITHOUT ROWID;
    """,
    """
    CREATE TABLE pending_context (
        session TEXT NOT NULL, child INTEGER NOT NULL, parent INTEGER NOT NULL, role TEXT NOT NULL,
        PRIMARY KEY(session,child,role,parent), CHECK(parent < child)
    ) WITHOUT ROWID;
    """,
    "CREATE INDEX context_parent ON pending_context(session,parent);",
    """
    CREATE TRIGGER resolve_context AFTER UPDATE OF record ON entry
    WHEN OLD.record IS NULL AND NEW.record IS NOT NULL BEGIN
        UPDATE entry SET document = json_insert(document, '$.inputs[#]', json_object(
            'role', (SELECT role FROM pending_context WHERE session=NEW.session
                     AND parent=NEW.offset AND child=entry.offset), 'target', NEW.record))
        WHERE session=NEW.session AND record IS NULL AND offset IN
            (SELECT child FROM pending_context WHERE session=NEW.session AND parent=NEW.offset);
        DELETE FROM pending_context WHERE session=NEW.session AND parent=NEW.offset;
    END;
    """,
    """
    CREATE TABLE journal_link (
        owner TEXT, role TEXT, target TEXT, qualifier TEXT,
        PRIMARY KEY(owner,role,target,qualifier)
    ) WITHOUT ROWID;
    """,
    "CREATE INDEX link_incoming ON journal_link(target,role,owner);",
    """
    CREATE TRIGGER index_confirmed_inputs AFTER UPDATE OF record ON entry
    WHEN NEW.record IS NOT NULL BEGIN
        INSERT OR IGNORE INTO journal_link
        SELECT NEW.record, json_extract(i.value,'$.role'), json_extract(i.value,'$.target'), coalesce(json_extract(i.value,'$.qualifier'),'')
        FROM json_each(NEW.document,'$.inputs') i;
    END;
    """,
    """
    CREATE TABLE queued_payload (
        session TEXT, offset INTEGER, bytes BLOB NOT NULL, PRIMARY KEY(session,offset)
    ) WITHOUT ROWID;
    """,
    "CREATE INDEX entry_pending ON entry(session,offset) WHERE record IS NULL AND local_rejection IS NULL;",
    "CREATE INDEX entry_rejected ON entry(session) WHERE local_rejection IS NOT NULL;",
    "CREATE INDEX entry_horizons ON entry(session,evidence_head) WHERE evidence_head IS NOT NULL;",
    "CREATE INDEX entry_ungrouped ON entry(session) WHERE evidence_head IS NOT NULL AND search_group IS NULL;",
    """
    CREATE TABLE pending_review (
        session TEXT, record TEXT, category TEXT NOT NULL, generation BLOB, PRIMARY KEY(session,record)
    );
    """,
    """
    CREATE TRIGGER queue_confirmed_review AFTER UPDATE OF record ON entry
    WHEN OLD.record IS NULL AND NEW.record IS NOT NULL
    AND (json_extract(NEW.document,'$.fields.category')='correction'
         OR json_extract(NEW.document,'$.fields.assertion.difference_above') IS NOT NULL)
    BEGIN
        INSERT OR IGNORE INTO pending_review(session,record,category) VALUES (
            NEW.session,NEW.record,json_extract(NEW.document,'$.fields.category'));
    END;
    """,
    """
    CREATE TABLE native_review (
        project TEXT, lab TEXT, claim TEXT, reading TEXT, notice TEXT,
        receipt TEXT NOT NULL, horizon TEXT NOT NULL, standing TEXT,
        PRIMARY KEY(project,lab,claim,reading,notice)
    );
    """,
)
# SQLite's user_version is local to each application. An unrelated database can use the same number.
JOURNAL_TABLES = {sql.split()[2] for sql in SCHEMA if sql.lstrip().startswith("CREATE TABLE ")}


def journal_ready(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    objects = db.execute("SELECT name,type FROM sqlite_master").fetchall()
    if version == SCHEMA_VERSION and JOURNAL_TABLES.issubset(row[0] for row in objects if row[1] == "table"):
        return True
    if version or objects:
        raise ValueError("Unsupported Codex journal. Preserve this profile and its queue. "
                         f"Use a separate profile with a fresh journal and a Protocol {PROTOCOL_VERSION} archive.")
    return False


def prepare_journal(db):
    with db:
        db.execute("BEGIN IMMEDIATE")
        if journal_ready(db):
            return
        for statement in SCHEMA:
            db.execute(statement)
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


@contextmanager
def open_journal(path, *, read_only=False):
    existing = read_only and path.is_file()
    if read_only:
        # A first read should work with an empty journal without creating one.
        location = path.resolve().as_uri() + "?mode=ro" if existing else ":memory:"
    else:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        location = path
    with ExitStack() as stack:
        db = stack.enter_context(closing(sqlite3.connect(location, uri=existing, timeout=1)))
        db.execute("BEGIN")
        ready = journal_ready(db)
        db.rollback()
        if not ready:
            # A concurrent first write may have reserved the file but not published its tables.
            if existing:
                db = stack.enter_context(closing(sqlite3.connect(":memory:")))
            prepare_journal(db)
        db.row_factory = sqlite3.Row
        if read_only:
            db.execute("PRAGMA query_only=ON")
        with db:
            yield db


def latest_confirmed_receipts(db, project, lab, limit):
    return db.execute(
        "SELECT e.record,e.document,e.captured_at"
        " FROM binding b JOIN entry e USING(session)"
        f" WHERE {CONFIRMED_RESEARCH_FILTER} ORDER BY e.captured_at DESC,e.rowid DESC LIMIT ?",
        (project, lab, limit),
    ).fetchall()


def next_offset(db, session):
    return db.execute("SELECT COALESCE(MAX(offset)+1,0) FROM entry WHERE session=?", (session,)).fetchone()[0]


def prior_entry(db, session, event):
    return db.execute("SELECT offset,document FROM entry WHERE session=? AND event=?", (session, event)).fetchone()


def insert_entry(db, session, event, document, pending=(), payload=None):
    offset = next_offset(db, session)
    db.execute("INSERT INTO entry(session,offset,event,document) VALUES (?,?,?,?)",
               (session, offset, event, document))
    if payload is not None:
        db.execute("INSERT INTO queued_payload VALUES (?,?,?)", (session, offset, payload))
    if pending:
        db.executemany("INSERT INTO pending_context(session,child,parent,role) VALUES (?,?,?,?)",
                       ((session, offset, parent, role) for role, parent in pending))
    return offset
