"""The Codex journal schema and its atomic upgrade path."""

import sqlite3
from contextlib import closing, contextmanager


SCHEMA_VERSION = 3
RESEARCH_ENTRY = (
    "({row}.record IS NOT NULL AND ({row}.event GLOB 'research:*' "
    "OR json_extract({row}.document,'$.fields.acquisition')='tool_structured_content'))"
)
# A missing policy identifies an existing archive write, including legacy pending rows.
AWAITING_ARCHIVE = ("{row}.record IS NULL AND {row}.local_rejection IS NULL "
                    "AND COALESCE(json_extract({row}.document,'$.journal_only'),0)=0")
CONFIRMED_RESEARCH_FILTER = "b.project=? AND b.lab=? AND " + RESEARCH_ENTRY.format(row="e")
CONFIRMED_RESEARCH = " FROM binding b JOIN entry e USING(session) WHERE " + CONFIRMED_RESEARCH_FILTER
RESEARCH_RECEIPTS_INDEX_NAME = "entry_research_receipts"
RESEARCH_RECEIPTS_INDEX = (
    f"CREATE INDEX IF NOT EXISTS {RESEARCH_RECEIPTS_INDEX_NAME} ON entry(session,captured_at) WHERE "
    + RESEARCH_ENTRY.format(row="entry")
)
OPTIONAL_INDEX_WRITE_ERRORS = (
    "database is locked", "database is busy", "attempt to write a readonly database", "database or disk is full",
)

SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS binding (
        session TEXT PRIMARY KEY, project TEXT NOT NULL,
        lab TEXT NOT NULL, token TEXT NOT NULL UNIQUE
    );
    """,
    "CREATE INDEX IF NOT EXISTS binding_destination ON binding(project,lab,session);",
    """
    CREATE TABLE IF NOT EXISTS entry (
        session TEXT NOT NULL, offset INTEGER NOT NULL, event TEXT NOT NULL,
        document TEXT NOT NULL, record TEXT, local_rejection TEXT,
        captured_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY(session, offset), UNIQUE(session, event)
    );
    """,
    "CREATE INDEX IF NOT EXISTS entry_record ON entry(record) WHERE record IS NOT NULL;",
    RESEARCH_RECEIPTS_INDEX,
    """
    CREATE INDEX IF NOT EXISTS entry_tool_call ON entry(session,json_extract(document,'$.fields.tool_call_id'))
        WHERE event GLOB 'tool:*' AND record IS NOT NULL;
    """,
    """
    CREATE INDEX IF NOT EXISTS entry_turn_research ON entry(
        session, json_extract(document,'$.fields.codex_turn'), json_extract(document,'$.kind'), offset
    ) WHERE event GLOB 'research:*';
    """,
    """
    CREATE TABLE IF NOT EXISTS conversation (
        session TEXT PRIMARY KEY, project TEXT NOT NULL, default_lab TEXT, active_turn TEXT
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS turn_route (
        session TEXT NOT NULL, turn TEXT NOT NULL, destination TEXT, lab_name TEXT,
        token TEXT UNIQUE, issue TEXT, cwd TEXT, PRIMARY KEY(session, turn)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS resumed_study (
        session TEXT, turn TEXT, question NOT NULL, plan INTEGER, after_offset INTEGER NOT NULL,
        PRIMARY KEY(session,turn)
    ) WITHOUT ROWID;
    """,
    """
    CREATE TABLE IF NOT EXISTS tool_start (
        session TEXT, turn TEXT, call_id TEXT, tool TEXT NOT NULL, question, plan INTEGER,
        PRIMARY KEY(session,turn,call_id)
    ) WITHOUT ROWID;
    """,
    """
    CREATE TABLE IF NOT EXISTS pending_context (
        session TEXT NOT NULL, child INTEGER NOT NULL, parent INTEGER NOT NULL, role TEXT NOT NULL,
        PRIMARY KEY(session,child,role), CHECK(parent < child)
    ) WITHOUT ROWID;
    """,
    "CREATE INDEX IF NOT EXISTS context_parent ON pending_context(session,parent);",
    """
    CREATE TRIGGER IF NOT EXISTS resolve_context AFTER UPDATE OF record ON entry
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
    CREATE TABLE IF NOT EXISTS journal_link (
        owner TEXT, role TEXT, target TEXT, qualifier TEXT,
        PRIMARY KEY(owner,role,target,qualifier)
    ) WITHOUT ROWID;
    """,
    "CREATE INDEX IF NOT EXISTS link_incoming ON journal_link(target,role,owner);",
    """
    CREATE TRIGGER IF NOT EXISTS index_confirmed_inputs AFTER UPDATE OF record ON entry
    WHEN NEW.record IS NOT NULL BEGIN
        INSERT OR IGNORE INTO journal_link
        SELECT NEW.record, json_extract(i.value,'$.role'), json_extract(i.value,'$.target'), coalesce(json_extract(i.value,'$.qualifier'),'')
        FROM json_each(NEW.document,'$.inputs') i;
    END;
    """,
    "CREATE TABLE IF NOT EXISTS journal_migration (name TEXT PRIMARY KEY);",
    """
    CREATE TABLE IF NOT EXISTS pending_review (
        session TEXT, record TEXT, category TEXT NOT NULL, PRIMARY KEY(session,record)
    );
    """,
    """
    CREATE TABLE IF NOT EXISTS native_review (
        project TEXT, lab TEXT, claim TEXT, reading TEXT, notice TEXT,
        receipt TEXT NOT NULL, horizon TEXT NOT NULL, standing TEXT,
        PRIMARY KEY(project,lab,claim,reading,notice)
    );
    """,
)


def schema_version(db):
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version > SCHEMA_VERSION:
        raise ValueError("This Codex journal requires a newer NAOME Codex plugin.")
    return version


def prepare_journal(db):
    if schema_version(db) == SCHEMA_VERSION:
        return
    with db:
        db.execute("BEGIN IMMEDIATE")
        if schema_version(db) == SCHEMA_VERSION:
            return
        for statement in SCHEMA:
            db.execute(statement)
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='measurement_payload'").fetchone():
            db.execute("ALTER TABLE measurement_payload RENAME TO queued_payload")
        else:
            db.execute("""CREATE TABLE IF NOT EXISTS queued_payload (
                session TEXT, offset INTEGER, bytes BLOB NOT NULL, PRIMARY KEY(session,offset)
            ) WITHOUT ROWID""")
        if "cwd" not in {row[1] for row in db.execute("PRAGMA table_info(turn_route)")}:
            db.execute("ALTER TABLE turn_route ADD COLUMN cwd TEXT")
        applied = {row[0] for row in db.execute("SELECT name FROM journal_migration")}
        if "input-links" not in applied:
            db.execute("""INSERT OR IGNORE INTO journal_link
                SELECT e.record,json_extract(i.value,'$.role'),json_extract(i.value,'$.target'),
                       coalesce(json_extract(i.value,'$.qualifier'),'')
                FROM entry e,json_each(e.document,'$.inputs') i WHERE e.record IS NOT NULL""")
            db.execute("INSERT INTO journal_migration VALUES ('input-links')")
        if "review-generation" not in applied:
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
                AND json_extract(document,'$.fields.category')='correction'""")
            db.execute("INSERT INTO journal_migration VALUES ('review-generation')")
        if "local_rejection" not in {row[1] for row in db.execute("PRAGMA table_info(entry)")}:
            db.execute("ALTER TABLE entry ADD COLUMN local_rejection TEXT")
        db.execute("DROP INDEX IF EXISTS entry_pending")
        db.execute("CREATE INDEX entry_pending ON entry(session,offset) WHERE record IS NULL AND local_rejection IS NULL")
        db.execute("CREATE INDEX IF NOT EXISTS entry_rejected ON entry(session) WHERE local_rejection IS NOT NULL")
        db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


@contextmanager
def open_journal(path):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with closing(sqlite3.connect(path, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        prepare_journal(db)
        with db:
            yield db


def latest_confirmed_receipts(db, project, lab, limit):
    index = f" INDEXED BY {RESEARCH_RECEIPTS_INDEX_NAME}"

    def select(using):
        return db.execute(
            "SELECT e.record,e.document,e.captured_at"
            f" FROM binding b JOIN entry e{using} USING(session) WHERE {CONFIRMED_RESEARCH_FILTER}"
            " ORDER BY e.captured_at DESC,e.rowid DESC LIMIT ?", (project, lab, limit),
        ).fetchall()

    # Prefer the partial index before the journal has planner statistics.
    try:
        return select(index)
    except sqlite3.OperationalError as error:
        if str(error) != f"no such index: {RESEARCH_RECEIPTS_INDEX_NAME}":
            raise

    # Existing journals can add this index without changing their format version.
    # Do not delay a read behind another process's journal writes.
    timeout, = db.execute("PRAGMA busy_timeout").fetchone()
    db.execute("PRAGMA busy_timeout=0")
    try:
        db.execute(RESEARCH_RECEIPTS_INDEX)
    except sqlite3.OperationalError as error:
        if not any(detail in str(error) for detail in OPTIONAL_INDEX_WRITE_ERRORS):
            raise
        index = ""
    finally:
        db.execute(f"PRAGMA busy_timeout={timeout}")
    return select(index)
