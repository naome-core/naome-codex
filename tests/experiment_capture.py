"""Verify selected evidence, provenance, retries and study resumption."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from native_lab import Lab, unadmitted_selector
from integration import ENTRY, NAO, call, cli, environment, initialize, start_turn, value


def check(root):
    fixture = Lab(root, "study", chat="fixture", turn="start", native=False)
    work, lab, env, tool = fixture.workspace, fixture.path, fixture.env, fixture.tool

    def capture(kind, title, **args):
        return tool("capture_research", category=kind, title=title, summary=title, sources=[], **args)

    qa = capture("question", "Question A")["local_record"]
    ma = capture("method", "Plan A")["local_record"]
    qb = capture("question", "Question B")["local_record"]
    mb = capture("method", "Plan B")["local_record"]
    scalar = {"quantity": "latency", "value": 42, "unit": "ms"}
    wrong = {**scalar, "value": 24}
    original = fixture.meta
    fixture.start("other-chat", "resume")
    meta = fixture.meta
    assert "different question" in tool("resume_research", question=qa, plan=mb, error=True)
    continued = tool("resume_research", question=qa, plan=ma, include_workflow=True)
    assert continued["plan"] == ma and continued["question"] == qa
    assert {qa, ma} <= {row["record_id"] for row in continued["workflow"]["records"]}

    def observe(label):
        receipt = tool("capture_research", category="measurement", title=label, summary="Probe reading.",
                       measurement=scalar, sources=["probe.log"])
        return tool("inspect_research", record_id=receipt["local_record"])

    first = observe("Readout")
    assert {e["target"] for e in first["inputs"]} == {qa, ma}
    assert tool("resume_research", question=qa) == {"question": qa}
    new_plan = capture("method", "Repeat the prior experiment")["local_record"]
    assert tool("inspect_research", record_id=new_plan)["inputs"] == [{"role": "question", "target": qa}]
    second = observe("Readout")
    assert first["record_id"] != second["record_id"]
    assert {e["target"] for e in second["inputs"]} == {qa, new_plan}
    tool("resume_research", question=qb, plan=mb)
    third = observe("Readout")
    assert {e["target"] for e in third["inputs"]} == {qb, mb}
    assert tool("inspect_research", record_id=first["record_id"]) == first
    head = cli(lab, "snapshot", "Resume across chats")
    inputs = cli(lab, "show", head, first["record_id"])["inputs"]
    assert {edge["role"]: edge["target"] for edge in inputs} == {"question": qa, "plan": ma}
    recent = tool("lookup_research", limit=10)
    assert {first["record_id"], second["record_id"], third["record_id"]} <= {
        row["record_id"] for row in recent["records"]}
    with closing(sqlite3.connect(env["NAOME_CODEX_STATE"])) as writer, closing(
        sqlite3.connect(env["NAOME_CODEX_STATE"])
    ) as reader:
        writer.execute("DROP INDEX entry_research_receipts")
        writer.execute("BEGIN IMMEDIATE")
        assert tool("lookup_research", limit=10) == recent
        assert reader.execute("SELECT 1 FROM sqlite_master WHERE name='entry_research_receipts'").fetchone() is None
        writer.rollback()
        assert tool("lookup_research", limit=10) == recent
        # A read does not modify the journal, even after the writer releases its lock.
        assert reader.execute("SELECT 1 FROM sqlite_master WHERE name='entry_research_receipts'").fetchone() is None
    query_card = call(env, "show_research", meta=meta, query=second["record_id"])
    assert query_card["_meta"]["naome/research-block"]["measurement_display"] == {
        "quantity": "latency", "value": "42", "unit": "ms",
    }
    fixture.meta = original
    assert tool("resume_research", question=qa, plan=ma) == {"question": qa, "plan": ma}

    # Pin the file bytes in the journal on capture. Delivery must not reopen the live workspace file.
    file = work / "probe.json"
    raw = b'{ "quantity": "latency", "value": 42, "unit": "ms" }\r\n'
    file.write_bytes(raw)
    lab.rename(root / "unavailable")
    def from_file(**kw):
        return tool("capture_research", category="measurement", measurement_file=file.name, sources=[], **kw)
    assert "differs" in from_file(measurement=wrong, error=True)
    queued = from_file()
    assert queued["local_record"] is None and queued["pending_local"] == 1
    assert from_file()["offset"] == queued["offset"]
    with closing(sqlite3.connect(env["NAOME_CODEX_STATE"])) as db:
        assert db.execute("SELECT bytes FROM queued_payload").fetchall() == [(raw,)]
    file.write_text(json.dumps(wrong))
    (root / "unavailable").rename(lab)
    assert tool("retry_research_delivery")["pending_local"] == 0
    rid = tool("lookup_research")["records"][0]["record_id"]
    measurement = tool("inspect_research", record_id=rid)
    assert measurement["measurement"] == scalar and measurement["artifact"]["sha256"] == hashlib.sha256(raw).hexdigest()
    head = cli(lab, "snapshot", "Restore the original file")
    stored = cli(lab, "show", head, rid)
    descriptor = measurement["artifact"]["descriptor"]
    assert [(e["target"], e["qualifier"]) for e in stored["inputs"] if e["role"] == "payload"] == [(descriptor, "")]
    assert {e["target"] for e in stored["inputs"]} == {qa, ma, descriptor}
    recovered = root / "restored.json"
    cli(lab, "recover", "file", head, descriptor, recovered, "--bytes", str(len(raw)))
    assert recovered.read_bytes() == raw
    file_claim = tool("capture_research", category="claim", sources=[], assertion=scalar,
                      inputs=[{"role": "reading", "target": rid}])
    assert file_claim["review"]["state"] == "supported_by_reading" and not file_claim["review"]["limited_coverage"]
    file.write_bytes(raw)
    assert from_file()["local_record"] == rid
    for invalid in (b'{"value":0,"quantity":"rate","value":1,"unit":"Hz"}', b'{"unexpected":"private"}',
                    b' ' * 16385):
        file.write_bytes(invalid)
        assert from_file(error=True)
    external = root / "external.json"
    external.write_bytes(raw)
    assert tool("capture_research", error=True, category="measurement", sources=[], measurement_file="../external.json")
    if os.name != "nt":
        file.unlink()
        file.symlink_to(external)
        assert from_file(error=True)


def research_files(root):
    lab, work, cfg = (root / name for name in ("lab", "work", "config.json"))
    initialize(lab)
    work.mkdir()
    (work / "evidence").mkdir()
    nested = work / "separate"
    nested.mkdir()
    cfg.write_text(json.dumps({"nao": str(NAO), "projects": {
        "study": {"workspace": str(work), "lab": str(lab), "protocol": {"archive_access": True},
                  "approved_opaque_sha256": [hashlib.sha256(b"\x00\xff\x01").hexdigest()]},
        "other": {"workspace": str(nested), "lab": str(lab)},
    }}))
    env = environment(cfg)
    meta, _ = start_turn(env, work, "research-files", "capture")

    def capture(category, title, *, artifact=None, sources=(), **kw):
        if artifact is not None:
            kw["artifact_file"] = artifact
        return value(env, "capture_research", meta=meta, category=category, title=title, summary=title,
                     sources=list(sources), **kw)

    def inspect(identifier, **kw):
        return value(env, "inspect_research", meta=meta, record_id=identifier, **kw)

    question = capture("question", "What did the river gauge station report in May?")["local_record"]
    question_input = {"role": "question", "target": question}
    formal_question = capture("question", "Does right addition by zero preserve every natural number?")["local_record"]
    cases = [
        ("observation", "Gauge readings", "gauge.csv", "text/csv", b"day,height_m\r\n1,0.42\r\n2,0.51\r\n", "Table 2"),
        ("observation", "Station move in a local register", "evidence/register.txt", "text/plain",
         "Gauge moved downstream on 30 April. – Register\n".encode(), "Page 7"),
        ("observation", "Gauge export run log", "evidence/gauge.log", "text/plain",
         b"export complete: 2 rows\n", None),
        ("method", "Proof script for the additive identity", "invariant.lean", "text/x-lean",
         b"example (n : Nat) : n + 0 = n := by simp\n", None),
        ("result", "Output of the sediment model", "model.bin", "application/octet-stream", b"\x00\xff\x01", None),
        ("result", "No records matched the exclusion audit", "excluded.jsonl", "application/x-ndjson", b"", None),
    ]
    samples = []
    for kind, title, file, media, raw, locator in cases:
        (work / file).write_bytes(raw)
        artifact = {"file": file, "media_type": media, **({"locator": locator} if locator else {})}
        context = [{"role": "question", "target": formal_question}] if file.endswith(".lean") else [question_input]
        receipt = capture(kind, title, artifact=artifact, inputs=context)
        identifier = receipt["local_record"]
        assert identifier and capture(kind, title, artifact=artifact, inputs=context) == receipt
        samples.append((identifier, artifact, raw))

    gauge, register = [sample[0] for sample in samples[:2]]
    plan = capture("method", "Compare two recorded positions and check station history", inputs=[question_input], design={
        "approach": "Subtract the first recorded height from the second. Read the register for changes in station context.",
        "scope": "The two available May readings and the station move recorded in the register.",
        "criterion": "Direction and size of the difference plus any source limitation that affects comparison.",
        "outcome_access": "seen",
    })["local_record"]
    profile, selector_head = unadmitted_selector(lab)
    inputs = [question_input, {"role": "plan", "target": plan},
              {"role": "source-input", "target": gauge,
               "coverage": {"profile": profile, "selector": {"ranges": [[0, 2]], "columns": ["height_m"]}}},
              {"role": "evidence", "target": register}]
    conclusion = capture("result", "The readings increased by 0.09 m across two days", inputs=inputs,
                         input_head=selector_head, evaluation={
        "outcome": "descriptive", "basis": "The gauge recorded 0.42 m and 0.51 m on the two available days.",
        "limits": "The register documents a station move. The two days do not establish a monthly trend.",
        "next_check": "Compare the relocated station against the contemporaneous reference gauge.",
    })["local_record"]
    assert inspect(conclusion)["evaluation"]["outcome"] == "descriptive"
    assert {edge["target"] for edge in inspect(conclusion)["inputs"]} == {question, plan, gauge, register, profile}
    claim = capture("claim", "The first two daily readings increased", inputs=[
        question_input, {"role": "evidence", "target": conclusion},
    ])["local_record"]
    assert inspect(claim)["statement"] == "The first two daily readings increased"
    card = call(env, "show_research", meta=meta, record_id=register)
    assert "artifact" in json.loads(card["content"][0]["text"])
    assert "register.txt" not in json.dumps(card["structuredContent"])

    artifact = {"file": "gauge.csv", "media_type": "text/csv"}
    path = work / artifact["file"]
    old_bytes = path.read_bytes()
    lab.rename(root / "unavailable")
    pending = capture("observation", "Compare same-named source revisions", artifact=artifact)
    assert pending["local_record"] is None and pending["pending_local"] == 1
    path.write_bytes(b"day,height_m\n1,0.49\n")
    (root / "unavailable").rename(lab)
    assert value(env, "retry_research_delivery", meta=meta)["pending_local"] == 0
    old = value(env, "lookup_research", meta=meta)["records"][0]["record_id"]
    new = capture("observation", "Compare same-named source revisions", artifact=artifact)["local_record"]
    assert new != old
    samples.extend(((old, artifact, old_bytes), (new, artifact, path.read_bytes())))

    snapshot = cli(lab, "snapshot", "Recover exact research evidence")
    for identifier, specification, raw in samples:
        provenance = inspect(identifier)["artifact"]
        descriptor = provenance["descriptor"]
        assert provenance == {**specification, "descriptor": descriptor, "sha256": hashlib.sha256(raw).hexdigest(),
                              "bytes": len(raw)}
        native = cli(lab, "show", snapshot, identifier)
        assert native["fields"]["artifact"] == provenance
        assert any(edge["role"] == "payload" and edge["target"] == descriptor for edge in native["inputs"])
        payload = cli(lab, "show", snapshot, descriptor)["fields"]
        assert payload["media"] == specification["media_type"] and payload["sha256"] == provenance["sha256"]
        restored = root / "recovered"
        cli(lab, "recover", "file", snapshot, descriptor, restored, "--bytes", str(max(1, len(raw))))
        assert restored.read_bytes() == raw
        restored.unlink()

    assert "measured occurrence" in capture("claim", "A table alone is not a checked reading",
                                            inputs=[{"role": "reading", "target": gauge}], error=True)
    assert capture("measurement", "Use the measurement profile", artifact=artifact, error=True)
    assert capture("observation", "Invalid media type", artifact={**artifact, "media_type": "../csv"}, error=True)
    assert capture("observation", "Invalid locator", artifact={**artifact, "locator": " "}, error=True)
    assert capture("observation", "Absolute path", artifact={**artifact, "file": str(path)}, error=True)
    assert capture("observation", "Traversal", artifact={**artifact, "file": "../config.json"}, error=True)
    (nested / "data.csv").write_bytes(old_bytes)
    assert capture("observation", "Different project", artifact={**artifact, "file": "separate/data.csv"}, error=True)
    path.write_bytes(b"x" * (256 * 1024 + 1))
    assert "exceeds 256 KiB" in capture("observation", "Over archive limit", artifact=artifact, error=True)
    if os.name != "nt":
        path.unlink()
        path.symlink_to(cfg)
        assert capture("observation", "Outside project", artifact=artifact, error=True)


def worktree_file(root):
    primary, linked, lab = root / "primary", root / "linked", root / "lab"
    initialize(lab)
    subprocess.run(["git", "init", "-q", str(primary)], check=True)
    tracked = primary / "probe.json"
    tracked.write_text('{"quantity":"latency","value":24,"unit":"ms"}')
    subprocess.run(["git", "-C", str(primary), "add", "probe.json"], check=True)
    subprocess.run(["git", "-C", str(primary), "-c", "user.name=Fixture", "-c", "user.email=test@example.invalid",
                    "-c", "commit.gpgsign=false", "commit", "-qm", "Fixture"], check=True)
    subprocess.run(["git", "-C", str(primary), "worktree", "add", "-q", "--detach", str(linked)], check=True)
    (linked / "probe.json").write_text('{"quantity":"latency","value":42,"unit":"ms"}')
    cfg = root / "config.json"
    cfg.write_text(json.dumps({"nao": str(NAO), "projects": {"timing": {"workspace": str(primary), "lab": str(lab)}}}))
    env = environment(cfg)
    meta, _ = start_turn(env, linked, "worktrees", "run")
    result = value(env, "capture_research", meta=meta, category="measurement", measurement_file="probe.json", sources=[])
    measured = value(env, "inspect_research", meta=meta, record_id=result["local_record"])
    assert measured["measurement"]["value"] == 42


def interleaved_delivery(root):
    with patch.object(sys, "path", [str(ENTRY.parent), *sys.path]):
        from bridge import Bridge
        from mcp_server import dispatch

    fixture = Lab(root, "study", chat="interleaved", turn="write", native=False)
    (fixture.workspace / "probe.json").write_text('{"quantity":"displacement","value":-42,"unit":"mm"}')
    meta, env = fixture.meta, fixture.env
    args = {"category": "measurement", "measurement_file": "probe.json",
            "sources": [], "display": True}
    request = {"method": "tools/call", "params": {"_meta": meta, "name": "capture_research", "arguments": args}}
    archive = Bridge.archive

    def confirm_after_read(bridge, db, binding, offset, **verification):
        queued = archive(bridge, db, binding, offset, budget=0, **verification)
        assert queued["local_record"] is None and not db.in_transaction
        other = Bridge()
        with other.open() as second:
            confirmed = archive(other, second, binding, offset)
        assert confirmed["local_record"]
        return queued

    with patch.dict(os.environ, env), patch.object(Bridge, "archive", confirm_after_read):
        reply = dispatch(request)
    assert not reply["isError"] and "structuredContent" not in reply, reply
    status = json.loads(reply["content"][0]["text"])
    assert status["local_record"] is None and status["pending_local"] == 1
    retried = call(env, "capture_research", meta=meta, **args)
    identifier = retried["structuredContent"]["record_id"]
    record = value(env, "inspect_research", meta=meta, record_id=identifier, view="record")
    payload = {"role": "payload", "target": record["fields"]["artifact"]["descriptor"]}
    assert payload in retried["_meta"]["naome/research-block"]["inputs"]
    progress = json.loads(retried["content"][0]["text"])
    assert progress == {"local_record": identifier, "pending_local": 0}
    assert [row["record_id"] for row in value(env, "lookup_research", meta=meta, limit=10)["records"]] == [
        identifier,
    ]


def benchmark_acquisition(root):
    work, lab, config, journal = (root / name for name in ("work", "lab", "config.json", "journal.sqlite"))
    work.mkdir(parents=True)
    initialize(lab)
    filename = work / "runs.json"
    raw = b'{"a":{"services":{"one":{"input":10},"two":{"input":20}}},"b":{"services":{"one":{"input":12}}}}'
    filename.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    project = {"workspace": str(work), "lab": str(lab), "benchmark_reports": {"fixture": {
        "file": filename.name, "title": "Fixture timing benchmark", "conditions": {"Control": ["a"], "Trial": ["b"]},
        "limits": "One comparison. This result measures input tokens only.",
        "metrics": {"model input": {"path": ["services", "*", "input"], "unit": "tokens"}},
    }}}
    settings = {"nao": str(NAO), "projects": {"study": project}}
    config.write_text(json.dumps(settings), encoding="utf-8")
    env = environment(config, journal)
    meta, _ = start_turn(env, work, "bench", "run")

    def tool(name, **args):
        return value(env, name, meta=meta, **args)

    def select_report(checksum, **options):
        return tool("capture_research", category="observation",
                    benchmark_report={"profile": "fixture", "sha256": checksum}, **options)

    question = tool("capture_research", category="question", title="Do we use fewer tokens?", summary="Compare runs.",
                    sources=[])["local_record"]
    method = tool("capture_research", category="method", title="Measure input tokens", summary="Compare one pair.",
                  sources=[])["local_record"]
    assert tool("lookup_research", query="Fixture timing benchmark")["hits"] == []
    assert "differs" in select_report("a" * 64, error=True)
    assert select_report(digest, title="Spoofed report", error=True)
    assert tool("capture_research", category="observation", error=True,
                benchmark_report={"profile": "unknown", "sha256": digest})
    bad = b'{"a":{"services":{"one":{"input":true}}},"b":{"services":{"one":{"input":12}}}}'
    filename.write_bytes(bad)
    assert "finite number" in select_report(hashlib.sha256(bad).hexdigest(), error=True)
    filename.write_bytes(raw)
    lab.rename(root / "temporarily-offline")
    assert select_report(digest)["local_record"] is None
    assert tool("research_status")["pending_local"] == 1
    filename.write_bytes(bad)
    (root / "temporarily-offline").rename(lab)
    assert tool("retry_research_delivery")["pending_local"] == 0
    identifier = tool("lookup_research")["records"][0]["record_id"]
    document = tool("inspect_research", record_id=identifier, view="record")
    assert document["fields"]["acquisition"] == "benchmark_report"
    artifact = document["fields"]["artifact"]
    expected = {"conditions": ["Control", "Trial"], "limits": project["benchmark_reports"]["fixture"]["limits"],
                "metrics": [{"quantity": "model input", "unit": "tokens", "values": [30, 12]}]}
    assert document["fields"]["benchmark"] == expected
    assert document["inputs"] == [{"role": "question", "target": question}, {"role": "plan", "target": method},
                                  {"role": "payload", "target": artifact["descriptor"]}]
    assert artifact["sha256"] == digest
    outcome = tool("lookup_research", query="Fixture timing benchmark", limit=1)["hits"][0]
    assert outcome["record_id"] == identifier and outcome["benchmark"] == expected
    assert outcome["source_record"] == artifact["descriptor"]
    assert "cite record_id and source_record" in outcome["read_hint"]
    assert tool("lookup_research")["records"][0]["benchmark"] == expected
    head = cli(lab, "snapshot", "First report")
    recovered = root / "recovered.json"
    cli(lab, "recover", "file", "--bytes", str(len(raw)), head, artifact["descriptor"], recovered)
    assert recovered.read_bytes() == raw
    project["search_head"] = head
    config.write_text(json.dumps(settings), encoding="utf-8")
    pinned = tool("lookup_research", query="Fixture timing benchmark", limit=1)["hits"][0]
    assert pinned["benchmark"] == expected and pinned["source_record"] == artifact["descriptor"]
    assert pinned["read_hint"] == outcome["read_hint"]
    detached = root / "detached.json"
    detached.write_text(json.dumps({"kind": "occurrence", "scope": "study", "subject": "Unlinked comparison",
                                    "fields": {"benchmark": expected, "artifact": artifact}, "inputs": []}))
    detached_id = cli(lab, "put", detached)
    project["search_head"] = cli(lab, "snapshot", "Comparison without a linked report")
    config.write_text(json.dumps(settings), encoding="utf-8")
    unlinked = tool("lookup_research", query=detached_id, limit=1)["hits"][0]
    assert unlinked["benchmark"] == expected and "source_record" not in unlinked and "read_hint" not in unlinked
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT COUNT(*) FROM entry WHERE record IS NOT NULL").fetchone()[0] == 3
        assert not db.execute("SELECT 1 FROM entry WHERE record IS NULL").fetchone()
    # Reuse of the first hit must not hide a correction behind a second lookup.
    correction = tool("capture_research", category="correction", title="Withdraw timing series",
                      summary="One run counted other work.", inputs=[{"role": "target", "target": identifier}])
    notice = correction["local_record"]
    corrected = tool("lookup_research", source="codex_archive_receipts", query=identifier)["hits"][0]
    recent = next(row for row in tool("lookup_research", limit=10)["records"] if row["record_id"] == identifier)
    for result in (recent, corrected, tool("inspect_research", record_id=identifier)):
        assert result["review"]["state"] == "needs_review" and notice in result["review"]["notices"]
        assert result["benchmark"] == expected and "read_hint" not in result
        assert result["inspect_before_reuse"] and result["source_record"] == artifact["descriptor"]
        assert not {"statement", "snippet", "summary", "evaluation"} & result.keys()
    project["search_head"] = cli(lab, "snapshot", "Corrected series")
    config.write_text(json.dumps(settings), encoding="utf-8")
    first = tool("lookup_research", query="Fixture timing benchmark", limit=1)["hits"][0]
    assert first["benchmark"] == expected and "read_hint" not in first and first["inspect_before_reuse"]
    assert notice in first["review"]["notices"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        check(root)
        research_files(root / "artifact-cases")
        worktree_file(root / "worktree-case")
        interleaved_delivery(root / "interleaved-case")
        benchmark_acquisition(root / "benchmark-case")
    print("PASS: research context, exact artifacts, benchmark comparisons, and durable queued receipts.")
