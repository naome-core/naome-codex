"""Exercise the actual card payloads across findings, revisions and measurement reviews."""

import json
import tempfile
from pathlib import Path

from correction_review import Study, link
from integration import call


def show(study, **options):
    reply = call(study.env, "show_research", meta=study.meta, **options)
    assert not reply["isError"], reply
    return reply


def block(study, record, **options):
    return show(study, record_id=record, **options)["_meta"]["naome/research-block"]


def views(study, record, question, query):
    yield block(study, record)
    yield show(study, query=record)["_meta"]["naome/research-block"]
    for options in ({"limit": 10}, {"query": query, "limit": 10}):
        yield show(study, **options)["_meta"]["naome/research-details"][record]
    yield show(study, view="question", record_id=question)["_meta"]["naome/question-content"][record]


def findings(root):
    study = Study(root)
    evidence = "All fifteen tools started. No hook ran."
    observation = study.tool("record_finding", stage="observation", title="Restart",
                             question="Does recording work after restart?", method="Restart and read back a finding.",
                             observation=evidence, sources=["Desktop test"], limits="One device.",
                             next_check="Try another device.", detail="full")
    saved = observation["local_record"]
    question = observation["records"]["question"]
    checkpoint = block(study, saved)
    assert "outcome" not in checkpoint and checkpoint["summary"] == evidence
    assert checkpoint["limits"] == "One device." and checkpoint["next_check"] == "Try another device."
    assert "no verdict" in study.tool("record_finding", stage="observation", title="Invalid", change="An inference.",
                                      continue_from=saved, observation=evidence, sources=["Desktop test"], error=True)
    for outcome in ("supported", "refuted", "inconclusive", "descriptive"):
        # Deliberately keep all the prose identical. Only the recorded verdict changes.
        result = study.tool("record_finding", title="Restart", continue_from=saved,
                            summary="Recording after restart.", limits="One run.", outcome=outcome)
        for detail in views(study, result["local_record"], question, "Restart"):
            assert detail["outcome"] == outcome and detail["basis"] == evidence, detail
            assert detail["limits"] == "One run." and "next_check" not in detail
    head = study.cli("snapshot", "Visible findings")
    assert block(study, result["local_record"], head=head)["basis"] == evidence
    assert show(study, query="Restart", head=head)["_meta"]["naome/research-details"][result["local_record"]]["basis"] == evidence
    change = "Startup now works without a bootstrapper."
    added = study.tool("record_finding", title="Startup", continue_from=saved,
                       summary="No startup step is required.", limits="One run.", change=change)
    key = added["local_record"]
    assert block(study, key)["change"] == change
    assert show(study, query="bootstrapper")["_meta"]["naome/research-details"][key]["change"] == change
    assert study.inspect(key)["fields"]["evaluation"]["change"] == change
    alert = study.note("correction", "The log came from another run.", inputs=[link("target", saved)],
                       sources=["Timestamps"])
    affected = block(study, result["local_record"])
    assert affected["review"]["state"] == "needs_review" and alert in affected["review"]["notices"]
    assert affected["reading_check"] == {"reasons": ["The log came from another run."]}
    assert "review" not in block(study, result["local_record"], head=head)
    quiet = call(study.env, "lookup_research", meta=study.meta, query="Restart")
    assert set(quiet) == {"content", "isError"} and not quiet["isError"]


def corrections(root):
    study = Study(root)
    log = study.note("observation", "Original log", sources=["Instrument A"])
    proof = study.note("observation", "Calibration report", sources=["Calibration certificate"])
    old, new = study.reading(4, log), study.reading(2, log)
    claim = study.claim(3, old)["local_record"]
    before = study.cli("snapshot", "Original reading")
    original = block(study, claim)
    assert original["review"]["state"] == "supported_by_reading"
    assert original["reading_check"]["current"] == {"positions": ["0", "4"], "unit": "mm"}
    reason = "The calibration was off by 2 mm."
    notice = study.note("correction", reason, inputs=[
        link("source-version", old), link("replacement-reading", new), link("evidence", proof)])
    after = study.cli("snapshot", "Revised reading")
    for detail in views(study, claim, study.question, "Instrument A"):
        check = detail["reading_check"]
        assert check["previous"] == original["reading_check"]["current"]
        assert check["current"] == {"positions": ["0", "2"], "unit": "mm"}
        assert check["threshold"] == "3" and check["reasons"] == [reason]
    revised = block(study, claim)
    assert revised["review"]["state"] == "refuted_by_reading"
    assert block(study, notice)["reading_check"]["current"] == revised["reading_check"]["current"]
    assert block(study, old)["reading_check"]["current"] == revised["reading_check"]["current"]
    assert block(study, claim, head=before)["reading_check"] == original["reading_check"]
    objection = "The certificate belongs to a different instrument."
    study.note("correction", objection, inputs=[link("target", proof)], sources=["Serial numbers"])
    for record in (claim, old, notice):
        disputed = block(study, record)["reading_check"]
        assert disputed["objections"] == [objection] and "current" not in disputed, disputed
        assert [r["positions"] for r in disputed["alternatives"]] == [["0", "4"], ["0", "2"]]
        assert disputed["conflict"]
    latest = study.cli("snapshot", "Disputed reading")
    historical = block(study, claim, head=latest)
    assert historical["review"]["state"] == "needs_review"
    assert historical["reading_check"]["objections"] == [objection], historical["reading_check"]
    assert block(study, claim, head=after)["reading_check"] == revised["reading_check"]
    assert objection not in json.dumps(show(study, record_id=claim, head=after))
    assert study.cli("replay", revised["review"]["assessment"]["receipt"], "--require-match")["matches"]


def revision(root):
    study = Study(root)
    question = study.note("question", "When did the bridge open?")
    plan = study.note("method", "Compare two contemporary sources.")
    source = study.note("observation", "A guide mentions 1912.", sources=["Local guide"])
    setup = [link("question", question), link("plan", plan)]
    first = study.note("result", "The bridge opened in 1912.", inputs=[*setup, link("evidence", source)],
                       evaluation={"outcome": "supported", "basis": "The guide dates it to 1912.",
                                   "limits": "The guide does not cite its source."})
    before = study.cli("snapshot", "First account")
    record = study.note("observation", "The first crossing was in 1913.", sources=["Original register"])
    new = study.note("result", "The bridge opened in 1913.",
                     inputs=[*setup, link("previous-version", first), link("evidence", record)],
                     evaluation={"outcome": "supported", "basis": "The register documents the first crossing.",
                                 "limits": "The date is local to this bridge."})
    assert block(study, new)["previous_summary"] == "The bridge opened in 1912."
    assert block(study, first)["summary"] == "The bridge opened in 1912."
    assert block(study, first)["superseded"]
    assert "superseded" not in block(study, first, head=before)
    latest = study.cli("snapshot", "Revised account")
    assert block(study, first, head=latest)["superseded"]
    assert "superseded" not in block(study, new, head=latest)
    graph = show(study, record_id=question, view="question")
    assert graph["_meta"]["naome/question-content"][new]["previous_summary"] == "The bridge opened in 1912."


def scalar(root):
    study = Study(root)
    old_value, new_value = 9007199254740993, 9007199254740992
    reading = {"quantity": "count", "unit": "ticks", "value": old_value}
    old = study.note("measurement", "Counter", measurement=reading, sources=["First readout"])
    new = study.note("measurement", "Counter", measurement=dict(reading, value=new_value), sources=["Second readout"])
    proof = study.note("observation", "Frame was counted twice.", sources=["Trace comparison"])
    claim = study.write("claim", assertion=reading, inputs=[link("reading", old)])["local_record"]
    study.note("correction", "Remove the repeated frame.",
               inputs=[link("source-version", old), link("replacement-reading", new), link("evidence", proof)])
    corrected = block(study, claim)
    assert corrected["review"]["state"] == "refuted_by_reading"
    assert corrected["reading_check"]["previous"]["value"] == "9007199254740993"
    assert corrected["reading_check"]["current"]["value"] == "9007199254740992"


if __name__ == "__main__":
    for scenario in (findings, corrections, revision, scalar):
        with tempfile.TemporaryDirectory() as tmp:
            scenario(Path(tmp))
        print("PASS:", scenario.__name__)
