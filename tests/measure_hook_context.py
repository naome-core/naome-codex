"""Compare routine hook context and verify the native records produced by both builds."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
from contextlib import closing
import subprocess
import sys
import tempfile
from pathlib import Path

from integration import NAO, cli, initialize

CASES = (
    ("explicit_success", {"exit_code": 0}),
    ("unknown_status", {"output": "/example/work"}),
    ("reported_failure", {"exit_code": 7}),
)


def sample(entry, count, codec):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        work, lab, config, journal = (root / name for name in ("work", "lab", "config.json", "journal.sqlite"))
        work.mkdir()
        initialize(lab)
        config.write_text(json.dumps({"nao": str(NAO), "projects": {"study": {"workspace": str(work), "lab": str(lab)}}}))
        env = {**os.environ, "NAOME_CODEX_CONFIG": str(config), "NAOME_CODEX_STATE": str(journal)}

        def hook(event, **kwargs):
            payload = {"hook_event_name": event, "cwd": str(work), "session_id": "routine", "turn_id": "sample", **kwargs}
            return json.loads(subprocess.check_output([sys.executable, entry, "hook"], env=env,
                                                       input=json.dumps(payload), encoding="utf-8", timeout=15))

        prompt = hook("UserPromptSubmit")["hookSpecificOutput"]["additionalContext"]
        prompt = re.sub(r"binding_token [A-Za-z0-9_-]+", "binding_token MoPA9jvwe2bwkz4Gz0Z4MJufX7Qc3Ps_", prompt)
        tokens = {"prompt": len(codec.encode_ordinary(prompt))}
        for label, response in CASES:
            tokens[label] = 0
            for i in range(count):
                call_id = f"{label}-{i}"
                reply = hook("PostToolUse", tool_name="Bash", tool_use_id=call_id,
                             tool_input={"cmd": "pwd"}, tool_response=response)
                context = reply.get("hookSpecificOutput", {}).get("additionalContext", "")
                # Normalize IDs so capture timestamps cannot change the measured token budget.
                fixture_id = "1:0:" + hashlib.sha256(call_id.encode()).hexdigest()
                context = re.sub(r"1:[012]:[0-9a-f]{64}", fixture_id, context)
                tokens[label] += len(codec.encode_ordinary(context))
        with closing(sqlite3.connect(journal)) as db, db:
            events = db.execute("SELECT record FROM entry WHERE event GLOB 'tool:*' ORDER BY offset").fetchall()
        assert len(events) == len(set(events)) == count * len(CASES) and all(row[0] for row in events)
        head = cli(lab, "snapshot", "Verify archived hook events")
        records = []
        for (identifier,) in events:
            document = cli(lab, "show", head, identifier)
            # Separate executions have different wall-clock capture times and therefore different content IDs.
            assert document["fields"].pop("captured_at")
            records.append(document)
        return tokens, records


if __name__ == "__main__":
    import tiktoken

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("candidate", type=Path)
    parser.add_argument("--calls", default=50, type=int, help="Completions per status and build.")
    args = parser.parse_args()
    if args.calls < 1:
        parser.error("The number of calls must be positive.")
    codec = tiktoken.get_encoding("o200k_base")
    before, old = sample(args.baseline, args.calls, codec)
    after, new = sample(args.candidate, args.calls, codec)
    assert old == new, "The two builds archived different observations."
    print(json.dumps({"verified_events_per_build": len(new), "encoding": codec.name,
                      "baseline_context_tokens": before, "candidate_context_tokens": after}, indent=2))
