"""Maintain an optional, derived text index for confirmed Codex receipts."""

import sqlite3
from unicodedata import normalize

from journal import CONFIRMED_RESEARCH_FILTER, OPTIONAL_INDEX_WRITE_ERRORS, RESEARCH_ENTRY, RESEARCH_RECEIPTS_INDEX_NAME

REFRESH_LIMIT = 2048
INDEX_UNAVAILABLE = ("no such module: fts5", "no such tokenizer: trigram", *OPTIONAL_INDEX_WRITE_ERRORS)


def fold_text(text):
    return normalize("NFC", text.casefold())


def candidate_query(phrase, terms):
    # Trigrams can prefilter every match only when all alternatives have at least three characters.
    literals = terms or {phrase}
    if len(literals) > 64 or any(len(part) < 3 for part in literals):
        return None
    return " OR ".join('"' + part.replace('"', '""') + '"' for part in sorted(literals))


def initialize_index(db):
    db.execute("""CREATE VIRTUAL TABLE IF NOT EXISTS journal_receipt_search
                USING fts5(title, summary, tokenize='trigram case_sensitive 1')""")
    db.execute("""CREATE TABLE IF NOT EXISTS journal_receipt_index (
                id INTEGER PRIMARY KEY, session TEXT NOT NULL, offset INTEGER NOT NULL,
                dirty INTEGER NOT NULL DEFAULT 1, UNIQUE(session, offset))""")
    db.execute("""CREATE INDEX IF NOT EXISTS receipt_index_dirty
                ON journal_receipt_index(session, offset) WHERE dirty=1""")
    for event, condition, row in (
        ("INSERT", RESEARCH_ENTRY.format(row="NEW"), "NEW"),
        ("UPDATE OF document, record, event",
         f"{RESEARCH_ENTRY.format(row='NEW')} OR {RESEARCH_ENTRY.format(row='OLD')}", "NEW"),
        ("DELETE", RESEARCH_ENTRY.format(row="OLD"), "OLD"),
    ):
        # Triggers touch only ordinary SQLite tables so receipt delivery never depends on FTS5.
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS journal_receipt_{event.split()[0].lower()}
                    AFTER {event} ON entry WHEN {condition} BEGIN
                        INSERT INTO journal_receipt_index(session,offset) VALUES ({row}.session,{row}.offset)
                        ON CONFLICT(session,offset) DO UPDATE SET dirty=1;
                    END""")
    has_receipt_index = db.execute("SELECT 1 FROM sqlite_master WHERE type='index' AND name=?",
                                   (RESEARCH_RECEIPTS_INDEX_NAME,)).fetchone()
    # Older journals can seed the text index even if they have not used the recent-receipts view.
    index = f" INDEXED BY {RESEARCH_RECEIPTS_INDEX_NAME}" if has_receipt_index else ""
    db.execute("INSERT OR IGNORE INTO journal_receipt_index(session,offset) "
               f"SELECT e.session,e.offset FROM entry e{index} WHERE "
               + RESEARCH_ENTRY.format(row="e"))


INDEX_EXISTS = "SELECT 1 FROM sqlite_master WHERE type='table' AND name='journal_receipt_search'"
DIRTY_RECEIPTS = (" FROM journal_receipt_index i JOIN binding b USING(session) "
                  "WHERE i.dirty=1 AND b.project=? AND b.lab=?")


def refresh_index(db, destination):
    dirty_ids = "SELECT i.id" + DIRTY_RECEIPTS + " ORDER BY i.id LIMIT ?"
    batch = (*destination, REFRESH_LIMIT)
    db.execute("DELETE FROM journal_receipt_search WHERE rowid IN (" + dirty_ids + ")", batch)
    fields = db.execute(
        "SELECT i.id,json_extract(e.document,'$.subject'),json_extract(e.document,'$.fields.summary') "
        "FROM journal_receipt_index i JOIN entry e USING(session,offset) WHERE i.id IN (" + dirty_ids + ") AND "
        + RESEARCH_ENTRY.format(row="e"), batch,
    )
    db.executemany("INSERT INTO journal_receipt_search(rowid,title,summary) VALUES (?,?,?)",
                   ((key, fold_text(title).replace("\0", "\1"), fold_text(summary or "").replace("\0", "\1"))
                    for key, title, summary in fields))
    db.execute("UPDATE journal_receipt_index SET dirty=0 WHERE id IN (" + dirty_ids + ")", batch)


def indexed_rows(db, destination, select, match):
    db.execute("BEGIN")
    try:
        if not db.execute(INDEX_EXISTS).fetchone() or db.execute("SELECT 1" + DIRTY_RECEIPTS + " LIMIT 1", destination).fetchone():
            db.rollback()
            db.execute("BEGIN IMMEDIATE")
            if not db.execute(INDEX_EXISTS).fetchone():
                initialize_index(db)
            refresh_index(db, destination)
            db.commit()
            db.execute("BEGIN")
        # Include receipts still waiting for indexing so a bounded build never hides a match.
        return db.execute(
            "WITH candidates(id) AS (SELECT rowid FROM journal_receipt_search WHERE journal_receipt_search MATCH ? "
            "UNION ALL SELECT i.id" + DIRTY_RECEIPTS + ") " + select + " FROM candidates "
            "CROSS JOIN journal_receipt_index i USING(id) "
            "CROSS JOIN entry e ON e.session=i.session AND e.offset=i.offset "
            "CROSS JOIN binding b ON b.session=i.session WHERE " + CONFIRMED_RESEARCH_FILTER + " GROUP BY e.record",
            (match, *destination, *destination),
        )
    except sqlite3.OperationalError as error:
        if not any(detail in str(error) for detail in INDEX_UNAVAILABLE):
            raise
        db.rollback()
        return None
