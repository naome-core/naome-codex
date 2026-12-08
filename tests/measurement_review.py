"""Exercise checked writes, live impact, replay and replacement ambiguity with release v0.1.10."""

import json
import os
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import tempfile
from pathlib import Path

from integration import NAO, call, cli, initialize, instrument_cli, invoke, prompt, value


def concurrent_capture():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        workspace, lab, config, journal = (root / part for part in ("work", "lab", "config.json", "journal.sqlite"))
        workspace.mkdir()
        initialize(lab)
        settings = {"nao": str(NAO), "projects": {"study": {"workspace": str(workspace), "lab": str(lab)}}}
        config.write_text(json.dumps(settings))
        env = {**os.environ, "NAOME_CODEX_CONFIG": str(config), "NAOME_CODEX_STATE": str(journal)}
        token, _ = prompt(env, workspace, "parallel", "one")

        def capture(category, **arguments):
            return value(env, "capture_research", binding_token=token, category=category, **arguments)

        scalar = {"quantity": "duration", "value": 12, "unit": "seconds"}
        readings = [capture("measurement", title=title, summary=title, sources=["Counter output"],
                            measurement=scalar)["local_record"] for title in ("First reading", "Second reading")]
        settings["projects"]["study"]["search_head"] = cli(lab, "snapshot", "Measurements")
        started, release = root / "reviewing", root / "release"
        recorder = instrument_cli(root / "slow_review.py", "import sys, time\nfrom pathlib import Path\n"
            f"started, release = Path({str(started)!r}), Path({str(release)!r})\n"
            "if sys.argv[3:4] == ['discover'] and not started.exists():\n"
            "    started.touch()\n"
            "    end = time.monotonic() + 5\n"
            "    while not release.exists() and time.monotonic() < end:\n"
            "        time.sleep(0.01)\n")
        settings["nao"] = str(recorder)
        config.write_text(json.dumps(settings))
        hook = {"cwd": str(workspace), "session_id": "parallel", "turn_id": "one",
                "tool_name": "Bash", "tool_use_id": "parallel-tool", "tool_input": {},
                "tool_response": {"exit_code": 0}}
        assert invoke(env, "hook", {"hook_event_name": "PreToolUse", **hook}) == {}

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
                        reply = invoke(env, "hook", {"hook_event_name": "PostToolUse", **hook})
                        assert "systemMessage" not in reply, reply
                        with closing(sqlite3.connect(journal)) as db:
                            record, body = db.execute("SELECT record,document FROM entry WHERE event=?",
                                                      ("tool:one:parallel-tool",)).fetchone()
                            assert record is None and json.loads(body)["journal_only"]
                            assert not db.execute("SELECT 1 FROM tool_start WHERE call_id='parallel-tool'").fetchone()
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
    print("PASS: tool completions persist during review, and a concurrent correction prevents a stale claim.")


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        workspace, lab = root / "work", root / "lab"
        workspace.mkdir()
        initialize(lab)
        cfg = root / "config.json"
        settings = {"nao": str(NAO), "projects": {"calibration": {"workspace": str(workspace), "lab": str(lab)}}}
        cfg.write_text(json.dumps(settings))
        journal = root / "journal.sqlite"
        env = {**os.environ, "NAOME_CODEX_CONFIG": str(cfg), "NAOME_CODEX_STATE": str(journal)}
        token, _ = prompt(env, workspace, "study", "initial")

        def write(category, *, error=False, **kwargs):
            return value(env, "capture_research", error=error, binding_token=token, category=category,
                         sources=kwargs.pop("sources", []), **kwargs)

        def note(category, title, **kwargs):
            return write(category, title=title, summary=title, **kwargs)["local_record"]

        def edge(role, record):
            return {"role": role, "target": record}

        def inspect(rid, view="record"):
            return value(env, "inspect_research", binding_token=token, record_id=rid, view=view)

        def count():
            with closing(sqlite3.connect(journal)) as db, db:
                return db.execute("SELECT count(*) FROM entry").fetchone()[0]

        note("question", "Did the audited length difference exceed ten tokens?")
        note("method", "Tokenize the two exact catalog byte sequences.")
        evidence = note("observation", "Independent counter output", sources=["Test counter fixture"])
        invoke(env, "hook", {"hook_event_name": "PostToolUse", "cwd": str(workspace), "session_id": "study",
                            "turn_id": "initial", "tool_name": "counter", "tool_use_id": "tool-1",
                            "tool_input": {}, "tool_response": {"exit_code": 0}})
        event = value(env, "archive_tool_event", binding_token=token, tool_call_id="tool-1")["local_record"]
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
        args = dict(binding_token=token, category="claim", sources=[], assertion=assertion, inputs=[edge("reading", original)])
        quiet = call(env, "capture_research", **args)
        first = json.loads(quiet["content"][0]["text"])
        assert "structuredContent" not in quiet and "review_pending" not in first
        card = call(env, "capture_research", **args, display=True)
        claim = card["structuredContent"]["record_id"]
        assert first["local_record"] == claim and first["review"]["assessment"]["standing"] == "supported"
        prior = first["review"]["assessment"]["receipt"]
        new = paired(110)

        def correction(target, old=original):
            return write("correction", title="Correct the counter readback", summary="Use the independently checked endpoints.",
                         inputs=[edge("source-version", old), edge("evidence", evidence), edge("replacement-reading", target)])
        result = correction(new)
        notice = result["local_record"]
        revised, = result["affected_claims"]
        assert revised["record_id"] == claim and revised["state"] == "refuted_by_reading", result
        saved = revised["assessment"]
        assert saved["standing"] == "refuted" and saved["receipt"] != prior
        assert cli(lab, "replay", saved["receipt"], "--require-match")["matches"]
        assert cli(lab, "replay", prior, "--require-match")["matches"]
        snap = cli(lab, "snapshot", "Read receipt", "--root", saved["receipt"])
        actual = cli(lab, "show", snap, saved["receipt"])
        assert prior in json.dumps(actual) and claim in json.dumps(actual)
        assert inspect(claim)["review"] == {k: v for k, v in revised.items() if k != "record_id"}
        assert inspect(notice, "live_impact")["affected_claims"] == [claim]
        assert value(env, "assess_research", binding_token=token, record_id=claim)["assessment"] == saved
        assert correction(new)["affected_claims"][0]["assessment"] == saved
        assert write("claim", error=True, assertion={"difference_above": 9, "unit": "tokens"}, inputs=[edge("reading", original)])
        assert inspect(checked["local_record"])["review"]["state"] == "supported_by_reading"
        latest_reading = paired(113)
        third = correction(latest_reading, old=new)
        successor, = third["affected_claims"]
        assert successor["record_id"] == claim and successor["assessment"]["standing"] == "supported"
        assert successor["notices"] == [notice, third["local_record"]]
        conflict = paired(109)
        correction(conflict)
        assert inspect(claim)["review"]["state"] == "needs_review" and "assessment" not in inspect(claim)["review"]

        # Acknowledgement after a CLI outage still triggers the native assessment.
        settings["nao"] = str(root / "missing")
        cfg.write_text(json.dumps(settings))
        queued = write("claim", assertion={"difference_above": 8, "unit": "tokens"}, inputs=[edge("reading", latest_reading)])
        assert queued["local_record"] is None
        rejected = write("claim", assertion={"difference_above": 99, "unit": "tokens"}, inputs=[edge("reading", latest_reading)])
        assert rejected["local_record"] is None and rejected["pending_local"] == 2
        settings["nao"] = str(NAO)
        cfg.write_text(json.dumps(settings))
        token, _ = prompt(env, workspace, "study", "recover")
        status = value(env, "research_status", binding_token=token)
        assert status["chat_pending_reviews"] == status["chat_pending_local"] == 0
        assert status["rejected_local"] == 1
        with closing(sqlite3.connect(journal)) as db:
            retained = db.execute("SELECT record,document,local_rejection FROM entry WHERE local_rejection IS NOT NULL").fetchone()
            assert retained[0] is None and json.loads(retained[1])["fields"]["assertion"]["difference_above"] == 99
            assert "refutes this assertion" in retained[2]
        latest = value(env, "lookup_research", binding_token=token)["records"][0]
        assert latest["review"]["assessment"]["standing"] == "supported"
        print("PASS: invalid claims rejected before deposit, card and quiet writes share an ID, scoped corrections, ambiguous replacements, native reassessment, replay and recovery.")


if __name__ == "__main__":
    main()
    concurrent_capture()
