"""Measure compact MCP catalogs with the optional tiktoken package, independent of host billing."""

import argparse
import copy
import hashlib
import json
import subprocess
import sys
from pathlib import Path


def compact(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def catalog(path):
    if path.suffix == ".json":
        return json.loads(path.read_bytes())
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
    return json.loads(subprocess.check_output([sys.executable, path, "mcp"], encoding="utf-8", input=compact(request) + "\n"))["result"]


def measure(baseline, candidate):
    import tiktoken
    codec = tiktoken.get_encoding("o200k_base")
    def count(obj):
        text = compact(obj)
        tokens = codec.encode_ordinary(text)
        assert codec.decode(tokens) == text
        return len(tokens)

    old = {tool["name"]: tool for tool in baseline["tools"]}
    shared = next(t for t in candidate["tools"] if t["name"] == "capture_research")
    index = candidate["tools"].index(shared)
    extra = {**old["record_research"], "inputSchema": shared["inputSchema"]}
    duplicate = {"tools": [*candidate["tools"][:index], extra, *candidate["tools"][index:]]}
    # Same features with the old quiet/card descriptions and metadata, without a display switch.
    split = copy.deepcopy(shared["inputSchema"])
    del split["properties"]["display"]
    alternatives = [{**old[name], "inputSchema": split} for name in ("record_research", "capture_research")]
    separate = {"tools": [*candidate["tools"][:index], *alternatives, *candidate["tools"][index + 1:]]}
    result = {name: count(obj) for name, obj in (("baseline", baseline), ("shared", candidate),
              ("same_features_separate", separate), ("duplicated", duplicate), ("extra_descriptor", extra),
              ("shared_input_schema", shared["inputSchema"]))}
    result["sha256"] = {name: hashlib.sha256(compact(obj).encode()).hexdigest() for name, obj in
                        (("baseline", baseline), ("shared", candidate), ("same_features_separate", separate), ("duplicated", duplicate))}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path, help="Previous entry.py or saved tools/list result JSON")
    parser.add_argument("candidate", type=Path, help="Current entry.py or saved tools/list result JSON")
    args = parser.parse_args()
    print(json.dumps(measure(catalog(args.baseline), catalog(args.candidate)), indent=2))
