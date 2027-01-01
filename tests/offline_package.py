"""Verify the bundled local marketplace with no Python, Git or Protocol on the child's PATH."""

import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from integration import ROOT, metadata


def verify(package, directory):
    plugin = package / "plugin"
    home, work, empty = (directory / name for name in ("home", "work", "empty-path"))
    for folder in (home, work, empty):
        folder.mkdir(parents=True)
    env = {k: os.environ[k] for k in ("SystemRoot", "COMSPEC", "PATHEXT", "TEMP", "TMP", "TMPDIR")
           if k in os.environ}
    env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / "AppData/Local"),
               APPDATA=str(home / "AppData/Roaming"), PATH=str(empty), LANG="en_US.UTF-8")
    spec = json.loads((plugin / ".mcp.json").read_bytes())["mcpServers"]["naome"]
    portable = json.loads((plugin / "mcp.json").read_bytes())["mcpServers"]["naome"]
    assert (spec["command"], spec["args"]) == (portable["command"], portable["args"])
    executable = (plugin / spec["command"]).resolve(strict=True)
    assert executable.is_relative_to(plugin / "runtime")
    turn = metadata(work, "fresh")

    def request(method, **params):
        wire = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        raw = subprocess.check_output([executable, *spec["args"]], cwd=plugin, env=env,
                                      input=json.dumps(wire) + "\n", encoding="utf-8", timeout=40)
        return json.loads(raw)["result"]

    def call(name, **args):
        result = request("tools/call", name=name, arguments=args, _meta=turn)
        assert not result["isError"], result
        return json.loads(result["content"][0]["text"])

    catalog = request("tools/list")["tools"]
    # Compare against live definitions, including the complete input schemas.
    sys.path.insert(0, str(ROOT / "plugin"))
    from mcp_server import tool_catalog
    assert catalog == json.loads(json.dumps(tool_catalog(network=False)))
    tools = {t["name"]: t for t in catalog}
    assert tools["lookup_research"]["annotations"]["readOnlyHint"] is True
    assert tools["lookup_research"]["annotations"]["openWorldHint"] is False
    assert not list(home.rglob("evidence.nao"))
    assert call("research_status", view="recording")["recording"] == "workspace_unenrolled"
    assert call("lookup_research", topic="Selector")["reason"] == "workspace_unenrolled"
    config = home / "config.json"
    assert not list(home.iterdir())
    env.update(NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(home / "journal.sqlite"))
    config.write_text(json.dumps({"approved_workspaces": [str(work)]}))
    assert call("research_status", view="recording")["recording"] == "setup_approved"
    assert not (home / "journal.sqlite").exists()
    call("retry_research_delivery")
    assert call("lookup_research", topic="Selector")["automatic_research"]
    lab = next(iter(json.loads(config.read_bytes())["projects"].values()))
    runtime = Path(lab["managed_archive"]["nao"])
    assert runtime.is_relative_to(home)
    archive = Path(lab["lab"]) / "evidence.nao"
    before = archive.stat()
    checksum = hashlib.sha256(runtime.read_bytes()).hexdigest()
    assert checksum in json.loads((plugin / "protocol-release.json").read_bytes())["executables"].values()
    saved = call("record_finding", title="Selector", question="Which position?", method="Read scale.",
                 observation="Position 2.", sources=["Fixture"], summary="Two.", limits="One fixture.")
    assert saved["local_record"] and not saved["pending_local"]
    runtime.write_bytes(b"damaged")
    assert call("research_status", view="recording")["recording"] == "archive_unavailable"
    assert runtime.read_bytes() == b"damaged"  # Pure diagnostic
    turn = metadata(work, "restart")
    waiting = call("lookup_research", topic="Selector")
    assert waiting["coverage"] == "unavailable" and runtime.read_bytes() == b"damaged"
    call("retry_research_delivery", project_pending=True)
    match, = call("lookup_research", topic="Selector")["hits"]
    assert match["record_id"] == saved["local_record"]
    assert hashlib.sha256(runtime.read_bytes()).hexdigest() == checksum
    assert os.path.samestat(before, archive.stat()) and not list(work.iterdir())
    settings = json.loads(config.read_bytes())
    settings["provisioning"] = {"allow_project_creation": True}
    config.write_text(json.dumps(settings))
    created = call("create_project", project="separate")
    assert Path(created["lab"]["archive"]).is_file() and Path(created["lab"]["archive"]) != archive
    print("PASS: offline first use, capture, damaged runtime recovery, readback and separate project.")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        verify(Path(sys.argv[1]).resolve(), Path(scratch).resolve())
