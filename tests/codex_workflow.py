"""Run installed MCP calls through Codex using scripted loopback Responses events."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from codex_host import PLUGIN, ROOT
from integration import inventory, NAO, cli, initialize


def tool_reply(body, index):
    message, = (item for item in body["input"] if item.get("type") == "function_call_output"
                and item["call_id"] == f"call_{index}")
    content = message["output"]
    text = content[-1]["text"]
    return json.loads(text) if text.startswith("{") else {"error": text}


def lookup_diagnostic(reply, request):
    """Keep portable-install failures actionable without exposing tool output or thread data."""
    messages = {
        "Codex did not supply a unique workspace and active turn. Continue without recording.": "turn_unbound",
        "The local NAOME research bridge could not process the request.": "bridge_error",
        "This is no longer the active Codex turn.": "stale_turn",
        "The workspace changed during this Codex turn.": "workspace_changed",
        "This turn's workspace lab is no longer configured.": "lab_unavailable",
    }
    known_codes = {"archive_read_failed", "unavailable_input", "unsupported_archive_schema"}
    error, code = reply.get("error"), reply.get("code")
    category = messages.get(error, "other_error") if isinstance(error, str) else "unclassified_response"
    if isinstance(code, str) and code in known_codes:
        category = code
    meta = json.loads(request.get("client_metadata", {}).get("x-codex-turn-metadata", "{}"))
    return {"category": category, "workspace_metadata_present": bool(meta.get("workspaces"))}


class Responses(BaseHTTPRequestHandler):
    """Emit deterministic calls. This checks transport and guidance, never model choice."""

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_error(404)

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        n = len(self.server.requests)
        request = json.loads(body)
        self.server.requests.append(request)
        if not n:
            self.server.groups = [t for t in request["tools"] if t.get("name") == "mcp__naome"]
        # A cold install can miss discovery. End the script before issuing any unsupported calls.
        if len(self.server.groups) == 1 and n < len(self.server.calls):
            name, args = self.server.calls[n]
            if callable(args):
                args = args(tool_reply(self.server.requests[-1], n - 1))
            item = {"type": "function_call", "call_id": f"call_{n}", "namespace": "mcp__naome",
                    "name": name, "arguments": json.dumps(args)}
        else:
            item = {"type": "message", "id": "msg_final", "role": "assistant", "phase": "final_answer",
                    "content": [{"type": "output_text", "text": "Completed."}]}
        res = {"id": f"res_{n}", "object": "response", "status": "completed", "output": [item],
               "usage": {"input_tokens": 12, "output_tokens": 7, "total_tokens": 19}}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event, data in [("response.created", {"response": {"id": res["id"]}}),
                            ("response.output_item.done", {"item": item, "output_index": 0}),
                            ("response.completed", {"response": res})]:
            payload = json.dumps({"type": event, **data})
            self.wfile.write(f"event: {event}\ndata: {payload}\n\n".encode())


def exercise(root, codex, server, *, portable=False, package=None, wait_for_tools=True):
    home = root / "home"
    codex_home = home / ".codex"
    codex_home.mkdir(parents=True)
    config, journal, lab = home / "config.json", home / "journal.sqlite", home / "shared"
    marketplace = package or ROOT
    if portable:
        marketplace = root / "portable"
        catalog = Path(".agents/plugins/marketplace.json")
        (marketplace / catalog.parent).mkdir(parents=True)
        shutil.copyfile(ROOT / catalog, marketplace / catalog)
        shutil.copytree(ROOT / "plugin", marketplace / "plugin",
                        ignore=shutil.ignore_patterns(".codex-plugin", ".mcp.json", "__pycache__", "*.pyc"))
    if portable or package:
        # Both installations use platform defaults in an isolated home.
        if sys.platform.startswith("linux"):
            config = home / ".config/naome-codex/config.json"
            journal = home / ".local/state/naome-codex/journal.sqlite"
        else:
            data = home / ("AppData/Local" if os.name == "nt" else "Library/Application Support") / "NAOME Codex"
            config, journal = data / "config.json", data / "journal.sqlite"
    if not package:
        config.parent.mkdir(parents=True, exist_ok=True)
        initialize(lab)
    projects = {}
    trust = []
    for name in ("engine", "viewer", "notes"):
        folder = root / name
        folder.mkdir()
        if name != "notes":
            subprocess.run(["git", "init", "-q", folder], check=True)
        projects[name] = {"workspace": str(folder), "lab": str(lab), "shared_research": True}
        trust.append(f"[projects.{json.dumps(str(folder))}]\ntrust_level='trusted'\n")
    if not package:
        config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))
    # Qualify tool behavior with Codex waiting for the server handshake.
    # Default startup latency is a separate host observation.
    readiness = "mcp_optional_startup_grace_ms=0\n" if wait_for_tools else ""
    # A fresh Windows profile needs a sandbox backend for the requested workspace-write mode.
    windows_sandbox = "\n[windows]\nsandbox='unelevated'\n" if os.name == "nt" else ""
    (codex_home / "config.toml").write_text(
        readiness + "model='gpt-5.4'\nmodel_provider='fixture'\n[model_providers.fixture]\nname='Fixture'\n"
        f"base_url='http://127.0.0.1:{server.server_port}/v1'\nwire_api='responses'\n"
        "supports_websockets=false\n[analytics]\nenabled=false\n" + "".join(trust) + windows_sandbox)
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot", "COMSPEC", "PATHEXT", "TMP", "TEMP", "TMPDIR")
           if k in os.environ}
    # The non-Git fallback must use the exact host version being tested.
    host = Path(shutil.which(codex) or codex).absolute()
    env["PATH"] = str(host.parent) + os.pathsep + env["PATH"]
    env.update(HOME=str(home), USERPROFILE=str(home), CODEX_HOME=str(codex_home),
               LOCALAPPDATA=str(home / "AppData/Local"), APPDATA=str(home / "AppData/Roaming"),
               NO_PROXY="127.0.0.1,localhost", LANG="en_US.UTF-8")
    if not portable and not package:
        env.update(NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(journal))

    last_stderr = ""

    def invoke(*args, cwd=root):
        nonlocal last_stderr
        run = subprocess.run([codex, *args], env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                             capture_output=True, encoding="utf-8", timeout=35, check=False)
        last_stderr = run.stderr[-2200:]
        assert run.returncode == 0, (args, last_stderr)
        return run.stdout

    invoke("plugin", "marketplace", "add", marketplace)
    invoke("plugin", "add", "--json", PLUGIN)
    if package:
        assert not config.exists() and not journal.exists() and not list(home.rglob("evidence.nao"))

    def task(project, calls, *, sandbox="workspace-write"):
        server.calls, server.requests = calls, []
        output = invoke("exec", "--json", "--sandbox", sandbox, "--skip-git-repo-check",
                        "Investigate slow search in this project.",
                        cwd=root / project)
        assert server.requests, output[-1500:]
        request = server.requests[0]
        metadata = json.loads(request.get("client_metadata", {}).get("x-codex-turn-metadata", "{}"))
        assert metadata.get("sandbox_mode") == sandbox, (
            "Codex selected a different sandbox mode", sandbox, metadata.get("sandbox_mode"))
        assert len(server.groups) == 1, (f"Expected one NAOME tool group in the first request for {project}, "
                                         f"got {len(server.groups)}. No calls issued. {last_stderr}")
        group, = server.groups
        assert len(server.requests) == len(calls) + 1, output[-1500:]
        assert "naome-lab-research" in json.dumps(request["input"])
        assert "lookup_research" in group["description"] and "record_finding" in group["description"]
        assert "project_only" in group["description"] and "research_status" in group["description"]
        assert "view=study" in group["description"] and "category=study" in group["description"]
        # Codex must receive the short-reading path directly, even before a skill file opens.
        assert "one reading" in group["description"] and "without skill" in group["description"]
        for cue in ("quick", "low-risk", "authorized", "available data", "do it now", "Skip duplicates", "no-save",
                    "Check originals", "gaps and conflicts"):
            assert cue in group["description"], (cue, group["description"])
        return [tool_reply(body, i) for i, body in enumerate(server.requests[1:])]

    measurement = {"gauge": "constructor counter", "mode": "fixture", "event": 1,
                   "positions": [0, 2], "unit": "builds", "source": "counter trace"}
    (root / "engine" / "reading.json").write_text(json.dumps(measurement))
    finding = {"detail": "full", "title": "Index rebuilds", "question": "Why were repeated lookups slow?",
               "method": "Run a cold and warm lookup.", "observation": "The trace showed two builds.",
               "summary": "The index was rebuilt on repeated lookups.", "limits": "One fixture on one host.",
               "sources": ["tests/search.py::test_two_queries at fixture revision 1"], "measurement_file": "reading.json"}
    search = ("lookup_research", {"topic": "index rebuilds"})
    if package:
        fresh, empty, rejected = task("engine", [
            ("research_status", {"view": "recording"}), search, ("record_finding", finding),
        ])
        assert fresh["recording"] == empty["reason"] == "workspace_unenrolled"
        assert "approval" in rejected["error"] and not config.exists() and not journal.exists()
        assert not list(home.rglob("evidence.nao"))
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(json.dumps({"approved_workspaces": [str(root / "engine")]}))
        read_only, rejected = task("engine", [
            ("research_status", {"view": "recording"}), ("record_finding", finding),
        ], sandbox="read-only")
        assert read_only["recording"] == "read_only" and "read-only" in rejected["error"]
        assert not journal.exists() and not list(home.rglob("evidence.nao"))

    def check_reading(saved):
        assert saved.get("local_record") and saved.get("pending_local") == 0 and "records" in saved, (
            "Expected a confirmed finding before using its reading", sorted(saved))
        references = saved["records"]
        return {"category": "claim", "assertion": {"difference_above": 1, "unit": "builds"},
                "inputs": [{"role": "reading", "target": references["evidence"]},
                           {"role": "question", "target": references["question"]},
                           {"role": "plan", "target": references["plan"]}]}

    before, saved, claim, checked = task("engine", [
        search, ("record_finding", finding), ("capture_research", check_reading),
        ("assess_research", lambda reply: {"record_id": reply["local_record"]}),
    ])
    assert not before["hits"] and saved["local_record"]
    if package:
        assert before["reason"] == "setup_approved"
        setup = json.loads(config.read_bytes())
        settings = setup["projects"]["engine"]
        lab = Path(settings["lab"])
        assert settings["managed_archive"]["private_runtime"] and home in lab.parents
        assert set(setup["projects"]) == {"engine"} and journal.is_file() and setup["approved_workspaces"] == []
    else:
        assert before["project"] == "engine"
    assert checked["assessment"] == claim["review"]["assessment"] and checked["assessment"]["standing"] == "supported"
    assert cli(lab, "replay", checked["assessment"]["receipt"], "--require-match")["matches"]
    head = cli(lab, "snapshot", "Host workflow")
    records = inventory(lab, head, scope="engine", kind="derivation")
    rid, = records["ids"]
    assert cli(lab, "show", head, rid)["fields"]["summary"] == finding["summary"]

    def inspect_source(recalled):
        hit, = (item for item in recalled["hits"] if item["record_id"] == rid)
        return {"project": hit["project"], "lab": hit["lab"], "record_id": hit["evidence"], "view": "record"}

    followup = {"title": "Viewer startup", "question": "Did the viewer rebuild twice?",
                "method": "Count calls on two successive fixture queries.", "observation": "One build across both queries.",
                "outcome": "refuted", "summary": "The two-build behavior did not reproduce in the viewer.",
                "limits": "One trace for this fixture.", "sources": ["viewer trace at fixture revision 3"],
                "references": [rid], "next_check": "Check a larger fixture."}
    destination = "engine" if package else "viewer"
    if package:
        outside, = task("viewer", [search])
        assert outside["reason"] == "workspace_unenrolled" and not outside["hits"]
        assert json.loads(config.read_bytes()) == setup
    silent, narrow, recalled, repeated, restored, source, transferred = task(destination, [
        ("research_status", {"view": "recording"}), ("lookup_research", {**search[1], "project_only": True}),
        search, search, ("lookup_research", {**search[1], "expand": True}),
        ("inspect_research", inspect_source), ("record_finding", followup),
    ])
    assert silent["recording"] == "ready" and narrow["project_only"]
    assert bool(narrow["hits"]) is bool(package)
    assert repeated["repeated"] and restored == recalled
    assert recalled["project"] == destination and source["measurement"] == measurement
    updated = cli(lab, "snapshot", "Read back transfer", "--root", transferred["local_record"])
    result = cli(lab, "show", updated, transferred["local_record"])
    assert result["scope"] == destination and result["fields"]["evaluation"]["outcome"] == "refuted"
    assert [edge["target"] for edge in result["inputs"] if edge["role"] == "references"] == [rid]
    later, = task(destination if package else "notes", [("lookup_research", {"topic": "Viewer startup"})])
    assert isinstance(later.get("hits"), list), ("Expected a lookup result after transfer",
                                                 lookup_diagnostic(later, server.requests[0]))
    hit, = (item for item in later["hits"] if item["record_id"] == transferred["local_record"])
    assert later["project"] == (destination if package else "notes")
    assert hit["summary"] == followup["summary"] and hit["next_check"]
    if package:
        assert json.loads(config.read_bytes()) == setup
        config.write_text(json.dumps({**setup, "recording_paused": True}))
        before_pause = journal.read_bytes()
        paused, denied = task("engine", [
            ("research_status", {"view": "recording"}), ("retry_research_delivery", {"project_pending": True}),
        ])
        assert paused["recording"] == "paused" and "paused" in denied["error"]
        assert journal.read_bytes() == before_pause
        config.write_text(json.dumps(setup))
    else:
        projects["engine"]["protocol"] = {"archive_access": True}
        config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))
    (root / "engine" / "run.csv").write_bytes(b"pulse,start_ms,end_ms\nA,10,14\nB,10,13\n")
    guide, study = task("engine", [
        ("inspect_research", {"view": "study"}),
        ("capture_research", lambda reply: reply["example"]),
    ])
    assert guide["archive_access"] and study["complete"]
    expected = {"A": "supported", "B": "refuted", "C": "unresolved"}
    assert {row["case"]: row["result"] for row in study["assessments"]} == expected
    assert study["ids"]["raw"] != study["ids"]["control_source"]
    assert [row["case"] for row in study["assessments"] if row.get("synthetic_control")] == ["C"]
    for row in study["assessments"]:
        assert row["matches"] and cli(lab, "replay", row["receipt"], "--head", study["head"], "--require-match")["matches"]
    method = study["ids"]["rule"]
    raw = (root / "engine" / "run.csv").read_bytes()
    delivery = ("capture_research", {"category": "custody", "linear": True, "source": "Input sheets",
                "artifact_file": {"file": "run.csv", "media_type": "text/csv",
                                  "expected_sha256": hashlib.sha256(raw).hexdigest()}})
    page, built, search_result, proof, delivery1, retry = task("engine", [
        ("lookup_research", {"topic": method}),
        ("capture_research", {"category": "index", "head": head, "blocks": 4}),
        ("lookup_research", {"head": head, "search": {"filter": {"id": rid}}, "require_index": True}),
        ("inspect_research", {"view": "custody_verify", "head": head, "request": {"members": [rid]},
                              "limit": 1, "max_steps": 256, "max_bytes": 1048576}),
        delivery, delivery,
    ])
    assert page["hits"][0]["record_id"] == method and page["hits"][0]["head"] == study["head"]
    assert built["complete"] and search_result["index"] == "ready" and search_result["hits"][0]["id"] == rid
    assert proof["verified"][0]["id"] == rid and proof["limited_coverage"]  # Its inputs were not selected.
    assert not delivery1["replayed"] and retry["replayed"] and delivery1["head"] == retry["head"]
    assert delivery1["batch"] == retry["batch"] and retry["cli"][-1]["effect"] == "none"
    assert b"Investigate slow search" not in journal.read_bytes()
    mode = "offline first use" if package else "portable" if portable else "checkout"
    print(f"PASS: {mode} scripted Codex workflow, arithmetic, transfer, study replay and method discovery.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Responses) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            codex = sys.argv[1] if len(sys.argv) > 1 else "codex"
            for mode in ("checkout", "portable"):
                exercise(Path(tmp).resolve() / mode, codex, server, portable=mode == "portable")
            if len(sys.argv) > 2:
                exercise(Path(tmp).resolve() / "offline", codex, server, package=Path(sys.argv[2]).resolve())
        finally:
            server.shutdown()
            thread.join()
