"""Exercise Codex's text-only Bash callback, its host completion item and exact report capture."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from integration import ENTRY, NAO, cli, initialize, invoke, prompt, value


def check(root):
    work, external, lab = [root / name for name in ("work", "research", "lab")]
    work.mkdir()
    external.mkdir()
    initialize(lab)
    config, journal = root / "config.json", root / "journal.sqlite"
    config.write_text(json.dumps({"nao": str(NAO), "projects": {
        "study": {"workspace": str(work), "lab": str(lab), "artifact_roots": {"trial": str(external)}}
    }}))
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(journal), CODEX_SQLITE_HOME=str(root))
    with closing(sqlite3.connect(root / "thread_history_1.sqlite")) as host:
        host.execute("CREATE TABLE thread_items(thread_id,turn_id,item_id,item_type,item_json, "
                     "PRIMARY KEY(thread_id,turn_id,item_id))")

        def history(call_id, status, code, *, chat="acceptance", turn="first"):
            with host:
                host.execute("INSERT OR REPLACE INTO thread_items VALUES (?,?,?,'commandExecution',?)",
                             (chat, turn, call_id, json.dumps({"id": call_id, "type": "commandExecution",
                                                             "status": status, "exitCode": code})))

        token, _ = prompt(env, work, "acceptance", "first")

        def tool(name, **args):
            return value(env, name, binding_token=token, **args)

        def capture(kind, title, **args):
            return tool("capture_research", category=kind, title=title, summary=title, sources=[], **args)["local_record"]

        def hook(event, call_id, turn="first"):
            return invoke(env, "hook", {"hook_event_name": event, "cwd": str(work), "session_id": "acceptance",
                                        "turn_id": turn, "tool_name": "Bash", "tool_use_id": call_id,
                                        "tool_input": {"command": "run the check"},
                                        "tool_response": "exit_code=0\nProcess exited with code 0"})

        question = capture("question", "Can both runs be reconstructed?")
        method = capture("method", "Compare two observed executions")
        for identifier in ("immediate", "delayed", "late-history", "unknown"):
            hook("PreToolUse", identifier)
        history("immediate", "completed", 0)
        history("delayed", "inProgress", None)
        history("unknown", "completed", 0, chat="unrelated")
        history("unknown", "failed", 1, turn="other")
        for identifier in ("immediate", "late-history", "unknown"):
            hook("PostToolUse", identifier)
        token, _ = prompt(env, work, "acceptance", "second")
        history("delayed", "failed", 17)
        hook("PostToolUse", "delayed", "second")
        hook("PostToolUse", "delayed", "second")  # Idempotent late callback.
        read = lambda ident: tool("inspect_research", tool_call_id=ident)
        success, failed, unresolved, unknown = map(read, ("immediate", "delayed", "late-history", "unknown"))
        for event, code in ((success, 0), (failed, 17)):
            assert event["exit_code"] == code and event["execution_source"] == "codex_command_execution"
            assert event["execution_status"] == ("succeeded" if code == 0 else "failed")
            assert {edge["target"] for edge in event["inputs"]} == {question, method}
        assert all(e["execution_status"] == "unknown" and "exit_code" not in e for e in (unresolved, unknown))
        history("late-history", "failed", 23)
        tool("retry_research_delivery")
        resolved = read("late-history")
        assert resolved["exit_code"] == 23 and resolved["record_id"] != unresolved["record_id"]
        assert {"role": "previous-version", "target": unresolved["record_id"]} in resolved["inputs"]
        tool("retry_research_delivery")
        assert read("late-history") == resolved
        tool("resume_research", question=question, plan=method)
        artifact = {"file": "results.json", "root": "trial", "media_type": "application/json"}
        raw = b'{"value":6}\r\n'
        report = external / "results.json"
        report.write_bytes(raw)
        links = [{"role": "evidence", "target": e["record_id"]} for e in (success, failed)]
        def rejected(spec):
            return tool("capture_research", error=True, category="result", title="Rejected report",
                        summary="Check selected root.", sources=[], artifact_file=spec, inputs=links)
        assert rejected({**artifact, "root": "missing"})
        assert rejected({**artifact, "file": "../config.json"})
        if os.name != "nt":
            (external / "redirect").symlink_to(config)
            assert rejected({**artifact, "file": "redirect"})
            report.chmod(0)
            try:
                if not os.access(report, os.R_OK):
                    assert rejected(artifact)
            finally:
                report.chmod(0o600)
        result = capture("result", "Six units in the successful run", inputs=links, artifact_file=artifact)
        head = cli(lab, "snapshot", "Execution evidence")
    journal.unlink()
    report.unlink()
    graph = cli(lab, "question", question, "--head", head)
    ids = {row["id"] for row in graph["records"]}
    assert {question, method, result, failed["record_id"], success["record_id"], resolved["record_id"]} <= ids
    document = cli(lab, "show", head, result)
    saved = document["fields"]["artifact"]
    assert saved["root"] == "trial" and saved["bytes"] == len(raw)
    restored = root / "recovered.json"
    cli(lab, "recover", head, saved["descriptor"], restored, "--bytes", str(len(raw)))
    assert restored.read_bytes() == raw


def check_status(root):
    import sys
    sys.path.insert(0, str(ENTRY.parent))
    from bridge import Bridge
    from recording_status import EVENTS, recording_status

    hooks = {event: {"enabled": True, "trust": "trusted"} for event in EVENTS}
    env = {"NAOME_CODEX_CONFIG": str(root / "config.json"), "NAOME_CODEX_STATE": str(root / "status.sqlite")}
    with patch.dict(os.environ, env), patch("recording_status.installed_hooks", return_value=hooks) as inspect:
        bridge = Bridge()
        work = str(root / "work")
        assert recording_status(bridge, None, work)["recording"] == "turn_unbound"
        assert recording_status(bridge, None, str(root))["recording"] == "workspace_unenrolled"
        binding, _ = bridge.begin_turn("study", "card", "first", work)
        ready = recording_status(bridge, binding, None)
        assert (ready["recording"], ready["project"], ready["lab"]) == ("ready", "study", "default")
        hooks["postToolUse"]["trust"] = "modified"
        assert recording_status(bridge, binding, None)["recording"] == "hooks_inactive"
        inspect.return_value = None
        assert recording_status(bridge, binding, None)["recording"] == "hooks_unverified"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        check(root)
        check_status(root)
    print("PASS: shell status, original context, delayed history, file permissions, archive-only recovery and recording status.")
