"""Review corrections across archive writers, pinned history, and deferred claim batches."""

import json
import tempfile
from pathlib import Path

from integration import instrument_cli
from research_graph import link
from native_lab import Lab, unadmitted_selector


class Study(Lab):
    def __init__(self, root):
        super().__init__(root, "study", chat="review", turn="experiment")
        self.question = self.note("question", "Which thresholds did instrument A exceed?")
        self.note("method", "Compare the measured positions")

    def configure(self, head):
        self.project["search_head"] = head
        self.save()

    def write(self, category, title=None, **kwargs):
        if "coverage" in kwargs or any("coverage" in e for e in kwargs.get("inputs", [])):
            kwargs["input_head"] = self.selector_head
        if title:
            kwargs.update(title=title, summary=title)
        return self.tool("capture_research", category=category, sources=kwargs.pop("sources", []), **kwargs)

    def note(self, category, title, **kwargs):
        return self.write(category, title, **kwargs)["local_record"]

    def reading(self, end, source, extent=None):
        edge = link("source-input", source, coverage=extent) if extent else link("evidence", source)
        return self.note("measurement", "Instrument A", inputs=[edge], measurement={
            "gauge": "A", "mode": "axial", "event": 1, "positions": [0, end], "unit": "mm", "source": "log"})

    def claim(self, threshold, reading, **kwargs):
        return self.write("claim", assertion={"difference_above": threshold, "unit": "mm"},
                          inputs=[link("reading", reading)], **kwargs)

    def inspect(self, record, view="record"):
        return self.tool("inspect_research", record_id=record, view=view)

    def in_question(self, claim):
        return next(row["review"] for row in self.inspect(self.question, "question")["records"]
                    if row["record_id"] == claim)


def proposed_regions(study):
    profile, study.selector_head = unadmitted_selector(study.path)
    return lambda start, end: {"profile": profile, "selector": {"ranges": [[start, end]]}}


def external_correction(root):
    study = Study(root)
    extent = proposed_regions(study)
    source = study.note("observation", "Published log", sources=["Test instrument log"])
    evidence = study.note("observation", "Compared with original trace", sources=["Original trace"])
    reading = study.reading(4, source, extent(0, 5))
    original = study.claim(3, reading)
    claim = original["local_record"]
    disjoint = study.claim(3, study.reading(6, source, extent(6, 9)))["local_record"]
    assert original["review"]["basis"] == "journal"
    before = study.cli("snapshot", "Before peer correction")
    document = root / "peer.json"
    # The other writer uses the Protocol directly. The notice has no question link.
    notice = {"kind": "notice", "scope": "study", "subject": "Transcription error",
              "fields": {"action": "correct-input", "reason": "Readback disagrees", "coverage": extent(1, 2)},
              "inputs": [link("source-version", source), link("evidence", evidence),
                         link("selector-profile", extent(1, 2)["profile"])]}
    document.write_text(json.dumps(notice))
    corrected = study.cli("put", document)
    document.write_text(json.dumps({**notice, "scope": "other-study", "subject": "Private review"}))
    private = study.cli("put", document)
    head = study.cli("snapshot", "After peer correction")
    study.configure(head)
    # Without an admitted selector, both declarations remain open for reassessment.
    assert set(study.inspect(corrected, "live_impact")["affected_claims"]) == {claim, disjoint}
    assert study.tool("inspect_research", record_id=private, view="live_impact", error=True)
    records = study.tool("lookup_research", limit=10)["records"]
    recent = next(row["review"] for row in records if row["record_id"] == claim)
    for current in (recent, study.inspect(claim)["review"], study.tool("assess_research", record_id=claim),
                    study.in_question(claim)):
        assert current["state"] == "needs_review" and current["head"] == head, current
        assert current["notices"] == [corrected] and private not in json.dumps(current)
        assert not current["limited_coverage"] and "assessment" not in current
    assert study.inspect(disjoint)["review"]["state"] == "needs_review"
    assert study.in_question(disjoint)["state"] == "needs_review"
    assert "correction" in study.claim(2, reading, error=True)
    # An unavailable pin must never silently restore the saved arithmetic standing.
    settings = json.loads(study.config.read_text())
    study.config.write_text(json.dumps({**settings, "nao": str(root / "missing-cli")}))
    for current in (study.inspect(claim)["review"], study.tool("assess_research", record_id=claim)):
        assert current["state"] == "incomplete" and current["limited_coverage"] and "assessment" not in current
    study.configure(head)
    assert study.cli("replay", original["review"]["assessment"]["receipt"], "--require-match")["matches"]
    study.configure(before)
    for current in (study.inspect(claim)["review"], study.in_question(claim)):
        assert current["head"] == before and current["state"] == "supported_by_reading"
        assert corrected not in json.dumps(current)


def corrected_justification(root):
    study = Study(root)
    log = study.note("observation", "Original log", sources=["Instrument A log"])
    check = study.note("observation", "Calibration offset", sources=["Calibration report B"])
    old, new = study.reading(4, log), study.reading(2, log)
    claim = study.claim(3, old)["local_record"]
    corrected = study.write("correction", "Apply calibration", inputs=[
        link("source-version", old), link("replacement-reading", new), link("evidence", check)])
    prior, = corrected["affected_claims"]
    assert prior["assessment"]["standing"] == "refuted"
    before = study.cli("snapshot", "Before checking calibration instrument")
    study.configure(before)
    assert study.in_question(claim)["state"] == "refuted_by_reading"
    dispute = study.write("correction", "Calibration report B concerns a different instrument",
                          inputs=[link("target", check)], sources=["Matched instrument serial numbers"])
    disputed = dispute["local_record"]
    assert study.inspect(disputed, "live_impact")["affected_claims"] == [claim]
    updated, = dispute["affected_claims"]
    assert updated["record_id"] == claim
    for current in (updated, study.inspect(claim)["review"], study.tool("assess_research", record_id=claim)):
        assert current["state"] == "needs_review" and current["notices"] == [corrected["local_record"], disputed], current
        assert "assessment" not in current
    assert disputed not in json.dumps(study.in_question(claim))
    head = study.cli("snapshot", "After checking calibration instrument")
    study.configure(head)
    pinned = study.in_question(claim)
    assert pinned["state"] == "needs_review" and disputed in pinned["notices"]
    assert study.cli("replay", prior["assessment"]["receipt"], "--require-match")["matches"]


def external_intermediate(root):
    study = Study(root)
    source = study.note("observation", "Sensor log", sources=["Original log"])
    native = root / "reduction.json"
    native.write_text(json.dumps({"kind": "derivation", "scope": "study", "subject": "Peer reduction",
                                  "fields": {}, "inputs": [link("evidence", source)]}))
    derivation = study.cli("put", native)
    study.configure(study.cli("snapshot", "Admit peer reduction"))
    claim = study.claim(2, study.reading(3, derivation))["local_record"]
    result = study.write("correction", "Sensor log belongs to a different instrument",
                         inputs=[link("target", source)], sources=["Serial number check"])
    affected, = result["affected_claims"]
    assert affected["record_id"] == claim and affected["state"] == "needs_review"
    impact = study.inspect(result["local_record"], "live_impact")
    assert impact["affected_claims"] == [claim] and not impact["limited_coverage"]


def evaluated_findings(root):
    study = Study(root)
    extent = proposed_regions(study)
    question_id = study.note("question", "Does the local register record the archive opening?")
    question = link("question", question_id)
    old = study.note("observation", "Original transcription", sources=["Local register, opening notices"])
    new = study.note("observation", "Verified transcription", sources=["Local register, revised opening notices"])
    proof = study.note("observation", "Independent transcription", sources=["Photograph of the original register"])
    plan = study.note("method", "Compare the wording of the original entries", inputs=[question])
    evaluation = {"outcome": "descriptive", "basis": "The passage uses the wording of a public announcement.",
                  "limits": "The entry alone cannot establish that the opening took place."}

    def result(title, evidence, *, method=plan, previous=None):
        inputs = [question, link("plan", method), evidence]
        if previous:
            inputs.append(link("previous-version", previous))
        return study.note("result", title, inputs=inputs, evaluation=evaluation)

    affected = result("Finding based on the first rows", link("source-input", old, coverage=extent(0, 3)))
    disjoint = result("Finding based on later rows", link("source-input", old, coverage=extent(3, 5)))
    unknown = result("Finding with no recorded row bounds", link("evidence", old))
    downstream = result("Synthesis using the first finding", link("evidence", affected))
    successor = result("Finding reassessed using the revised reading", link("evidence", new), previous=affected)
    def rows():
        graph = study.tool("inspect_research", record_id=question_id, view="question", include_workflow=True)
        return {row["record_id"]: row for row in graph["records"]}

    before = study.cli("snapshot", "Before correcting the transcription")
    corrected = study.note("correction", "The first two rows were miscopied", coverage=extent(0, 2),
                           inputs=[link("source-version", old), link("evidence", proof)])
    assert rows()[affected]["evaluation"] == evaluation
    study.configure(before)
    assert rows()[affected]["revised_by"] == [successor]
    study.configure(study.cli("snapshot", "After correcting the transcription"))
    impact = study.inspect(corrected, "impact")
    assert {affected, disjoint} <= set(impact["needs_reassessment"]["derivation"])
    assert not impact["outside_scope"]
    assert impact["advisory"] and not impact["policy_applied"]
    assert impact["budget"] == 512 and impact["bytes_read"] > 0
    limited = study.tool("inspect_research", view="impact", record_id=corrected, byte_limit=0)
    assert limited["byte_limit_reached"] and limited["limited_coverage"]
    assert limited["bytes_read"] == 0 and limited["cli"][0]["next_action"] == "increase_byte_budget"
    study.options["archive_access"] = False
    study.save()
    scoped = study.tool("inspect_research", view="impact", record_id=corrected, budget=1)
    assert scoped["limited_coverage"] and scoped["cli"][0]["next_action"] == "increase_budget"
    assert scoped["bytes_read"] is None and not {"frontier", "unscanned"} & scoped.keys()
    for extra in ({"budget": 513}, {"head": scoped["head"]}, {"policy": scoped["head"]}):
        assert study.tool("inspect_research", view="impact", record_id=corrected, error=True, **extra)
    study.options["archive_access"] = True
    study.save()
    by_id = rows()
    for identifier in (affected, disjoint, unknown, downstream, successor):
        assert by_id[identifier]["evaluation"] == evaluation
    assert by_id[affected]["revised_by"] == [successor]


def deferred_claims(root):
    study = Study(root)
    log = study.note("observation", "Uncorrected log", sources=["Test instrument"])
    check = study.note("observation", "Independent readback", sources=["Reference instrument"])
    old, new = study.reading(32, log), study.reading(5, log)
    claims = [study.claim(t, old)["local_record"] for t in range(1, 18)]
    def correct():
        return study.write("correction", "Replace original reading", inputs=[
            link("source-version", old), link("evidence", check), link("replacement-reading", new)])
    # The batch shares the two rule inputs, never a judgment or its replay.
    trace = root / "commands.txt"
    study.save(instrument_cli(root / "count.py",
        f"with open({str(trace)!r}, 'a') as log: print(sys.argv[4], file=log)\n"))
    receipt = correct()
    study.save()
    commands = trace.read_text().splitlines()
    assert commands.count("blob") == 2 and commands.count("assess") == commands.count("replay") == 16
    notice = receipt["local_record"]
    assert len(receipt["affected_claims"]) == 16 and receipt["queued_claims"] == 1
    assert set(study.inspect(notice, "live_impact")["affected_claims"]) == set(claims)
    assert study.tool("research_status")["chat_pending_reviews"] == 1
    assert study.tool("retry_research_delivery")["chat_pending_reviews"] == 0
    for threshold, claim in enumerate(claims, 1):
        current = study.inspect(claim)["review"]
        assert current["notices"] == [notice] and current["reading"] == new
        assert current["assessment"]["standing"] == ("supported" if 5 > threshold else "refuted")
        assert study.cli("replay", current["assessment"]["receipt"], "--require-match")["matches"]
    assert correct()["queued_claims"] == 0 and study.tool("research_status")["chat_pending_reviews"] == 0


if __name__ == "__main__":
    for scenario in (external_correction, corrected_justification, external_intermediate, evaluated_findings, deferred_claims):
        with tempfile.TemporaryDirectory() as tmp:
            scenario(Path(tmp))
        print("PASS:", scenario.__name__)
