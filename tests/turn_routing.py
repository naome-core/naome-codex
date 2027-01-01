"""Exercise separate archives and delayed local receipt retries in one Codex chat."""

import json
import sqlite3
from contextlib import closing
import tempfile
from pathlib import Path

from integration import NAO, cli, environment, initialize, instrument_cli, start_turn, value


def main():
    with tempfile.TemporaryDirectory(prefix="naome-turn-routing-") as scratch:
        root = Path(scratch).resolve()
        workspace, lab_a, lab_b = (root / name for name in ("work", "a", "b"))
        workspace.mkdir()
        for lab in (lab_a, lab_b):
            initialize(lab)
        config, journal, hold = (root / name for name in ("config.json", "journal.sqlite", "hold"))
        wrapper = instrument_cli(root / "protocol-wrapper.py",
            "import os, sys\n"
            "from pathlib import Path\n"
            "args = sys.argv[1:]\n"
            f"if args[1:4] == [{str(lab_b / 'evidence.nao')!r}, '--full-ids', 'put'] and Path({str(hold)!r}).exists():\n"
            "    sys.exit(72)\n"
        )
        settings = {"nao": str(wrapper), "projects": {"fixture": {
            "workspace": str(workspace), "default_lab": "A",
            "labs": {"A": {"directory": str(lab_a)}, "B": {"directory": str(lab_b)}},
        }}}
        project = settings["projects"]["fixture"]
        config.write_text(json.dumps(settings))
        env = environment(config, journal)
        session = "one-codex-chat"

        def archive(meta, title):
            return value(env, "capture_research", meta=meta, category="hypothesis", detail="full",
                         title=title, summary="A distinct local destination.", sources=[])

        missing = value(env, "select_lab", error=True, lab="A")
        assert "unique workspace" in missing
        a, _ = start_turn(env, workspace, session, "one")
        first = archive(a, "Evidence for A")
        assert first["lab"] == "A" and first["local_record"]

        hold.touch()
        b, _ = start_turn(env, workspace, session, "two")
        assert value(env, "select_lab", meta=b, lab="B")["lab"] == "B"
        pending = archive(b, "Evidence for B")
        assert pending["lab"] == "B" and pending["local_record"] is None and pending["pending_local"] == 1
        assert archive(b, "Evidence for B")["offset"] == pending["offset"]
        assert "before recording" in value(env, "select_lab", error=True, meta=b, lab="A", remember=True)

        a2, status = start_turn(env, workspace, session, "three")
        assert status["lab"] == "A" and status["pending_local"] == 0 and status["chat_pending_local"] == 1
        # A diagnostic does not record a route. Selecting the new turn's lab does.
        assert value(env, "research_status", meta=b)["lab"] == "B"
        assert value(env, "select_lab", meta=a2, lab="A")["lab"] == "A"
        assert "no longer" in value(env, "research_status", error=True, meta=b)

        removed = project["labs"].pop("B")
        # Recovery uses the real executable directly. The failure injector is only needed while B is held.
        settings["nao"] = str(NAO)
        config.write_text(json.dumps(settings))
        hold.unlink()
        assert value(env, "retry_research_delivery", meta=a2)["chat_pending_local"] == 1
        project["labs"]["B"] = removed
        config.write_text(json.dumps(settings))
        assert "no longer" in value(env, "capture_research", meta=b, category="question",
                                    title="Late turn", summary="Invalidated by a new task.", error=True)
        recovered = value(env, "retry_research_delivery", meta=a2)
        assert recovered["chat_pending_local"] == 0, recovered

        selected = value(env, "lookup_research", meta=a2, lab="B")["records"][0]
        assert selected["title"] == "Evidence for B"
        head = cli(lab_b, "snapshot", "Archive B", "--root", selected["record_id"])
        assert cli(lab_b, "show", head, selected["record_id"])["subject"] == "Evidence for B"
        assert value(env, "lookup_research", meta=a2)["records"][0]["record_id"] == first["local_record"]
        with closing(sqlite3.connect(journal)) as db, db:
            assert db.execute("SELECT count(*) FROM entry WHERE record IS NULL").fetchone()[0] == 0

        del project["default_lab"]
        config.write_text(json.dumps(settings))
        unselected, context = start_turn(env, workspace, session, "four")
        assert context["lab"] is None
        assert "Use select_lab" in value(env, "capture_research", error=True, meta=unselected,
                                        category="hypothesis", title="Needs a lab", summary="No default.", sources=[])
        value(env, "select_lab", meta=unselected, lab="B", remember=True)
        assert value(env, "inspect_research", meta=unselected, record_id=selected["record_id"])["lab"] == "B"
        question = value(env, "capture_research", meta=unselected, category="question",
                         title="Study in B", summary="Compare B readings.", sources=[])["local_record"]
        other_chat, _ = start_turn(env, workspace, "other-chat", "resume")
        value(env, "select_lab", meta=other_chat, lab="A")
        assert "selected project and lab" in value(env, "resume_research", error=True,
                                                 meta=other_chat, question=question)
        _, remembered = start_turn(env, workspace, session, "five")
        assert remembered["lab"] == "B"
        print("PASS: lab routing, stale requests, destination retention, and local retry.")


if __name__ == "__main__":
    main()
