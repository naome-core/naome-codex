"""Exercise the shipped hooks and both MCP manifests from a package path containing spaces."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from integration import NAO, ROOT, cli, initialize


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        package = root / "Installed Naome ü"
        shutil.copytree(ROOT / "plugin", package, ignore=shutil.ignore_patterns("__pycache__"))
        work = root / "Workspace ü"
        work.mkdir()
        lab = root / "Archive ü"
        initialize(lab)
        config = root / "config.json"
        config.write_text(json.dumps({"nao": str(NAO), "projects": {"launch": {"workspace": str(work), "lab": str(lab)}}}))
        env = dict(os.environ, PLUGIN_ROOT=str(package), NAOME_CODEX_CONFIG=str(config),
                   NAOME_CODEX_STATE=str(root / "journal.sqlite"))
        hooks = json.loads((package / "hooks/hooks.json").read_bytes())["hooks"]

        def hook(event, **extra):
            spec = hooks[event][0]["hooks"][0]
            command = spec["command"]
            payload = {"hook_event_name": event, "cwd": str(work), "session_id": "launch",
                       "turn_id": "one", **extra}
            return json.loads(subprocess.check_output(command, shell=True, cwd=work, env=env, timeout=15,
                              input=json.dumps(payload), encoding="utf-8"))

        reply = hook("UserPromptSubmit")
        token = re.search(r"binding_token ([A-Za-z0-9_-]+)", reply["hookSpecificOutput"]["additionalContext"])[1]
        assert hook("PostToolUse", tool_name="reader", tool_use_id="sample", tool_input={},
                    tool_response={"exit_code": 0}) == {}
        assert hook("Interrupt") == {} and hook("Stop") == {}
        for name in ("mcp.json", ".mcp.json"):
            spec = json.loads((package / name).read_bytes())["mcpServers"]["naome"]
            cwd = package / spec["cwd"].replace("${PLUGIN_ROOT}", str(package))
            requests = [{"id": 1, "method": "initialize"},
                        {"id": 2, "method": "tools/call", "params": {"name": "inspect_research",
                         "arguments": {"binding_token": token, "tool_call_id": "sample"}}},
                        {"id": 3, "method": "tools/call", "params": {"name": "archive_tool_event",
                         "arguments": {"binding_token": token, "tool_call_id": "sample"}}}]
            wire = "".join(json.dumps({"jsonrpc": "2.0", **r}) + "\n" for r in requests)
            out = subprocess.check_output([spec["command"], *spec["args"]], input=wire, cwd=cwd, env=env,
                                          encoding="utf-8", timeout=20)
            init, read, archived = (json.loads(line)["result"] for line in out.splitlines())
            assert init["serverInfo"]["version"] == json.loads((package / "plugin.json").read_bytes())["version"]
            assert not read["isError"], read
            document = json.loads(read["content"][0]["text"])
            assert document["tool_call_id"] == "sample" and document["execution_status"] == "succeeded"
            assert not archived["isError"], archived
            receipt = json.loads(archived["content"][0]["text"])
            head = cli(lab, "snapshot", "Read hook observation")
            assert cli(lab, "show", head, receipt["local_record"])["fields"]["tool_call_id"] == "sample"
        print("PASS: package launch commands, both MCP manifests, journal lookup and on-demand archive readback.")


if __name__ == "__main__":
    main()
