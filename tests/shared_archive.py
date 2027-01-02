"""Simultaneous MCP clients share an archive, a journal and an enrolled workspace."""

import hashlib
import json
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from integration import ENTRY, metadata, inventory
from native_lab import Lab


def scenario(root, count=12):
    lab = Lab(root, "survey")
    gate = Barrier(2, timeout=30)
    archive = lab.path / "evidence.nao"
    before = archive.stat().st_ino
    shared = lab.put("question", {"text": "Which measurements are reproducible?"})
    def contribute(name):
        context = metadata(lab.workspace, name, "measure")
        with subprocess.Popen([sys.executable, ENTRY, "mcp"], env=lab.env, text=True, encoding="utf-8",
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as mcp:
            def tool(name, **args):
                request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                           "params": {"name": name, "_meta": context, "arguments": args}}
                mcp.stdin.write(json.dumps(request) + "\n")
                mcp.stdin.flush()
                reply = json.loads(mcp.stdout.readline())["result"]
                assert not reply["isError"], reply
                return json.loads(reply["content"][0]["text"])
            try:
                assert tool("research_status")["project"] == "survey"
                data = []
                for i in range(count):
                    item = f"{name}-{i}"
                    content = (item + "\n").encode() * (45000 if i == 0 else 20)
                    file = lab.workspace / (item + ".txt")
                    file.write_bytes(content)
                    gate.wait()
                    saved = tool("capture_research", category="file", artifact_file={
                        "file": file.name, "media_type": "text/plain",
                        "expected_sha256": hashlib.sha256(content).hexdigest(),
                    })
                    assert saved["local_record"] and not saved["pending_local"], saved
                    doc = {"kind": "occurrence", "scope": "survey", "subject": item,
                           "fields": {"batch": i, "source": name, "sha256": saved["artifact"]["sha256"]},
                           "inputs": [{"role": "question", "target": shared},
                                      {"role": "source-input", "target": saved["local_record"]}]}
                    gate.wait()
                    result = tool("capture_research", category="document", document=doc)
                    assert result["local_record"] and not result["pending_local"], result
                    assert tool("capture_research", category="document", document=doc) == result
                    data.append((result["local_record"], item, saved["local_record"], content))
                assert not tool("research_status")["pending_local"]
                return data
            except BaseException:
                gate.abort()
                raise
            finally:
                mcp.stdin.close()
                mcp.wait(timeout=10)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(contribute, ["left", "right"]))
    assert archive.stat().st_ino == before
    assert list(lab.path.glob("*.nao")) == [archive]
    assert len({ref for ref, *_ in a + b}) == 2 * count
    with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("SELECT COUNT(*) FROM queued_payload").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM entry WHERE record IS NULL").fetchone()[0] == 0
    head = lab.snapshot()
    page = inventory(lab.path, head, kind="occurrence")
    assert set(page["ids"]) == {ref for ref, *_ in a + b} and not page["after"]
    for ref, subject, descriptor, raw in a + b:
        doc = lab.cli("show", head, ref)
        assert doc["subject"] == subject and doc["fields"]["sha256"] == hashlib.sha256(raw).hexdigest()
        assert {link["target"] for link in doc["inputs"]} == {shared, descriptor}
        recovered = root / subject
        lab.cli("recover", "file", head, descriptor, recovered, "--bytes", str(len(raw)))
        assert recovered.read_bytes() == raw


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        scenario(Path(tmp))
    print("PASS: concurrent MCP writers, one archive, distinct delivery queues, exact cross-session recovery.")
