"""Check configuration recovery, Linux default paths and Windows input lifetime."""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from integration import ENTRY, NAO, prompt, value


def configuration_recovery(root):
    config = root / "config.json"
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
    with subprocess.Popen([sys.executable, ENTRY, "mcp"], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          encoding="utf-8") as server:
        def request(i, method, params):
            server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n")
            server.stdin.flush()
            return json.loads(server.stdout.readline())["result"]

        try:
            for i, (settings, field) in enumerate((([], "config.json"), ({"projects": []}, "projects"),
                                                  ({"provisioning": None}, "provisioning"), ({"search": []}, "search"))):
                config.write_text(json.dumps(settings))
                reply = request(i, "tools/call", {"name": "research_status", "arguments": {}})
                assert reply["isError"] and field in reply["content"][0]["text"], reply
            assert request(4, "ping", {}) == {}
            config.write_text(json.dumps({"nao": str(NAO), "provisioning": {
                "workspace_root": str(root / "workspaces"), "archive_root": str(root / "archives")}}))
            result = request(5, "tools/call", {"name": "create_project", "arguments": {"project": "recovered"}})
            assert not result["isError"] and json.loads(result["content"][0]["text"])["created"]
        finally:
            server.stdin.close()
            server.wait(timeout=10)


def linux_paths(root):
    env = dict(os.environ, HOME=str(root), XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data"),
               XDG_STATE_HOME=str(root / "state"))
    for name in ("NAOME_CODEX_CONFIG", "NAOME_CODEX_STATE"):
        env.pop(name, None)
    config = root / "config/naome-codex/config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"nao": str(NAO)}))
    project = value(env, "create_project", project="linux")
    work = root / "Documents/NAOME Projects/linux"
    assert str(work) == project["workspace"]
    assert (root / "data/naome-codex/Archives/linux/archive.sqlite").is_file()
    prompt(env, work, "linux", "test")
    assert (root / "state/naome-codex/journal.sqlite").is_file()


def interrupted_input(root):
    # Interrupt the hook at the native handoff while its input file is still open.
    code = """
import os, sys
from pathlib import Path
from unittest.mock import patch
from bridge import Bridge
def interrupt(command, **kwargs):
    assert Path(command[-1]).parent == Path(os.environ["LOCALAPPDATA"]) / "NAOME Codex/Inputs"
    assert Path(command[-1]).is_file()
    os._exit(81)
with patch("subprocess.run", interrupt):
    Bridge().call(Path.cwd(), "put", input_text="{}")
"""
    env = dict(os.environ, LOCALAPPDATA=str(root), PYTHONPATH=str(ENTRY.parent), NAOME_CODEX_CONFIG=str(root / "unused.json"),
               NAOME_CODEX_STATE=str(root / "journal.sqlite"))
    inputs = root / "NAOME Codex/Inputs"
    inputs.mkdir(parents=True)
    with (inputs / "active").open("wb") as sibling:
        assert subprocess.run([sys.executable, "-c", code], cwd=root, env=env, timeout=10).returncode == 81
        assert list(inputs.iterdir()) == [Path(sibling.name)]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        configuration_recovery(root)
        if sys.platform.startswith("linux"):
            linux_paths(root)
        if os.name == "nt":
            interrupted_input(root)
    print("PASS: recoverable config errors and native platform storage checks.")
