"""Verify that receipt discovery recovers independently of the original deposit."""

import hashlib
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from random import Random

from first_use import Profile
from integration import cli, instrument_cli, metadata, value
from native_lab import Lab


def linked_sources(root):
    profile = Profile(root)
    project = profile.enroll("prepare")
    settings = profile.settings()
    approved = settings["projects"][project]["approved_opaque_sha256"] = []
    random = Random(270)
    records = []
    for i in range(6):
        # Each input fits the finding limit. The transitive inputs exceed 8 MiB.
        source = random.randbytes(2 * 1024 * 1024)
        (profile.work / "source.bin").write_bytes(source)
        approved.append(hashlib.sha256(source).hexdigest())
        profile.edit(settings)
        chat = f"author-{i}"
        fields = dict(references=records[-1:], artifacts=[{"file": "source.bin", "split": True}])
        saved = profile.save(chat, f"Position {i}.", **fields)
        if saved["pending_local"] or (saved["local_record"] and not saved.get("evidence_head")):
            # Delivery may outlast one call. Finish this chat's existing queue before reading its receipt.
            for _ in range(3):
                progress = profile.retry(chat)
                assert "local_rejection" not in progress, progress.keys()
                if not progress["pending_local"] and not progress.get("pending_snapshots"):
                    break
            assert progress["local_record"] and not progress["pending_local"] and not progress.get("pending_snapshots"), (
                progress["pending_local"], progress.get("pending_snapshots"), progress.keys()
            )
            assert saved["local_record"] in (None, progress["local_record"])
            saved = profile.save(chat, f"Position {i}.", **fields)
            assert saved["local_record"] == progress["local_record"]
        assert saved["local_record"] and not saved["pending_local"], (saved["pending_local"], saved.keys())
        assert saved.get("evidence_head") and "snapshot_error" not in saved, saved.keys()
        records.append(saved["local_record"])
    result = profile.lookup("reader", limit=10)
    assert {hit["record_id"] for hit in result["hits"]} == set(records)
    assert not result.get("pending_snapshots")
    meta = metadata(profile.work, "reader", "first")
    hit, = value(profile.env, "lookup_research", meta=meta, query=records[-1])["hits"]
    assert hit["record_id"] == records[-1]
    verified = value(profile.env, "inspect_research", meta=meta, view="artifact", encoding="digest",
                     head=saved["evidence_head"], record_id=saved["artifacts"][-1]["record_id"])
    assert verified["payload_sha256_verified"]
    assert not cli(profile.lab(result["project"]), "status")["archive"].get("full_snapshot")


def interrupt_snapshots(root):
    # Keep every deposit real and count commands, including across MCP restarts.
    hold, log = root / "hold", root / "calls"
    hold.touch()
    runtime = instrument_cli(root / "intercept.py",
        "from pathlib import Path\n"
        f"with Path({str(log)!r}).open('a') as log: print(sys.argv[4], file=log)\n"
        f"if sys.argv[4] == 'snapshot' and Path({str(hold)!r}).exists(): sys.exit(1)\n")
    return runtime, hold, log


def manual_repair(root):
    lab = Lab(root)
    runtime, hold, log = interrupt_snapshots(root)
    lab.save(executable=runtime)
    request = dict(title="Glass baseline", question="What was the amplitude?",
                   method="Read the scale.", observation="Six marks.", sources=["Fixture"],
                   summary="Six marks.", limits="One run.")
    saved = lab.tool("record_finding", **request)
    record = saved["local_record"]
    assert record and saved["snapshot_error"] and not saved["pending_local"]
    assert lab.tool("research_status")["pending_snapshots"] == 1
    assert lab.tool("inspect_research", view="record", record_id=record)["title"] == request["title"]
    repeated = lab.tool("record_finding", **request)
    assert repeated["local_record"] == record and repeated["snapshot_error"]
    retry = lab.tool("retry_research_delivery")
    assert retry["pending_snapshots"] == 1 and retry["snapshot_error"]
    hold.unlink()
    before = log.read_text().count("snapshot")
    missed = lab.tool("lookup_research", topic="Glass")
    assert not missed["hits"] and missed["pending_snapshots"] == 1
    assert lab.tool("lookup_research", query=record)["pending_snapshots"] == 1
    for bad in ({"max_steps": False}, {"max_bytes": -1}, {"max_bytes": 1.5}, {"other": 1}):
        assert lab.tool("retry_research_delivery", error=True, **bad)
    assert log.read_text().count("snapshot") == before
    retry = lab.tool("retry_research_delivery")
    assert not retry.get("pending_snapshots") and not retry["pending_local"]
    assert "snapshot_error" not in retry
    duplicate = lab.tool("record_finding", **request)
    assert duplicate["local_record"] == record and duplicate["evidence_head"]
    assert "snapshot_error" not in duplicate
    lab.start("later")
    hit, = lab.tool("lookup_research", topic="Glass")["hits"]
    assert hit["record_id"] == record and hit["evidence_head"] == duplicate["evidence_head"]
    assert log.read_text().splitlines().count("put") == 4
    assert log.read_text().count("snapshot") == before + 1


def automatic_repair(root):
    profile = Profile(root)
    runtime, hold, log = interrupt_snapshots(root)
    profile.edit({"nao": str(runtime)})
    profile.approve()
    saved = profile.save("first", "Position 1.")
    record = saved["local_record"]
    assert record and saved["snapshot_error"]
    hold.unlink()
    name = profile.status("diagnostic")["project"]
    lab = profile.lab(name)
    before = log.read_text().count("snapshot")
    peer = root / "peer"
    peer.mkdir()
    assert not profile.lookup("peer", peer)["hits"]
    readonly = metadata(profile.work, "readonly")
    readonly["x-codex-turn-metadata"]["sandbox_mode"] = "read-only"
    missing = value(profile.env, "lookup_research", topic="Aperture", meta=readonly)
    assert missing["pending_snapshots"] == 1 and not missing["hits"]
    assert not profile.lookup("narrow", project=name)["hits"]
    settings = profile.settings()
    project = settings["projects"][name]
    project["search_head"] = cli(lab, "snapshot", "Only the plan", "--root", saved["records"]["plan"])
    profile.edit(settings)
    pinned = profile.lookup("pinned")
    assert record not in str(pinned) and not pinned.get("pending_snapshots")
    del project["search_head"]
    project["automatic_research"] = False
    profile.edit(settings)
    assert not profile.lookup("disabled")["automatic_research"]
    assert log.read_text().count("snapshot") == before
    del project["automatic_research"]
    profile.edit(settings)
    result = profile.lookup("next")
    assert not result["hits"] and result["pending_snapshots"] == 1
    assert log.read_text().count("snapshot") == before
    profile.retry("next", project_pending=True)
    found = profile.lookup("next")
    assert [row["record_id"] for row in found["hits"]] == [record]
    assert not found.get("pending_snapshots")
    assert log.read_text().count("snapshot") == before + 1
    with closing(sqlite3.connect(profile.journal)) as db:
        assert db.execute("SELECT COUNT(record), COUNT(evidence_head) FROM entry").fetchone() == (4, 1)


def scoped_retry(root):
    lab = Lab(root, native=False)
    runtime, hold, log = interrupt_snapshots(root)
    lab.save(executable=runtime)
    method = lab.capture("method", title="Manual plan", summary="Compare both readings.", sources=[])
    lab.start("second")
    observation = lab.tool("record_finding", title="Known reading", stage="observation",
                           question="Which position?", method="Read the scale.",
                           observation="Seven marks.", sources=["Fixture"])
    assert method["snapshot_error"] and observation["snapshot_error"]
    assert lab.tool("research_status")["pending_snapshots"] == 2
    hold.unlink()
    lab.start("third")
    # Chat retry must leave other chats alone. Findings-only retry excludes manual method captures.
    assert lab.tool("retry_research_delivery")["pending_snapshots"] == 2
    for field, failure in (("max_bytes", "byte_limit"), ("max_steps", "step_limit")):
        retry = lab.tool("retry_research_delivery", findings_only=True, **{field: 1})
        assert retry["pending_snapshots"] == 1 and failure in retry["snapshot_error"]
    retry = lab.tool("retry_research_delivery", findings_only=True, max_bytes=128 * 1024 * 1024)
    assert not retry.get("pending_snapshots") and not retry["pending_findings"]
    found = lab.tool("lookup_research", topic="Known reading")
    assert found["pending_snapshots"] == 1
    assert [row["record_id"] for row in found["hits"]] == [observation["local_record"]]
    assert not lab.tool("lookup_research", query=method["local_record"])["hits"]
    lab.start("research", "again")
    assert not lab.tool("retry_research_delivery").get("pending_snapshots")
    hit, = lab.tool("lookup_research", query=method["local_record"])["hits"]
    assert hit["record_id"] == method["local_record"]
    assert log.read_text().splitlines().count("put") == 4


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        base = Path(folder).resolve()
        for case in (linked_sources, manual_repair, automatic_repair, scoped_retry):
            case(base / case.__name__)
            print("PASS:", case.__name__)
