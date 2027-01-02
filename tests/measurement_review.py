"""Exercise checked writes, live impact, replay and replacement ambiguity through the released CLI."""

import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import tempfile
from pathlib import Path

from integration import call, instrument_cli
from native_lab import Lab


def concurrent_capture():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        lab = Lab(root, "study", chat="parallel", turn="one", native=False)
        journal = lab.env["NAOME_CODEX_STATE"]
        capture = lab.capture

        scalar = {"quantity": "duration", "value": 12, "unit": "seconds"}
        readings = [capture("measurement", title=title, summary=title, sources=["Counter output"],
                            measurement=scalar)["local_record"] for title in ("First reading", "Second reading")]
        lab.project["search_head"] = lab.cli("snapshot", "Measurements")
        started, release = root / "reviewing", root / "release"
        recorder = instrument_cli(root / "slow_review.py", "import sys, time\nfrom pathlib import Path\n"
            f"started, release = Path({str(started)!r}), Path({str(release)!r})\n"
            "if sys.argv[4] == 'search' and not started.exists():\n"
            "    started.touch()\n"
            "    end = time.monotonic() + 5\n"
            "    while not release.exists() and time.monotonic() < end:\n"
            "        time.sleep(0.01)\n")
        lab.save(recorder)
        for reading, corrected in zip(readings, (False, True)):
            with ThreadPoolExecutor(max_workers=1) as pool:
                claim = pool.submit(capture, "claim", error=corrected, sources=[], assertion=scalar,
                                    inputs=[{"role": "reading", "target": reading}])
                try:
                    deadline = time.monotonic() + 5
                    while not started.exists() and not claim.done() and time.monotonic() < deadline:
                        time.sleep(0.01)
                    assert started.exists() and not claim.done()
                    if corrected:
                        notice = capture("correction", title="Correct the second reading", summary="Wrong reading",
                                         sources=["Checked original"], inputs=[{"role": "target", "target": reading}])
                        assert notice["local_record"]
                    else:
                        evidence = capture("observation", title="Concurrent evidence", summary="Counter log",
                                           sources=["counter.log"])
                        assert evidence["local_record"]
                        with closing(sqlite3.connect(journal)) as db:
                            assert db.execute("SELECT 1 FROM entry WHERE record=?", (evidence["local_record"],)).fetchone()
                    assert not claim.done()
                finally:
                    release.touch()
                result = claim.result()
                if corrected:
                    assert "cited reading has a correction" in result
                else:
                    assert result["local_record"]
            started.unlink()
            release.unlink()
    print("PASS: concurrent observations persist during review, and a concurrent correction prevents a stale claim.")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lab = Lab(root, "calibration", chat="study", turn="initial", native=False)
        journal = lab.env["NAOME_CODEX_STATE"]

        def write(category, **kwargs):
            return lab.capture(category, sources=kwargs.pop("sources", []), **kwargs)

        def note(category, title, **kwargs):
            return write(category, title=title, summary=title, **kwargs)["local_record"]

        def edge(role, record):
            return {"role": role, "target": record}

        def inspect(rid, view="record"):
            return lab.tool("inspect_research", record_id=rid, view=view)

        def count():
            with closing(sqlite3.connect(journal)) as db, db:
                return db.execute("SELECT count(*) FROM entry").fetchone()[0]

        note("question", "Did the audited length difference exceed ten tokens?")
        note("method", "Tokenize the two exact catalog byte sequences.")
        evidence = note("observation", "Independent counter output", sources=["Test counter fixture"])
        event = note("observation", "A command completed without a measured value.", sources=["Counts report"])
        scalar = {"quantity": "length", "value": 890, "unit": "tokens"}
        reading = note("measurement", "Catalog length", measurement=scalar, inputs=[edge("evidence", evidence)])
        checked = write("claim", assertion=scalar, inputs=[edge("reading", reading)])
        assert checked["review"]["state"] == "supported_by_reading"
        assert "assessment" not in checked["review"]
        before = count()
        for assertion, target in [({**scalar, "value": 999}, reading), ({**scalar, "unit": "bytes"}, reading),
                                  ({**scalar, "quantity": "width"}, reading), (scalar, event)]:
            assert write("claim", error=True, assertion=assertion, inputs=[edge("reading", target)])
        assert write("claim", error=True, title="The length was 999 tokens", summary="The length was 999 tokens",
                     inputs=[edge("reading", reading)])
        assert write("claim", error=True, summary="The length was 999 tokens", assertion=scalar, inputs=[edge("reading", reading)])
        assert count() == before

        def paired(end):
            return note("measurement", "Boundary count", measurement={"gauge": "tiktoken", "mode": "catalog",
                        "event": 1, "source": "readback", "positions": [100, end], "unit": "tokens"},
                        inputs=[edge("evidence", evidence)])

        original = paired(111)
        assertion = {"difference_above": 10, "unit": "tokens"}
        args = dict(meta=lab.meta, category="claim", sources=[], assertion=assertion, inputs=[edge("reading", original)])
        quiet = call(lab.env, "capture_research", **args)
        first = json.loads(quiet["content"][0]["text"])
        assert "structuredContent" not in quiet and "review_pending" not in first
        card = call(lab.env, "capture_research", **args, display=True)
        claim = card["structuredContent"]["record_id"]
        assert first["local_record"] == claim and first["review"]["assessment"]["standing"] == "supported"
        prior = first["review"]["assessment"]["receipt"]
        new = paired(110)

        def correction(target, old=original):
            return write("correction", title="Correct the counter readback", summary="Use the independently checked endpoints.",
                         inputs=[edge("source-version", old), edge("evidence", evidence), edge("replacement-reading", target)])

        # A second writer reschedules the claim while Protocol checks its replacement.
        # Acknowledging the old generation must not consume the new one.
        lab.save(instrument_cli(root / "reschedule.py",
            "import os, sqlite3, sys\n"
            "if 'assess' in sys.argv:\n"
            "    with sqlite3.connect(os.environ['NAOME_CODEX_STATE'], timeout=0) as db:\n"
            f"        assert db.execute('UPDATE pending_review SET generation=randomblob(16) WHERE record=?', ({claim!r},)).rowcount == 1\n"))
        result = correction(new)
        lab.save()
        assert result["queued_claims"] == 1
        assert lab.tool("retry_research_delivery")["chat_pending_reviews"] == 0
        notice = result["local_record"]
        revised, = result["affected_claims"]
        assert revised["record_id"] == claim and revised["state"] == "refuted_by_reading", result
        saved = revised["assessment"]
        assert saved["standing"] == "refuted" and saved["receipt"] != prior
        assert lab.cli("replay", saved["receipt"], "--require-match")["matches"]
        assert lab.cli("replay", prior, "--require-match")["matches"]
        snap = lab.cli("snapshot", "Read receipt", "--root", saved["receipt"])
        actual = lab.cli("show", snap, saved["receipt"])
        assert prior in json.dumps(actual) and claim in json.dumps(actual)
        assert inspect(claim)["review"] == {k: v for k, v in revised.items() if k != "record_id"}
        assert inspect(notice, "live_impact")["affected_claims"] == [claim]
        assert lab.tool("assess_research", record_id=claim)["assessment"] == saved
        def claim_card():
            return call(lab.env, "show_research", meta=lab.meta, record_id=claim)["_meta"]["naome/research-block"]
        boundary = claim_card()
        assert boundary["reading_check"]["threshold"] == "10"
        assert boundary["reading_check"]["current"]["positions"] == ["100", "110"]
        assert boundary["review"]["state"] == "refuted_by_reading"
        assert correction(new)["affected_claims"][0]["assessment"] == saved
        assert write("claim", error=True, assertion={"difference_above": 9, "unit": "tokens"}, inputs=[edge("reading", original)])
        assert inspect(checked["local_record"])["review"]["state"] == "supported_by_reading"
        latest_reading = paired(113)
        third = correction(latest_reading, old=new)
        successor, = third["affected_claims"]
        assert successor["record_id"] == claim and successor["assessment"]["standing"] == "supported"
        assert successor["notices"] == [notice, third["local_record"]]
        supported = claim_card()
        assert supported["review"]["state"] == "supported_by_reading"
        assert supported["reading_check"]["previous"]["positions"] == ["100", "111"]
        assert supported["reading_check"]["current"]["positions"] == ["100", "113"]
        conflict = paired(109)
        correction(conflict)
        assert inspect(claim)["review"]["state"] == "needs_review" and "assessment" not in inspect(claim)["review"]
        unresolved = claim_card()["reading_check"]
        assert unresolved["conflict"] and "current" not in unresolved
        assert {item["positions"][1] for item in unresolved["alternatives"]} == {"109", "110", "111"}

        # Acknowledgement after a CLI outage still triggers the native assessment.
        lab.save(root / "missing")
        queued = write("claim", assertion={"difference_above": 8, "unit": "tokens"}, inputs=[edge("reading", latest_reading)])
        assert queued["local_record"] is None
        rejected = write("claim", assertion={"difference_above": 99, "unit": "tokens"}, inputs=[edge("reading", latest_reading)])
        assert rejected["local_record"] is None and rejected["pending_local"] == 2
        lab.save()
        lab.start("study", "recover")
        status = lab.tool("retry_research_delivery")
        assert status["chat_pending_reviews"] == status["chat_pending_local"] == 0
        assert status["rejected_local"] == 1
        with closing(sqlite3.connect(journal)) as db:
            retained = db.execute("SELECT record,document,local_rejection FROM entry WHERE local_rejection IS NOT NULL").fetchone()
            assert retained[0] is None and json.loads(retained[1])["fields"]["assertion"]["difference_above"] == 99
            assert "refutes this assertion" in retained[2]
        latest = lab.tool("lookup_research")["records"][0]
        assert latest["review"]["assessment"]["standing"] == "supported"
        print("PASS: invalid claims rejected before deposit, card and quiet writes share an ID, scoped corrections, ambiguous replacements, native reassessment, replay and recovery.")


if __name__ == "__main__":
    main()
    concurrent_capture()
