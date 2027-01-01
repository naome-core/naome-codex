"""Check the restricted-data boundary through stdio in disposable local labs."""

import hashlib
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from integration import instrument_cli
from native_lab import Lab

FINDING = dict(title="Sediment samples", question="Did the reading change?",
               method="Compare the two fixture readings.", observation="Two readings differed.",
               sources=["Review fixture, rows one and two"], summary="The second reading was higher.",
               limits="Two synthetic points.")


def sha(payload):
    return hashlib.sha256(payload).hexdigest()


def journal_state(lab):
    state = Path(lab.env["NAOME_CODEX_STATE"])
    if not state.is_file():
        return [], []
    with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return (db.execute("SELECT event,document,record,local_rejection FROM entry ORDER BY rowid").fetchall(),
                db.execute("SELECT session,offset,bytes FROM queued_payload ORDER BY session,offset").fetchall())


def check_no_capture(root):
    lab = Lab(root)
    assert lab.tool("record_finding", **FINDING)["local_record"]
    archive = lab.path / "evidence.nao"
    before = (archive.read_bytes(), journal_state(lab))
    marker = "TEST-FIXTURE-ONLY"
    cases = (
        ("record_finding", {**FINDING, "observation": f"client_secret: {marker}"}),
        ("lookup_research", {"topic": f"password: {marker}"}),
        ("capture_research", {"category": "blob", "text": f"api_key={marker}"}),
        ("capture_research", {"category": "document", "document": {
            "kind": "occurrence", "scope": lab.scope, "subject": "Fixture record", "inputs": [],
            "fields": {"patient": {"medicalRecordNumber": marker}},
        }}),
        ("capture_research", {"category": "observation", "title": "Payment field",
                              "summary": f"CVV: {marker}"}),
        ("capture_research", {"category": "note", "title": "Identifier field",
                              "summary": f"national id: {marker}"}),
    )
    for tool, args in cases:
        error = lab.tool(tool, error=True, **args)
        assert "Restricted research data" in error and marker not in error
        assert (archive.read_bytes(), journal_state(lab)) == before

    (lab.workspace / "results.json").write_text('{"patient\\u005fname":"Fake Subject"}', encoding="utf-8")
    (lab.workspace / ".env").write_text("only-a-fixture\n", encoding="utf-8")
    (lab.workspace / "profile.dat").write_bytes(b"\x00" * 128 + b"DICM" + marker.encode())
    lab.project["approved_opaque_sha256"] = [sha((lab.workspace / "profile.dat").read_bytes())]
    lab.save()

    (lab.workspace / "readings.csv").write_text("patient_email,scale\nfixture.invalid,7\n", encoding="utf-8")
    for name in ("results.json", "readings.csv", ".env", "profile.dat"):
        error = lab.tool("record_finding", **FINDING, artifacts=[name], error=True)
        assert "Restricted research data" in error and name not in error
        assert (archive.read_bytes(), journal_state(lab)) == before
    measurement_error = lab.capture("measurement", measurement_file="results.json", error=True)
    assert "Restricted research data" in measurement_error and "Fake Subject" not in measurement_error

    metrics = b'{"comparison":[7,8],"credentials":{"api_key":"TEST-FIXTURE-ONLY"}}'
    (lab.workspace / "metrics.json").write_bytes(metrics)
    lab.project["benchmark_reports"] = {"fixture": {"file": "metrics.json"}}
    lab.save()
    error = lab.capture("observation", benchmark_report={"profile": "fixture", "sha256": sha(metrics)}, error=True)
    assert "Restricted research data" in error and marker not in error
    assert (archive.read_bytes(), journal_state(lab)) == before

    # Crossing a read buffer boundary must not make a recognizable field disappear.
    prefix = b"x" * ((1024 * 1024) - 6) + b"\napi_"
    contents = prefix + b"key=" + marker.encode() + b"\n"
    path = lab.workspace / "long.txt"
    path.write_bytes(contents)
    error = lab.capture("file", direct=True,
                        artifact_file={"file": path.name, "media_type": "text/plain", "expected_sha256": sha(contents)},
                        error=True)
    assert "Restricted research data" in error and marker not in error
    assert (archive.read_bytes(), journal_state(lab)) == before

    # A legitimate de-identified study, regular numeric values and ordinary privacy terminology stay available.
    permitted = b"study_id,peak_hz\nsample-A,4111.2\n"
    path = lab.workspace / "clean.csv"
    path.write_bytes(permitted)
    recorded = lab.tool("record_finding", **{**FINDING, "observation": "The samples use pseudonymous study IDs."},
                        artifacts=[{"file": path.name, "lines": [2, 2]}], detail="full")
    saved, = recorded["artifacts"]
    assert recorded["local_record"] and not recorded["pending_local"]
    assert saved["source_sha256"] == sha(permitted) and saved["sha256"] == sha(b"sample-A,4111.2\n")
    assert lab.blob("Redacted credentials are absent. Password: [redacted]")


def check_pending_and_scope(root):
    lab = Lab(root)
    payload = b"\x00\x01\xff\x04"
    path = lab.workspace / "spectra.raw"
    path.write_bytes(payload)
    artifact = {"file": path.name, "media_type": "application/octet-stream", "expected_sha256": sha(payload)}
    call = {"artifact_file": artifact}
    marker = "approved_opaque_sha256"
    assert marker in lab.capture("file", **call, error=True)
    assert marker in lab.capture("file", direct=True, **call, error=True)
    assert not journal_state(lab)[0]

    # Approval is scoped to the current project and exact bytes.
    other = Lab(root / "peer")
    other.project[marker] = [sha(payload)]
    other.save()
    assert marker in lab.capture("file", **call, error=True)
    lab.project[marker] = [sha(payload)]
    stopped = instrument_cli(root / "offline.py", "if sys.argv[4] == 'capture':\n    sys.exit(71)\n")
    lab.save(stopped)
    queued = lab.capture("file", **call)
    assert queued["pending_local"] == 1 and not queued["local_record"], queued
    pending = journal_state(lab)
    assert [row[-1] for row in pending[1]] == [payload]
    lab.project.pop(marker)
    lab.save()
    archive = lab.path / "evidence.nao"
    before = archive.read_bytes()
    retry = lab.tool("retry_research_delivery")
    assert marker in retry["local_retry"] and retry["pending_local"] == 1, retry
    assert journal_state(lab) == pending and archive.read_bytes() == before

    lab.project[marker] = [sha(payload)]
    lab.save()
    assert not lab.tool("retry_research_delivery")["pending_local"]
    confirmed = lab.capture("file", **call)
    assert confirmed["local_record"] and not confirmed["pending_local"]
    assert lab.capture("file", **call)["local_record"] == confirmed["local_record"]
    assert not journal_state(lab)[1]
    result = lab.exchange("recover", head=lab.snapshot(), descriptor=confirmed["local_record"],
                          file="readback.bin", bytes=len(payload))
    assert Path(result["file"]).read_bytes() == payload


def check_split_approval(root):
    lab = Lab(root)
    raw = b"\x00" * (256 * 1024) + b"\xff" * 7
    source = lab.workspace / "matrix.bin"
    source.write_bytes(raw)
    lab.approve_opaque(raw)
    lab.save()
    assert lab.project["approved_opaque_sha256"] == [sha(raw)]
    saved = lab.tool("record_finding", **FINDING, detail="full", artifacts=[{"file": source.name, "split": True}])
    assert saved["local_record"] and not saved["pending_local"], saved
    artifacts = saved["artifacts"]
    assert len(artifacts) == 2 and all(row["source_sha256"] == sha(raw) for row in artifacts)
    assert [row["sha256"] for row in artifacts] == [sha(raw[:256 * 1024]), sha(raw[256 * 1024:])]
    copy = lab.exchange("recover", head=saved["evidence_head"], expected_sha256=sha(raw),
                        parts=[row["record_id"] for row in artifacts], file="matrix.bin")
    assert Path(copy["file"]).read_bytes() == raw


def check_incoming_archives(root):
    source, receiver = Lab(root / "source"), Lab(root / "receiver")
    receiver_file = receiver.path / "evidence.nao"
    question = source.put("question", {"scale": 7}, subject="Sediment carrier")
    head = source.snapshot()
    output = Path(source.exchange("extract", head=head, file="review.nao", full=True)["file"])
    supplied = {"file": output.name, "expected_head": head}
    receiver.options["exchange_directory"] = str(output.parent)
    receiver.save()
    before = receiver_file.read_bytes()
    for name, args in (
        ("open", supplied),
        ("merge", {"sources": [supplied]}),
        ("trace", {"sources": [supplied], "record_id": question}),
    ):
        error = receiver.exchange(name, **args, error=True)
        assert "approved_opaque_sha256" in error
        assert receiver_file.read_bytes() == before and not list(output.parent.glob(".naome-*"))
    receiver.project["approved_opaque_sha256"] = [sha(output.read_bytes())]
    receiver.save()
    assert receiver.exchange("open", **supplied)["verification"]["head"] == head
    assert receiver.exchange("merge", sources=[supplied])["completed"]
    assert receiver.cli("show", head, question)["subject"] == "Sediment carrier"
    original = output.read_bytes()
    output.write_bytes(original + b"revision")
    assert "approved_opaque_sha256" in receiver.exchange("open", **supplied, error=True)
    assert output.read_bytes() == original + b"revision"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        check_no_capture(root / "text")
        check_pending_and_scope(root / "payload")
        check_split_approval(root / "split-approval")
        check_incoming_archives(root / "exchange")
    print("PASS: synthetic restrictions, bounded source selection, approval-scoped retry, exact opaque import.")
