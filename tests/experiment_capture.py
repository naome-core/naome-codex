"""Verify acquisition, invocation-time provenance, retries and explicit study resumption."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from integration import ENTRY, NAO, call, cli, initialize, invoke, prompt, value


def check(root):
    work, lab, cfg = root / "work", root / "lab", root / "config.json"
    work.mkdir()
    initialize(lab)
    cfg.write_text(json.dumps({"nao": str(NAO), "projects": {"study": {"workspace": str(work), "lab": str(lab)}}}))
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
    chat, turn = "fixture", "start"
    token, _ = prompt(env, work, chat, turn)

    def tool(name, **args):
        return value(env, name, binding_token=token, **args)

    def capture(kind, title, **args):
        return tool("capture_research", category=kind, title=title, summary=title, sources=[], **args)

    def hook(event, name, identifier, **args):
        return invoke(env, "hook", {"hook_event_name": event, "session_id": chat, "turn_id": turn, "cwd": str(work),
                                    "tool_name": name, "tool_use_id": identifier, "tool_input": {}, **args})

    def read(identifier, **kw):
        return tool("inspect_research", tool_call_id=identifier, **kw)

    meter = "mcp__bench__measure_naome_latency"
    scalar = {"quantity": "latency", "value": 42, "unit": "ms"}
    response = {"isError": False, "structuredContent": {"measurement": scalar, "private": "unarchived tool data"}}
    hook("PreToolUse", meter, "routine")
    qa = capture("question", "Question A")["local_record"]
    ma = capture("method", "Plan A")["local_record"]
    for identifier in ("late", "replicate"):
        assert hook("PreToolUse", meter, identifier) == {}
    qb = capture("question", "Question B")["local_record"]
    mb = capture("method", "Plan B")["local_record"]
    # Replay of a start must not rebind A to B. An invocation outside research stays metadata-only.
    hook("PreToolUse", meter, "late")
    hook("PostToolUse", meter, "routine", tool_response=response)
    assert read("routine")["category"] == "observation" and "measurement" not in read("routine")
    receipts = []
    for identifier in ("replicate", "late"):
        hook("PostToolUse", meter, identifier, tool_response=response)
        measured = read(identifier)
        assert measured["measurement"] == scalar and measured["acquisition"] == "tool_structured_content"
        assert measured["execution_status"] == "succeeded" and measured["context_basis"] == "invocation"
        receipts.append(measured["record_id"])
    assert receipts[0] != receipts[1]
    head = cli(lab, "snapshot", "Verify acquisition context")
    native = cli(lab, "show", head, receipts[1])
    assert {e["role"]: e["target"] for e in native["inputs"]} == {"question": qa, "plan": ma}
    assert native["fields"]["value"] == 42 and "unarchived tool data" not in json.dumps(native)
    assert hook("PostToolUse", meter, "late", tool_response=response) == {
        "hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": f"NAOME measurement {receipts[1]}."}}
    hook("PreToolUse", meter, "late")
    assert "unmatched_tool_starts" not in tool("research_status")
    hook("PostToolUse", meter, "orphan", tool_response=response)
    orphan = read("orphan")
    assert not orphan.get("inputs") and orphan["context_basis"] == "unobserved_start"
    wrong = {**scalar, "value": 24}
    assert "differs" in capture("measurement", "Wrong transcription", measurement=wrong, error=True,
                                inputs=[{"role": "evidence", "target": receipts[1]}])
    checked = tool("capture_research", category="claim", sources=[], assertion=scalar,
                   inputs=[{"role": "reading", "target": receipts[1]}])
    assert checked["review"]["state"] == "supported_by_reading"
    assert "refutes" in tool("capture_research", category="claim", sources=[], assertion=wrong, error=True,
                             inputs=[{"role": "reading", "target": receipts[1]}])
    for name in ("mcp__naome_metrics__measure", "mcp__naome__capture_research"):
        hook("PreToolUse", name, name)
        hook("PostToolUse", name, name, tool_response=response)
    assert read("mcp__naome_metrics__measure")["measurement"] == scalar
    assert read("mcp__naome__capture_research", error=True)
    # Same text-only response as the Bash host: stdout alone does not establish the process result.
    for identifier, output, status in (("text", "done", "unknown"), ("error", {**response, "isError": True}, "failed"),
                                       ("bad-types", {"exit_code": False, "isError": 0}, "unknown")):
        hook("PreToolUse", "Bash", identifier)
        reported = hook("PostToolUse", "Bash", identifier, tool_response=output)
        assert "NAOME observation 1:" in reported["hookSpecificOutput"]["additionalContext"]
        assert read(identifier)["execution_status"] == status and "measurement" not in read(identifier)
    hook("PreToolUse", meter, "delayed")
    assert tool("research_status")["unmatched_tool_starts"] == 1
    assert "without a recorded completion" in hook("Stop", "", "")["systemMessage"]
    stop_id = tool("research_status")["local_record"]
    stop = tool("inspect_research", record_id=stop_id)
    assert stop["hook_event"] == "Stop" and stop["unmatched_tool_starts"] == 1
    acquired = tool("lookup_research", query=receipts[1])
    assert acquired["hits"][0]["record_id"] == receipts[1] and acquired["hits"][0]["exact_id"]
    assert tool("lookup_research", query=stop_id)["hits"] == []
    turn = "continue"
    token, _ = prompt(env, work, chat, turn)
    assert "different question" in tool("resume_research", question=qa, plan=mb, error=True)
    assert tool("resume_research", question=qa, plan=ma) == {"question": qa, "plan": ma}
    hook("PreToolUse", meter, "resumed")
    hook("PostToolUse", meter, "resumed", tool_response=response)
    assert {e["target"] for e in read("resumed")["inputs"]} == {qa, ma}
    turn = "start"
    hook("PostToolUse", meter, "delayed", tool_response=response)
    assert {e["target"] for e in read("delayed")["inputs"]} == {qb, mb}
    turn = "continue"
    assert read("resumed")["record_id"] in {r["record_id"] for r in tool("lookup_research", limit=10)["records"]}
    original = chat, turn, token
    chat, turn = "other-chat", "start"
    token, _ = prompt(env, work, chat, turn)
    assert "selected chat and lab" in tool("resume_research", question=qa, plan=ma, error=True)
    assert tool("resume_research", question=qa) == {"question": qa}
    new_plan = capture("method", "Repeat the prior experiment")["local_record"]
    assert tool("inspect_research", record_id=new_plan)["inputs"] == [{"role": "question", "target": qa}]
    hook("PreToolUse", meter, "earlier-chat")
    assert tool("resume_research", question=qb) == {"question": qb}
    hook("PostToolUse", meter, "earlier-chat", tool_response=response)
    assert {e["target"] for e in read("earlier-chat")["inputs"]} == {qa, new_plan}
    hook("PreToolUse", meter, "second-context")
    hook("PostToolUse", meter, "second-context", tool_response=response)
    second_context = read("second-context")
    assert second_context["inputs"] == [{"role": "question", "target": qb}]
    recent = tool("lookup_research", limit=10)
    recent_ids = [record["record_id"] for record in recent["records"]]
    assert second_context["record_id"] in recent_ids and stop_id not in recent_ids
    with closing(sqlite3.connect(env["NAOME_CODEX_STATE"])) as writer, closing(
        sqlite3.connect(env["NAOME_CODEX_STATE"])
    ) as reader:
        writer.execute("DROP INDEX entry_research_receipts")
        writer.execute("BEGIN IMMEDIATE")
        assert tool("lookup_research", limit=10) == recent
        assert reader.execute("SELECT 1 FROM sqlite_master WHERE name='entry_research_receipts'").fetchone() is None
        writer.rollback()
        assert tool("lookup_research", limit=10) == recent
        assert reader.execute("SELECT 1 FROM sqlite_master WHERE name='entry_research_receipts'").fetchone()
    query_card = call(env, "show_research", binding_token=token, query=read("earlier-chat")["record_id"])
    assert query_card["_meta"]["naome/research-block"]["measurement_display"] == {
        "quantity": "latency", "value": "42", "unit": "ms",
    }
    chat, turn, token = original

    # Pin the file bytes in the journal on capture. Delivery must not reopen the live workspace file.
    file = work / "probe.json"
    raw = b'{ "quantity": "latency", "value": 42, "unit": "ms" }\r\n'
    file.write_bytes(raw)
    lab.rename(root / "unavailable")
    def from_file(**kw):
        return tool("capture_research", category="measurement", measurement_file=file.name, sources=[], **kw)
    assert "differs" in from_file(measurement=wrong, error=True)
    queued = from_file()
    assert queued["local_record"] is None and queued["pending_local"] == 1
    assert from_file()["offset"] == queued["offset"]
    file.write_text(json.dumps(wrong))
    (root / "unavailable").rename(lab)
    assert tool("retry_research_delivery")["pending_local"] == 0
    rid = tool("lookup_research")["records"][0]["record_id"]
    measurement = tool("inspect_research", record_id=rid)
    assert measurement["measurement"] == scalar and measurement["artifact"]["sha256"] == hashlib.sha256(raw).hexdigest()
    head = cli(lab, "snapshot", "Restore the original file")
    stored = cli(lab, "show", head, rid)
    descriptor = measurement["artifact"]["descriptor"]
    assert [(e["target"], e["qualifier"]) for e in stored["inputs"] if e["role"] == "payload"] == [(descriptor, "")]
    assert {e["target"] for e in stored["inputs"]} == {qa, ma, descriptor}
    recovered = root / "restored.json"
    cli(lab, "recover", head, descriptor, recovered, "--bytes", str(len(raw)))
    assert recovered.read_bytes() == raw
    file_claim = tool("capture_research", category="claim", sources=[], assertion=scalar,
                      inputs=[{"role": "reading", "target": rid}])
    assert file_claim["review"]["state"] == "supported_by_reading" and not file_claim["review"]["limited_coverage"]
    file.write_bytes(raw)
    assert from_file()["local_record"] == rid
    for invalid in (b'{"value":0,"quantity":"rate","value":1,"unit":"Hz"}', b'{"unexpected":"private"}',
                    b' ' * 16385):
        file.write_bytes(invalid)
        assert from_file(error=True)
    external = root / "external.json"
    external.write_bytes(raw)
    assert tool("capture_research", error=True, category="measurement", sources=[], measurement_file="../external.json")
    if os.name != "nt":
        file.unlink()
        file.symlink_to(external)
        assert from_file(error=True)


def worktree_file(root):
    primary, linked, lab = root / "primary", root / "linked", root / "lab"
    initialize(lab)
    subprocess.run(["git", "init", "-q", str(primary)], check=True)
    tracked = primary / "probe.json"
    tracked.write_text('{"quantity":"latency","value":24,"unit":"ms"}')
    subprocess.run(["git", "-C", str(primary), "add", "probe.json"], check=True)
    subprocess.run(["git", "-C", str(primary), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture"], check=True)
    subprocess.run(["git", "-C", str(primary), "worktree", "add", "-q", "--detach", str(linked)], check=True)
    (linked / "probe.json").write_text('{"quantity":"latency","value":42,"unit":"ms"}')
    cfg = root / "config.json"
    cfg.write_text(json.dumps({"nao": str(NAO), "projects": {"timing": {"workspace": str(primary), "lab": str(lab)}}}))
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
    token, _ = prompt(env, linked, "worktrees", "run")
    result = value(env, "capture_research", binding_token=token, category="measurement", measurement_file="probe.json", sources=[])
    measured = value(env, "inspect_research", binding_token=token, record_id=result["local_record"])
    assert measured["measurement"]["value"] == 42


def interleaved_delivery(root):
    with patch.object(sys, "path", [str(ENTRY.parent), *sys.path]):
        from archive_search import SearchSession
        from bridge import Bridge
        from mcp_server import dispatch

    lab, work, cfg = (root / name for name in ("lab", "work", "config.json"))
    initialize(lab)
    work.mkdir()
    (work / "probe.json").write_text('{"quantity":"displacement","value":-42,"unit":"mm"}')
    cfg.write_text(json.dumps({"nao": str(NAO), "projects": {"study": {"workspace": str(work), "lab": str(lab)}}}))
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
    token, _ = prompt(env, work, "interleaved", "write")
    args = {"binding_token": token, "category": "measurement", "measurement_file": "probe.json",
            "sources": [], "display": True}
    request = {"method": "tools/call", "params": {"name": "capture_research", "arguments": args}}
    archive = Bridge.archive

    def confirm_after_read(bridge, binding, offset):
        queued = archive(bridge, binding, offset, budget=0)
        assert queued["local_record"] is None
        confirmed = archive(Bridge(), binding, offset)
        assert confirmed["local_record"]
        return queued

    with patch.dict(os.environ, env), patch.object(Bridge, "archive", confirm_after_read), SearchSession() as session:
        reply = dispatch(request, session)
    assert not reply["isError"] and "structuredContent" not in reply
    status = json.loads(reply["content"][0]["text"])
    assert status["local_record"] is None and status["pending_local"] == 1
    retried = call(env, "capture_research", **args)
    identifier = retried["structuredContent"]["record_id"]
    record = value(env, "inspect_research", binding_token=token, record_id=identifier, view="record")
    payload = {"role": "payload", "target": record["fields"]["artifact"]["descriptor"]}
    assert payload in retried["_meta"]["naome/research-block"]["inputs"]
    progress = json.loads(retried["content"][0]["text"])
    assert progress == {"local_record": identifier, "pending_local": 0}
    assert [row["record_id"] for row in value(env, "lookup_research", binding_token=token, limit=10)["records"]] == [
        identifier,
    ]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        check(root)
        worktree_file(root / "worktree-case")
        interleaved_delivery(root / "interleaved-case")
    print("PASS: invocation context, structured acquisition, file recovery and coherent interleaved receipts.")
