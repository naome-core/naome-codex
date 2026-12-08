"""Exercise separate archives and delayed local receipt retries in one Codex chat."""

import json
import os
import sqlite3
from contextlib import closing
import tempfile
from pathlib import Path

from integration import NAO, cli, initialize, instrument_cli, invoke, prompt, value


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
            f"if args[1:3] == [{str(lab_b / 'archive.sqlite')!r}, 'put'] and Path({str(hold)!r}).exists():\n"
            "    sys.exit(72)\n"
        )
        settings = {"nao": str(wrapper), "projects": {"fixture": {
            "workspace": str(workspace), "default_lab": "A",
            "labs": {"A": {"directory": str(lab_a)}, "B": {"directory": str(lab_b)}},
        }}}
        project = settings["projects"]["fixture"]
        config.write_text(json.dumps(settings))
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(journal))
        session = "one-codex-chat"

        def archive(token, title):
            return value(env, "capture_research", binding_token=token, category="hypothesis", detail="full",
                         title=title, summary="A distinct local destination.", sources=[])

        def tool_event(turn, identifier):
            return invoke(env, "hook", {"hook_event_name": "PostToolUse", "cwd": str(workspace),
                                        "session_id": session, "turn_id": turn, "tool_name": "Bash",
                                        "tool_use_id": identifier, "tool_input": {}, "tool_response": {"exit_code": 0}})

        missing = value(env, "select_lab", error=True, binding_token="", lab="A")
        assert "Settings → Hooks" in missing and "send a new message" in missing
        a, _ = prompt(env, workspace, session, "one")
        first = archive(a, "Evidence for A")
        assert first["lab"] == "A" and first["local_record"]

        hold.touch()
        b, _ = prompt(env, workspace, session, "two")
        assert value(env, "select_lab", binding_token=b, lab="B")["lab"] == "B"
        pending = archive(b, "Evidence for B")
        assert pending["lab"] == "B" and pending["local_record"] is None and pending["pending_local"] == 1
        assert tool_event("two", "deferred") == {}
        assert value(env, "archive_tool_event", binding_token=b, tool_call_id="deferred")["pending_local"] == 2
        assert "before recording" in value(env, "select_lab", error=True, binding_token=b, lab="A", remember=True)

        a2, context = prompt(env, workspace, session, "three")
        assert "2 pending local writes" in context
        status = value(env, "research_status", binding_token=a2)
        assert status["lab"] == "A" and status["pending_local"] == 0 and status["chat_pending_local"] == 2
        assert "no valid" in value(env, "research_status", error=True, binding_token=b)
        assert "no longer" in json.dumps(invoke(env, "hook", {
            "hook_event_name": "UserPromptSubmit", "cwd": str(workspace), "session_id": session, "turn_id": "two",
        }))

        removed = project["labs"].pop("B")
        # Recovery uses the real executable directly. The failure injector is only needed while B is held.
        settings["nao"] = str(NAO)
        config.write_text(json.dumps(settings))
        hold.unlink()
        assert tool_event("two", "unconfigured") == {}
        assert value(env, "retry_research_delivery", binding_token=a2)["chat_pending_local"] == 2
        project["labs"]["B"] = removed
        config.write_text(json.dumps(settings))
        late = tool_event("two", "late")
        assert late == {} and tool_event("two", "late") == late
        assert value(env, "inspect_research", error=True, binding_token=a2, tool_call_id="late")
        recovered = value(env, "retry_research_delivery", binding_token=a2)
        assert recovered["chat_pending_local"] == 0, recovered

        selected = value(env, "lookup_research", binding_token=a2, lab="B")["records"][0]
        assert selected["title"] == "Evidence for B"
        head = cli(lab_b, "snapshot", "Archive B", "--root", selected["record_id"])
        assert cli(lab_b, "show", head, selected["record_id"])["subject"] == "Evidence for B"
        assert value(env, "lookup_research", binding_token=a2)["records"][0]["record_id"] == first["local_record"]
        with closing(sqlite3.connect(journal)) as db, db:
            assert db.execute("SELECT count(*) FROM entry WHERE record IS NULL").fetchone()[0] == 1

        del project["default_lab"]
        config.write_text(json.dumps(settings))
        unselected, context = prompt(env, workspace, session, "four")
        assert "No lab is selected" in context
        assert "Use select_lab" in value(env, "capture_research", error=True, binding_token=unselected,
                                        category="hypothesis", title="Needs a lab", summary="No default.", sources=[])
        value(env, "select_lab", binding_token=unselected, lab="B", remember=True)
        lookup = value(env, "inspect_research", binding_token=unselected, tool_call_id="late", view="record")
        assert lookup["fields"]["codex_turn"] == "two" and lookup["lab"] == "B"
        assert lookup["archive_state"] == "journal_only"
        question = value(env, "capture_research", binding_token=unselected, category="question",
                         title="Study in B", summary="Compare B readings.", sources=[])["local_record"]
        other_chat, _ = prompt(env, workspace, "other-chat", "resume")
        value(env, "select_lab", binding_token=other_chat, lab="A")
        assert "selected project and lab" in value(env, "resume_research", error=True,
                                                 binding_token=other_chat, question=question)
        _, remembered = prompt(env, workspace, session, "five")
        assert "Selected lab B" in remembered
        print("PASS: lab routing, late events, destination retention, and local retry.")


if __name__ == "__main__":
    main()
