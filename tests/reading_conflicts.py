"""A failed proposition must survive a new reader without becoming a verified claim."""

import json
import tempfile
from pathlib import Path

from integration import call, instrument_cli
from native_lab import Lab


READING = {"gauge": "beam-A", "event": 2, "unit": "div", "positions": [10, 12],
           "source": "synthetic beam A", "mode": "axial"}
REPORT = dict(title="Beam displacement", question="Did beam A move by more than three divisions?",
              method="Subtract initial from final position.", observation="From 10 to 12 divisions.",
              summary="Beam A moved by more than three divisions.", outcome="supported",
              limits="One synthetic cycle.", sources=["reading.json"], measurement_file="reading.json")
FALSE = {"difference_above": 3, "unit": "div"}
TRUE = {"difference_above": 1, "unit": "div"}


def lookup(lab, record):
    item, = lab.tool("lookup_research", topic=record)["hits"]
    return item


def rejected(lab, report, assertion, reason):
    reply = lab.tool("record_finding", **report, assertion=assertion)
    check = reply["reading_check"]
    assert reply["local_record"] and not reply["pending_local"]
    assert check["state"] == "not_confirmed" and check["reason"] and "assessment" not in check
    assert check.get("notice"), ("The refused check vanished after the reply", check)
    assert check["outcome"] == reason and check["assertion"] == assertion
    pinned = lab.tool("inspect_research", view="summary", record_id=reply["local_record"], head=reply["evidence_head"])
    assert check["notice"] in pinned.get("review", {}).get("notices", []), "The returned pin lost the refusal"
    return reply["local_record"], check


def conflict(root, first):
    lab = Lab(root)
    (lab.workspace / "reading.json").write_text(json.dumps(READING))
    if first:
        plain = lab.tool("record_finding", **REPORT)["local_record"]
        assert lookup(lab, plain)["evaluation_by"] == "author"
        earlier = lab.snapshot()
    record, denied = rejected(lab, REPORT, FALSE, "refuted")
    assert rejected(lab, REPORT, FALSE, "refuted") == (record, denied)
    assert denied["notice"] != record
    if first:
        assert plain == record
        old = lab.tool("inspect_research", view="summary", record_id=record, head=earlier)
        assert "review" not in old
    else:
        earlier = lab.snapshot()
    # Checking a different, true proposition must not clear the contradiction.
    other = lab.tool("record_finding", **REPORT, assertion=TRUE)
    assert other["local_record"] == record
    ok = other["reading_check"]["review"]["assessment"]
    assert ok["standing"] == "supported" and lab.assess("replay", record_id=ok["receipt"])["matches"]
    _, wrong = rejected(lab, REPORT, dict(FALSE, unit="mm"), "inconclusive")
    assert wrong["notice"] != denied["notice"]
    head = lab.seal()
    lab.start("different-reader")
    (lab.workspace / "reading.json").unlink()
    for hit in [lookup(lab, record), next(hit for hit in lab.tool("lookup_research", topic=REPORT["title"])["hits"]
                                          if hit["record_id"] == record)]:
        assert hit["inspect_before_reuse"] and not {"summary", "outcome"} & hit.keys(), hit
        assert {item["outcome"] for item in hit["review"]["failed_checks"]} == {"refuted", "inconclusive"}
        assert denied["notice"] in hit["review"]["notices"]
    original = lab.tool("inspect_research", view="record", record_id=record)
    assert original["fields"]["evaluation"]["outcome"] == "supported"
    assert original["review"]["state"] == "needs_review"
    for role, expected in (("target", record), ("evidence", denied["reading"])):
        notice = lab.report("show", head, denied["notice"])
        assert notice["kind"] == "notice"
        assert any(e["role"] == role and e["target"] == expected for e in notice["inputs"])
    native = lab.tool("inspect_research", view="summary", record_id=record, head=head)
    assert denied["notice"] in native["review"]["notices"]
    assert lab.tool("inspect_research", view="related", record_id=record)["review"]["failed_checks"]
    card = call(lab.env, "show_research", meta=lab.meta, record_id=record)["_meta"]["naome/research-block"]
    assert card["review"]["state"] == "needs_review" and card["review"]["failed_checks"]


def offline(root):
    lab = Lab(root)
    (lab.workspace / "reading.json").write_text(json.dumps({"quantity": "deflection", "unit": "div", "value": 2}))
    assertion = {"quantity": "deflection", "unit": "div", "value": 4}
    lab.path.rename(root / "detached")
    reply = lab.tool("record_finding", **REPORT, assertion=assertion)
    assert not reply["local_record"] and reply["pending_local"] and reply["reading_check"]["state"] == "not_started"
    (root / "detached").rename(lab.path)
    lab.start("restore")
    lab.tool("retry_research_delivery", findings_only=True)
    hit, = lab.tool("lookup_research", topic=REPORT["title"])["hits"]
    assert hit.get("inspect_before_reuse") and "outcome" not in hit, hit
    failure, = hit["review"]["failed_checks"]
    assert failure["assertion"] == assertion and failure["outcome"] == "refuted"


def negative(root):
    lab = Lab(root)
    (lab.workspace / "reading.json").write_text(json.dumps(READING))
    report = dict(REPORT, outcome="refuted", summary="The change did not exceed three divisions.")
    reply = lab.tool("record_finding", **report, assertion=FALSE)
    check = reply["reading_check"]
    assert check["review"]["state"] == "refuted_by_reading", check
    receipt = check["review"]["assessment"]
    assert receipt["standing"] == "refuted" and lab.assess("replay", record_id=receipt["receipt"])["matches"]
    lab.start("later-negative")
    hit = lookup(lab, reply["local_record"])
    assert hit["summary"] == report["summary"] and hit["outcome"] == "refuted"
    assert hit["reading_checks"][0]["review"]["assessment"] == receipt
    # A true proposition paired with a negative conclusion is also a conflict.
    record, _ = rejected(lab, dict(report, title="Opposite discrepancy"), TRUE, "supported")
    assert lookup(lab, record)["inspect_before_reuse"]


def interrupted_check(root):
    lab = Lab(root)
    (lab.workspace / "reading.json").write_text(json.dumps(READING))
    # Keep real capture and snapshots available. Only the assessment encounters an interruption.
    blocked = instrument_cli(root / "busy.py", "import sys\nif 'assess' in sys.argv:\n    sys.exit(1)\n")
    lab.save(executable=blocked)
    reply = lab.tool("record_finding", **REPORT, assertion=FALSE)
    assert reply["local_record"] and reply["pending_local"] == 1, reply
    assert reply["reading_check"]["state"] == "pending"
    lab.start("independent-pending")
    item = lab.tool("lookup_research", topic=reply["local_record"])
    assert item["pending_findings"] == 1
    pending, = item["hits"]
    assert pending["review"]["check_pending"] and "summary" not in pending and "outcome" not in pending
    lab.save()
    lab.tool("retry_research_delivery", findings_only=True)
    recovered = lab.tool("lookup_research", topic=reply["local_record"])
    assert not recovered.get("pending_findings")
    hit, = recovered["hits"]
    assert hit["review"]["failed_checks"][0]["outcome"] == "refuted"
    assert "summary" not in hit and "outcome" not in hit


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        for first in (False, True):
            conflict(base / str(first), first)
        offline(base / "offline")
        negative(base / "negative")
        interrupted_check(base / "busy")
    print("PASS: failed assertions remain visible through retry, correction review, new readers and historical pins")
