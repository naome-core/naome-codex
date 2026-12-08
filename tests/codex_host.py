"""Verify marketplace installation, hook selection and MCP discovery with the real Codex host."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from threading import Timer

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = "naome-codex@naome-local"


def verify(codex, work):
    home = work / "Codex Home ü"
    home.mkdir()
    env = dict(os.environ, CODEX_HOME=str(home))
    subprocess.run([codex, "plugin", "marketplace", "add", ROOT], cwd=work, env=env, check=True, timeout=30)
    install = json.loads(subprocess.check_output([codex, "plugin", "add", "--json", PLUGIN],
                         cwd=work, env=env, timeout=30, encoding="utf-8"))
    package = Path(install["installedPath"])
    version = json.loads((ROOT / "plugin/plugin.json").read_bytes())["version"]
    assert install["version"] == version and home in package.parents, install
    with subprocess.Popen([codex, "app-server", "--stdio"], cwd=work, env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, encoding="utf-8") as host:
        def request(identifier, method, params):
            host.stdin.write(json.dumps({"id": identifier, "method": method, "params": params}) + "\n")
            host.stdin.flush()
            for line in host.stdout:
                message = json.loads(line)
                if message.get("id") == identifier:
                    assert "result" in message, message
                    return message["result"]
            raise RuntimeError(f"Codex exited before replying to {method}.")

        watchdog = Timer(45, host.kill)
        watchdog.start()
        try:
            request(1, "initialize", {"clientInfo": {"name": "naome_host_test", "version": "1"},
                                      "capabilities": {"experimentalApi": True}})
            host.stdin.write('{"method":"initialized"}\n')
            hooks = request(2, "hooks/list", {"cwds": [str(work)]})["data"][0]["hooks"]
            actual = {h["eventName"]: (h["command"], h["statusMessage"])
                      for h in hooks if h["pluginId"] == PLUGIN and h["enabled"]}
            declared = json.loads((package / "hooks/hooks.json").read_bytes())["hooks"]
            expected = {}
            for event, groups in declared.items():
                handler, = groups[0]["hooks"]
                expected[event[:1].lower() + event[1:]] = (handler["command"], handler["statusMessage"])
            assert actual == expected, actual
            titles = {title.strip() for _, title in actual.values() if title}
            assert "" not in titles and len(titles) == len(actual) == 5, actual
            server, = request(3, "mcpServerStatus/list", {"serverName": "naome"})["data"]
            assert server["pluginId"] == PLUGIN and server["serverInfo"]["version"] == version, server
            tools = server["tools"]
            assert {"create_project", "lookup_research", "capture_research", "show_research"} <= set(tools), server
            capture_tool = tools["capture_research"]
            assert "local NAOME Protocol archive" in capture_tool["description"]
            assert capture_tool["annotations"] == {
                "readOnlyHint": False, "openWorldHint": False, "title": "Capture Local Research", "destructiveHint": False,
            }
            capture = capture_tool["inputSchema"]["properties"]
            artifact = capture["artifact_file"]
            assert set(artifact["required"]) == {"file", "media_type"}
            assert set(capture["contrast"]["required"]) == {"outcomes", "predictions"}
            assert "observed_outcome" in capture["evaluation"]["properties"]
            inspection = tools["inspect_research"]["inputSchema"]["properties"]
            assert inspection["include_workflow"]["type"] == "boolean"
            assert {"focus_result", "focus_results"}.isdisjoint(inspection)
            assert (package / "skills/naome-lab-research/references/writing.md").is_file()
            assert "resourceUri" in tools["show_research"]["_meta"]["ui"], tools["show_research"]
            assert all("ui" not in tool.get("_meta", {}) for name, tool in tools.items() if name != "show_research"), tools
            print(f"PASS: Codex installed v{version}, selected {len(actual)} hooks and discovered "
                  f'{len(server["tools"])} MCP tools.')
        finally:
            host.stdin.close()
            try:
                host.wait(timeout=10)
            finally:
                watchdog.cancel()
                if host.poll() is None:
                    host.kill()


def main(codex):
    scratch = Path(tempfile.mkdtemp(prefix="naome-host-")).resolve()
    try:
        verify(codex, scratch)
    finally:
        # The native Windows host can exit before its helpers release their directory handles.
        deadline = time.monotonic() + 15
        while True:
            try:
                shutil.rmtree(scratch)
                break
            except PermissionError:
                if os.name != "nt" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.2)


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "codex")
