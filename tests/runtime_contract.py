"""Refuse mismatched runtimes, journals and archives without conversion or alternate command paths."""

import copy
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from integration import PROTOCOL_VERSION, RELEASE, ROOT, instrument_cli, metadata, value
from native_lab import Lab


def runtime(root):
    lab = Lab(root)
    report = lab.report("describe", "--capabilities")
    runtime = lab.cli("describe", "--capabilities")
    assert report["version"] == runtime["version"] == PROTOCOL_VERSION
    source = f"https://github.com/naome-core/naome-protocol/commit/{RELEASE['commit']}"
    assert f"[NAOME Protocol {PROTOCOL_VERSION}]({source})" in (ROOT / "README.md").read_text(encoding="utf-8")
    assert runtime["specification"]["id"] == RELEASE["specification_id"]
    assert runtime["profile"] == RELEASE["profile"]
    assert runtime["cli"]["runtime"] == ["describe", "--capabilities"]
    archive = lab.path / "evidence.nao"
    before = archive.read_bytes()
    marker = root / "operations"
    for index, (field, wrong) in enumerate((
        ("version", "0.0.0"), ("version", f"{PROTOCOL_VERSION}-rc.1"), ("version", "9.0.0"),
        ("profile", "1:1:" + "0"*64), ("specification", {"id": "different"}),
        ("archive", {"format": "other"}), ("cli", {}), ("search", {}), ("science", {}), ("assessment_limits", {}),
        (None, {}), (None, runtime),
    )):
        caps = copy.deepcopy(runtime)
        if field:
            caps[field] = wrong
        reply = ({"status": "complete", "next_action": "none", "effect": "none", "data": caps}
                 if field else wrong)
        mock = instrument_cli(root / f"report{index}.py",
            "from pathlib import Path\n"
            "if sys.argv[3:] == ['--full-ids','describe','--capabilities']:\n"
            f"    print({json.dumps(reply)!r})\n    sys.exit(0)\n"
            f"Path({str(marker)!r}).touch()\nsys.exit(1)\n")
        lab.save(executable=mock)
        config = lab.config.read_bytes()
        assert lab.tool("research_status", view="recording")["recording"] == "protocol_mismatch"
        if index == 0:
            saved = lab.capture("question", title="Retained question", summary="Can this result be reproduced?")
            assert not saved["local_record"] and PROTOCOL_VERSION in saved["local_retry"]
        failure = lab.tool("inspect_research", view="archive", error=True)
        assert PROTOCOL_VERSION in failure, failure
        assert lab.tool("retry_research_delivery")["pending_local"] == 1
        assert lab.config.read_bytes() == config and archive.read_bytes() == before and not marker.exists()
    lab.save()
    assert lab.tool("retry_research_delivery")["pending_local"] == 0
    hit, = lab.tool("lookup_research", query="reproduced")["hits"]
    assert hit["subject"] == "Retained question"


def mismatch(root):
    lab = Lab(root)
    record = lab.put("occurrence", {"value": "A local control"})
    pin = lab.snapshot()
    archive = lab.path / "evidence.nao"
    exchange = lab.path / "exchange"
    exchange.mkdir()
    other = exchange / "unknown.nao"
    with closing(sqlite3.connect(other)) as db, db:
        db.execute("CREATE TABLE unrelated (value TEXT)")
        db.execute("INSERT INTO unrelated VALUES('must survive')")
    wrong = other.read_bytes()
    lab.approve_opaque(wrong)
    lab.save()
    original = archive.read_bytes()
    source = dict(file=other.name, expected_head=pin)
    for operation in ("open", "merge"):
        failure = lab.exchange(operation, error=True, **(source if operation == "open" else {"sources": [source]}))
        assert "Unsupported source archive layout" in failure and PROTOCOL_VERSION in failure, failure
        assert archive.read_bytes() == original and other.read_bytes() == wrong
    trace = lab.exchange("trace", sources=[source], record_id=record)
    assert trace["standing"] == "open" and trace["source_errors"] == {pin: "unsupported_archive_schema"}
    assert trace["cli"][-1]["status"] == "partial" and trace["io"]["writes"] == 0
    assert archive.read_bytes() == original and other.read_bytes() == wrong
    archive.write_bytes(wrong)
    assert lab.tool("research_status", view="recording")["recording"] == "archive_unsupported"
    waiting = lab.capture("question", title="Retained", summary="Keep this submission.")
    assert not waiting["local_record"] and waiting["pending_local"] == 1
    assert "Unsupported archive layout" in waiting["local_retry"] and PROTOCOL_VERSION in waiting["local_retry"]
    assert archive.read_bytes() == wrong
    archive.write_bytes(original)
    assert lab.tool("retry_research_delivery")["pending_local"] == 0
    assert lab.tool("lookup_research", query="Retained")["hits"]
    config = lab.config.read_bytes()
    archive_bytes = archive.read_bytes()
    with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
        current = db.execute("PRAGMA user_version").fetchone()[0]
    for version in (0, current - 1, current, current + 1):
        state = root / f"other-{version}.sqlite"
        with closing(sqlite3.connect(state)) as db, db:
            db.execute("CREATE TABLE unrelated (content TEXT)")
            db.execute("INSERT INTO unrelated VALUES('retained')")
            db.execute(f"PRAGMA user_version={version}")
        before = state.read_bytes()
        error = value({**lab.env, "NAOME_CODEX_STATE": str(state)}, "lookup_research", error=True,
                      meta=metadata(lab.workspace, "unrelated"), topic="anything")
        assert "Unsupported Codex journal" in error and PROTOCOL_VERSION in error, error
        assert state.read_bytes() == before
        assert lab.config.read_bytes() == config and archive.read_bytes() == archive_bytes


def ambiguous_layout(root):
    lab = Lab(root)
    archive = lab.path / "evidence.nao"
    original = archive.read_bytes()
    for name in ("archive.sqlite", "evidence.sqlite"):
        old = lab.path / name
        old.write_bytes(b"Unrecognized data")
        assert lab.tool("research_status", view="recording")["recording"] == "archive_unsupported"
        waiting = lab.capture("question", title=name, summary="Keep this question in its original queue.")
        assert not waiting["local_record"] and waiting["pending_local"] == 1
        assert "Unsupported archive layout" in waiting["local_retry"] and PROTOCOL_VERSION in waiting["local_retry"]
        assert archive.read_bytes() == original and old.read_bytes() == b"Unrecognized data"
        old.rename(root / name)
        assert lab.tool("retry_research_delivery")["pending_local"] == 0
        original = archive.read_bytes()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        runtime(Path(folder) / "runtime")
        mismatch(Path(folder) / "formats")
        ambiguous_layout(Path(folder) / "ambiguous")
    print("PASS: fixed Protocol identity, single command syntax, non-mutating refusal and queue recovery.")
