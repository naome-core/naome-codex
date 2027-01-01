"""Validate a generated desktop submission ZIP and launch the bundled MCP on its target."""

import argparse
import hashlib
import io
import json
import os
import re
import stat
import struct
import subprocess
import tarfile
import tempfile
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from integration import RELEASE, ROOT

EXECUTABLES = {
    "aarch64-apple-darwin": "runtime/python/bin/python3.13",
    "x86_64-unknown-linux-gnu": "runtime/python/bin/python3.13",
    "x86_64-pc-windows-msvc": "runtime/python/python.exe",
}
MIB = 1024**2
ANNOTATIONS = {"readOnlyHint", "openWorldHint", "destructiveHint"}
RELEASE_URL_FIELDS = {"websiteURL", "supportURL", "privacyPolicyURL", "termsOfServiceURL"}


def validate(archive_path, target):
    assert archive_path.stat().st_size <= 100_000_000
    with zipfile.ZipFile(archive_path) as bundle:
        members = bundle.infolist()
        assert 0 < len(members) <= 5000 and sum(m.file_size for m in members) <= 512 * MIB
        folded = set()
        for member in members:
            name = member.filename
            assert name == name.strip() and "\\" not in name
            assert not name.startswith("/") and not re.match(r"[A-Za-z]:", name)
            assert all(part and part not in {".", ".."} for part in name.split("/")), name
            assert len(name.split("/")) <= 20 and member.file_size <= 100 * MIB, name
            key = unicodedata.normalize("NFC", name).casefold()
            assert key not in folded and not member.flag_bits & 1, name
            assert stat.S_ISREG(member.external_attr >> 16), name
            folded.add(key)
        names = {m.filename for m in members}
        assert all(not names.intersection(parent.as_posix() for parent in PurePosixPath(name).parents)
                   for name in names)
        assert not {".app.json", ".mcp.json", ".codex-plugin/plugin.json", ".agents/plugins/marketplace.json"} & names
        assert not any(name.startswith(("plugin/", "tests/", "hooks/")) for name in names)
        assert not any(Path(name).suffix in {".nao", ".pyc", ".sqlite", ".key"} for name in names)
        assert bundle.testzip() is None

        def read(name):
            return json.loads(bundle.read(name))

        manifest = read("plugin.json")
        assert manifest == json.loads((ROOT / "plugin/plugin.json").read_bytes())
        assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", manifest["version"])
        assert "apps" not in manifest
        extension = manifest["extensions"]["com.openai"]
        assert extension["requires_local_executor"] is True and "apps" not in extension
        interface = extension["interface"]
        for field, limit in (("displayName", 30), ("shortDescription", 30), ("longDescription", 4000), ("developerName", 80)):
            assert 0 < len(interface[field].strip()) <= limit, field
        for field in RELEASE_URL_FIELDS.intersection(interface):
            url = urlsplit(interface[field])
            assert url.scheme == "https" and url.netloc and not url.username and not url.password, field
        assert {"websiteURL", "supportURL"} <= interface.keys()
        for field in ("logo", "composerIcon"):
            logo = bundle.read(interface[field].removeprefix("./"))
            width, height = struct.unpack(">II", logo[16:24])
            assert logo[:8] == b"\x89PNG\r\n\x1a\n" and width == height >= 256 and len(logo) <= 5 * MIB
        cases = extension["review"]["test_cases"]
        assert {k: len(v) for k, v in cases.items()} == {"positive": 5, "negative": 3}
        for kind, entries in cases.items():
            required = {"description", "prompt"} | ({"tools_triggered", "expected_behavior"} if kind == "positive" else set())
            assert all(row.keys() == required and all(isinstance(s, str) and s.strip() for s in row.values())
                       for row in entries)
        assert extension["publication"]["release_notes"]

        mcp = read("mcp.json")
        transport = mcp["mcpServers"]["naome"]
        interpreter = EXECUTABLES[target]
        assert set(mcp["mcpServers"]) == {"naome"} and transport["type"] == "stdio"
        assert transport["cwd"] == "${PLUGIN_ROOT}" and transport["command"] == f"./{interpreter}"
        assert transport["args"] == ["-E", "-s", "-S", "-B", "-X", "utf8", "entry.py", "mcp"]
        assert bundle.getinfo(interpreter).external_attr >> 16 & 0o111
        assert "skills/naome-lab-research/SKILL.md" in names
        assert bundle.read("LICENSE").startswith(b"MIT License")
        assert "runtime/python-build-licenses/LICENSE" in names and "runtime/python-build-licenses/LICENSE.cpython.txt" in names
        assert "runtime/python-build-licenses/LICENSE.openssl-3.txt" in names
        assert not any(re.match(r"^_dbm(?:\.|$)|^_tkinter(?:\.|$)", Path(name).name) for name in names)
        windows = target.endswith("-msvc")
        python_license = "python/LICENSE.txt" if windows else "python/lib/python3.13/LICENSE.txt"
        assert b"PYTHON SOFTWARE FOUNDATION" in bundle.read(f"runtime/{python_license}")
        protocol_asset = bundle.read(f"runtime/nao-v{RELEASE['protocol_version']}-{target}." + ("zip" if windows else "tar.gz"))
        checksum = {"aarch64-apple-darwin": "macos_arm64_sha256", "x86_64-unknown-linux-gnu": "linux_x64_sha256",
                    "x86_64-pc-windows-msvc": "windows_x64_sha256"}
        assert hashlib.sha256(protocol_asset).hexdigest() == RELEASE[checksum[target]]
        if windows:
            with zipfile.ZipFile(io.BytesIO(protocol_asset)) as protocol:
                binary, license_text = protocol.read("nao.exe"), protocol.read("LICENSE")
        else:
            with tarfile.open(fileobj=io.BytesIO(protocol_asset), mode="r:gz") as protocol:
                binary, license_text = protocol.extractfile("./nao").read(), protocol.extractfile("./LICENSE").read()
        assert hashlib.sha256(binary).hexdigest() == RELEASE["executables"][target]
        assert license_text == bundle.read("runtime/protocol-LICENSE.txt")
        tools = read("runtime/tools.json")
        assert len(tools) == len({tool["name"] for tool in tools})
        for tool in tools:
            hints = tool.get("annotations", {})
            assert all(type(hints.get(key)) is bool for key in ANNOTATIONS), tool["name"]
        return manifest, transport, tools, len(members)


def launch(archive, transport, expected):
    with tempfile.TemporaryDirectory(prefix="naome-zip-") as directory:
        root = Path(directory).resolve()
        plugin, home, empty = (root / part for part in ("Plugin ü", "home", "empty-path"))
        for path in (plugin, home, empty):
            path.mkdir()
        with zipfile.ZipFile(archive) as bundle:
            bundle.extractall(plugin)  # validate() checks every member before extraction.
            for member in bundle.infolist():
                (plugin / member.filename).chmod(member.external_attr >> 16 & 0o777)
        command = str(plugin / transport["command"])
        cwd = transport["cwd"].replace("${PLUGIN_ROOT}", str(plugin))
        env = {key: os.environ[key] for key in ("SystemRoot", "COMSPEC", "PATHEXT", "TMP", "TEMP", "TMPDIR")
               if key in os.environ}
        env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / "AppData" / "Local"),
                   PATH=str(empty), LANG="en_US.UTF-8")
        requests = [
            {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
            {"id": 2, "method": "tools/list"},
            {"id": 3, "method": "tools/call", "params": {"name": "research_status", "arguments": {"view": "recording"}}},
        ]
        wire = "".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in requests)
        output = subprocess.check_output([command, *transport["args"]], cwd=cwd, env=env, input=wire,
                                         encoding="utf-8", timeout=40)
        init, catalog, status = (json.loads(line)["result"] for line in output.splitlines())
        assert init["serverInfo"]["version"] == expected[0]["version"]
        assert catalog["tools"] == expected[2] and not status["isError"]
        assert json.loads(status["content"][0]["text"])["recording"] == "turn_unbound"
        assert not list(home.iterdir())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--target", choices=EXECUTABLES, required=True)
    parser.add_argument("--launch", action="store_true", help="Launch with the portable MCP manifest on the target OS.")
    options = parser.parse_args()
    facts = validate(options.archive, options.target)
    if options.launch:
        launch(options.archive, facts[1], facts)
    print(json.dumps({"target": options.target, "members": facts[-1], "bytes": options.archive.stat().st_size,
                      "sha256": hashlib.sha256(options.archive.read_bytes()).hexdigest(),
                      "version": facts[0]["version"], "mcp_stdio_launch": options.launch}, sort_keys=True))
