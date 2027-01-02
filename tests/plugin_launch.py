"""Exercise both shipped MCP manifests from a package path containing spaces."""

import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from integration import NAO, ROOT, cli, environment, initialize, metadata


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
        env = environment(config)
        assert not (package / "hooks").exists()
        for name in ("plugin", "mcp"):
            data = json.loads((package / f"{name}.json").read_bytes())
            assert data["$schema"] == f"https://agent-plugins.org/schemas/1.0.0/{name}.schema.json"
        turn = metadata(work, "launch")
        for name in ("mcp.json", ".mcp.json"):
            spec = json.loads((package / name).read_bytes())["mcpServers"]["naome"]
            cwd = package / spec["cwd"].replace("${PLUGIN_ROOT}", str(package))
            requests = [{"id": 1, "method": "initialize"},
                        {"id": 2, "method": "tools/call", "params": {"name": "research_status", "_meta": turn}},
                        {"id": 3, "method": "tools/call", "params": {"name": "capture_research", "_meta": turn,
                         "arguments": {"category": "observation", "title": "Sample test",
                                       "summary": "Trace completed.", "sources": ["sample.log"]}}}]
            wire = "".join(json.dumps({"jsonrpc": "2.0", **r}) + "\n" for r in requests)
            out = subprocess.check_output([spec["command"], *spec["args"]], input=wire, cwd=cwd, env=env,
                                          encoding="utf-8", timeout=20)
            init, read, archived = (json.loads(line)["result"] for line in out.splitlines())
            assert init["serverInfo"]["version"] == json.loads((package / "plugin.json").read_bytes())["version"]
            assert not read["isError"], read
            assert json.loads(read["content"][0]["text"])["project"] == "launch"
            assert not archived["isError"], archived
            receipt = json.loads(archived["content"][0]["text"])
            head = cli(lab, "snapshot", "Read observation", "--root", receipt["local_record"])
            assert cli(lab, "show", head, receipt["local_record"])["fields"]["summary"] == "Trace completed."
        print("PASS: package launch commands, both MCP manifests, journal lookup and on-demand archive readback.")


if __name__ == "__main__":
    main()
