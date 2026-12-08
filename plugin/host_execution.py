"""Read the host's structured completion for one witnessed Codex shell invocation."""

import json
import os
import time
import sqlite3
from contextlib import closing
from pathlib import Path


PENDING_SHELL = """CREATE TABLE IF NOT EXISTS pending_shell (
    session TEXT NOT NULL, offset INTEGER NOT NULL, checked INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(session,offset)
) WITHOUT ROWID"""


def command_outcome(session, turn, call_id):
    home = Path(os.environ.get("CODEX_SQLITE_HOME") or os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    if not home.is_absolute():
        return {}
    # Use the host's primary key and project only completion metadata. Neither
    # the command, its output nor any other conversation is needed here.
    uri = (home / "thread_history_1.sqlite").as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as db:
            row = db.execute("""
                SELECT json_extract(item_json,'$.status'), json_extract(item_json,'$.exitCode'),
                       json_type(item_json,'$.exitCode') FROM thread_items
                WHERE thread_id=? AND turn_id=? AND item_id=? AND item_type='commandExecution'
                AND json_extract(item_json,'$.id')=item_id AND json_extract(item_json,'$.type')=item_type
            """, (session, turn, call_id)).fetchone()
    except sqlite3.Error:
        return {}
    if row is None or row[0] not in ("completed", "failed", "declined"):
        return {}
    status, code, kind = row
    if kind == "integer" and (status, code == 0) in (("completed", True), ("failed", False)):
        return {"exit_code": code, "execution_status": "succeeded" if code == 0 else "failed",
                "execution_source": "codex_command_execution"}
    if status == "failed" and code is None:
        return {"execution_status": "failed", "execution_source": "codex_command_execution"}
    return {}


def reconcile_shells(bridge, db, binding):
    # A host projection can commit after PostToolUse. Keep the first observation and link
    # a successor when the final exit code becomes available. Check only this chat's labs.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='pending_shell'").fetchone():
        return
    pending = db.execute("""
        SELECT p.session,p.offset,b.project,b.lab,e.document,e.record
        FROM pending_shell p JOIN binding b USING(session) JOIN entry e USING(session,offset)
        WHERE b.project=? AND p.session IN (SELECT destination FROM turn_route WHERE session=?)
        AND e.record IS NOT NULL ORDER BY p.checked,p.offset LIMIT 16
    """, (binding["project"], binding["codex_session"])).fetchall()
    for row in pending:
        if not bridge.lab_allowed(row):
            continue
        document = json.loads(row["document"])
        fields = document["fields"]
        outcome = command_outcome(fields["codex_session"], fields["codex_turn"], fields["tool_call_id"])
        with db:
            db.execute("BEGIN IMMEDIATE")
            key = (row["session"], row["offset"])
            if "exit_code" not in outcome:
                db.execute("UPDATE pending_shell SET checked=? WHERE session=? AND offset=?", (time.time_ns(), *key))
                continue
            if not db.execute("DELETE FROM pending_shell WHERE session=? AND offset=?", key).rowcount:
                continue
            event = f"shell-result:{row['offset']}"
            fields.update(outcome, event_key=event)
            document["inputs"].append({"role": "previous-version", "target": row["record"]})
            db.execute("INSERT INTO entry(session,offset,event,document) "
                       "SELECT ?,COALESCE(MAX(offset)+1,0),?,? FROM entry WHERE session=?",
                       (row["session"], event, json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False),
                        row["session"]))
