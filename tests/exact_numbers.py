"""Send literal scientific numbers through stdio without pre-rounding the test input."""

import json
import subprocess
import sys
import tempfile
from decimal import Decimal
from pathlib import Path

from integration import ENTRY
from native_lab import Lab


def run(root):
    lab = Lab(root)

    def send(tool, args, literal, *, error=False):
        request = {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                   "params": {"name": tool, "_meta": lab.meta, "arguments": args}}
        line = json.dumps(request).replace('"$value"', literal)
        result = json.loads(subprocess.check_output([sys.executable, ENTRY, "mcp"], env=lab.env,
                                                    input=(line + "\n").encode(), timeout=20))["result"]
        assert result["isError"] == error, result
        data = result["content"][0]["text"]
        return data if error else json.loads(data, parse_float=Decimal)

    first, second = "0.123456789012345678901", "0.123456789012345678902"
    assert float(first) == float(second)
    records = []
    for value in (first, second, "1e0", "-0", "1", "18446744073709551617"):
        doc = {"kind": "occurrence", "scope": lab.scope, "subject": "Independent measurement",
               "fields": {"value": "$value", "quoted": value, "comment": "2.1e+17"}, "inputs": []}
        path = root / "sample.json"
        path.write_text(json.dumps(doc).replace('"$value"', value))
        expected = lab.cli("put", path)
        response = send("capture_research", {"category": "document", "document": doc}, value)
        assert response["local_record"] == expected
        records.append(expected)
    assert len(set(records)) == len(records)
    head = lab.snapshot()
    for i, literal in enumerate((first, second)):
        viewed = send("inspect_research", {"view": "record", "head": head, "record_id": records[i]}, literal)
        assert viewed["fields"]["value"] == Decimal(literal) and viewed["fields"]["quoted"] == literal
        request = {"filter": {"field": {"path": ["value"], "test": {"eq": "$value"}}}}
        matches = send("lookup_research", {"search": request, "head": head}, literal)
        assert [hit["id"] for hit in matches["hits"]] == [records[i]]
    path = lab.workspace / "precision.json"
    path.write_text('{"quantity":"reading","value":' + first + ',"unit":"m"}\n')
    reading = lab.capture("measurement", measurement_file=path.name, sources=["Independent fixture"])["local_record"]
    restored = send("inspect_research", {"record_id": reading}, first)
    assert restored["measurement"]["value"] == Decimal(first)
    proposal = {"category": "claim", "assertion": {"quantity": "reading", "value": "$value", "unit": "m"},
                "inputs": [{"role": "reading", "target": reading}]}
    assert "refutes" in send("capture_research", proposal, second, error=True)
    assert send("capture_research", proposal, first)["local_record"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        run(Path(scratch))
        print("PASS: direct CLI and MCP identities, exact decimal reads and distinct measurement claims.")
