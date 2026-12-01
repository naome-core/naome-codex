"""Exercise an upgrade with two incompatible archives and an outstanding journal entry."""

import gzip
import json
import os
import sqlite3
from contextlib import closing
import tempfile
from pathlib import Path

from integration import NAO, call, cli, initialize, prompt, value

FIXTURES = Path(__file__).with_name("fixtures")


def main():
    fixtures = json.loads((FIXTURES / "legacy-archives.json").read_text())
    with tempfile.TemporaryDirectory(prefix="naome-archive-upgrade-") as scratch:
        root = Path(scratch).resolve()
        workspace, config, journal = (root / name for name in ("workspace", "config.json", "journal.sqlite"))
        workspace.mkdir()
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(journal))
        settings = {"nao": str(NAO), "naome": str(root / "retired-executable"), "projects": {"fixture": {
            "workspace": str(workspace), "default_lab": "alpha", "labs": {},
        }}}
        labs = settings["projects"]["fixture"]["labs"]
        with closing(sqlite3.connect(journal)) as db, db:
            db.executescript("""
                CREATE TABLE binding (
                    session TEXT PRIMARY KEY, project TEXT NOT NULL, job TEXT,
                    lab TEXT NOT NULL, token TEXT NOT NULL UNIQUE, UNIQUE(lab, job)
                );
                CREATE TABLE entry (
                    session TEXT NOT NULL, offset INTEGER NOT NULL, event TEXT NOT NULL,
                    document TEXT NOT NULL, job TEXT, stream_offset INTEGER, record TEXT, head TEXT,
                    captured_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(session, offset), UNIQUE(session, event)
                );
            """)
            for name, data in fixtures.items():
                lab = root / name
                lab.mkdir()
                (lab / "archive.sqlite").write_bytes(gzip.decompress((FIXTURES / f"legacy-{name}.sqlite.gz").read_bytes()))
                labs[name] = {"directory": str(lab), "search_head": data["snapshot"]}
                session = "legacy-" + name
                db.execute("INSERT INTO binding VALUES (?,?,?,?,?)", (session, "fixture", data["job"], str(lab), session))
                # Beta was written to the archive before its SQLite receipt was committed.
                db.execute("INSERT INTO entry VALUES (?,0,?,?,?,?,?,NULL,?)", (
                    session, data["event"], json.dumps(data["document"]), data["job"],
                    0 if data["job"] else None, None if name == "beta" else data["record"], data["captured_at"],
                ))
        config.write_text(json.dumps(settings))

        token, context = prompt(env, workspace, "legacy-beta", "upgraded")
        assert "Unsupported archive layout" in context
        for name, data in fixtures.items():
            message = value(env, "search_research", error=True, binding_token=token, lab=name, query=data["record"])
            assert "Unsupported archive layout" in message and "new lab directory" in message
        alpha = fixtures["alpha"]
        recent = call(env, "list_recent_research", binding_token=token, lab="alpha")
        assert recent["structuredContent"]["records"][0]["record_id"] == alpha["record"]
        details = recent["_meta"]["naome/research-details"][alpha["record"]]
        assert details["summary"] == alpha["document"]["fields"]["summary"]
        assert value(env, "list_recent_research", binding_token=token, lab="beta")["records"] == []

        current = root / "current"
        initialize(current)
        labs["current"] = {"archive": {"directory": str(current), "nao": str(NAO)}}
        project = settings["projects"]["fixture"]
        project.update(managed=True, default_lab="beta")
        config.write_text(json.dumps(settings))
        assert "Unsupported archive layout" in value(env, "create_project", error=True, project="fixture")
        project["default_lab"] = "current"
        config.write_text(json.dumps(settings))
        assert value(env, "create_project", project="fixture")["lab"]["directory"] == str(current)
        token, _ = prompt(env, workspace, "legacy-beta", "current-archive")
        retried = value(env, "retry_research_delivery", binding_token=token)
        assert retried["pending_local"] == 0 and retried["chat_pending_local"] == 1
        assert "Unsupported archive layout" in retried["local_retry"]
        assert value(env, "list_recent_research", binding_token=token)["records"] == []

        # A pinned lab must use its own binary for status, delivery and search.
        settings["nao"] = str(root / "unavailable-global-cli")
        config.write_text(json.dumps(settings))
        assert value(env, "create_project", project="fixture")["lab"]["directory"] == str(current)
        receipt = value(env, "record_research", binding_token=token, category="question", title="New evidence",
                        summary="Can the new archive accept evidence?", sources=[])
        assert receipt["lab"] == "current"
        identifier = receipt["local_record"]
        head = cli(current, "snapshot", "Current archive", "--root", identifier)
        labs["current"]["search_head"] = head
        config.write_text(json.dumps(settings))
        found = value(env, "lookup_research", binding_token=token, query=identifier)
        assert found["head"] == head and found["hits"][0]["record_id"] == identifier
        assert cli(current, "show", head, identifier)["subject"] == "New evidence"
        labs["current"]["archive"]["nao"] = "relative/path"
        config.write_text(json.dumps(settings))
        assert "absolute nao" in value(env, "create_project", error=True, project="fixture")
        for name in fixtures:
            original = gzip.decompress((FIXTURES / f"legacy-{name}.sqlite.gz").read_bytes())
            assert (root / name / "archive.sqlite").read_bytes() == original
        with closing(sqlite3.connect(journal)) as db, db:
            assert db.execute("PRAGMA user_version").fetchone()[0] > 0
            pending = db.execute("SELECT b.lab,e.job FROM entry e JOIN binding b USING(session) WHERE e.record IS NULL")
            assert pending.fetchall() == [(str(root / "beta"), fixtures["beta"]["job"])]
        print("PASS: legacy archive bytes, receipts and pending destinations survive the switch to a new archive.")


if __name__ == "__main__":
    main()
