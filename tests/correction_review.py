"""Review corrections across archive writers, pinned history, and deferred claim batches."""

import json
import os
import tempfile
from pathlib import Path

from integration import NAO, cli, initialize, prompt, value
from research_graph import NETWORK, link


class Study:
    def __init__(self, root):
        self.lab = root / "lab"
        workspace = root / "work"
        workspace.mkdir()
        initialize(self.lab)
        self.config = root / "config.json"
        self.enrollment = {"workspace": str(workspace), "lab": str(self.lab)}
        self.configure()
        self.env = {**os.environ, "NAOME_CODEX_CONFIG": str(self.config), "NAOME_CODEX_STATE": str(root / "journal.sqlite")}
        self.token, _ = prompt(self.env, workspace, "review", "experiment")
        self.question = self.note("question", "Which thresholds did instrument A exceed?")
        self.note("method", "Compare the measured positions")

    def configure(self, head=None):
        if head:
            self.enrollment["search_head"] = head
        self.config.write_text(json.dumps({"nao": str(NAO), "projects": {"study": self.enrollment}}))

    def call(self, tool, **kwargs):
        return value(self.env, tool, binding_token=self.token, **kwargs)

    def write(self, category, title=None, **kwargs):
        if title:
            kwargs.update(title=title, summary=title)
        return self.call("capture_research", category=category, sources=kwargs.pop("sources", []), **kwargs)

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
        return self.call("inspect_research", record_id=record, view=view)

    def in_question(self, claim):
        return next(row["review"] for row in self.inspect(self.question, "question")["records"]
                    if row["record_id"] == claim)


def extent(start, end):
    return {"profile": "table-rows", "selector": {"ranges": [[start, end]]}}


def external_correction(root):
    study = Study(root)
    source = study.note("observation", "Published log", sources=["Test instrument log"])
    evidence = study.note("observation", "Compared with original trace", sources=["Original trace"])
    reading = study.reading(4, source, extent(0, 5))
    original = study.claim(3, reading)
    claim = original["local_record"]
    disjoint = study.claim(3, study.reading(6, source, extent(6, 9)))["local_record"]
    assert original["review"]["basis"] == "journal"
    before = cli(study.lab, "snapshot", "Before peer correction")
    document = root / "peer.json"
    # The other writer uses the Protocol directly. The notice has no question link.
    notice = {"kind": "notice", "scope": "study", "subject": "Transcription error",
              "fields": {"action": "correct-input", "reason": "Readback disagrees", "coverage": extent(1, 2)},
              "inputs": [link("source-version", source), link("evidence", evidence)]}
    document.write_text(json.dumps(notice))
    corrected = cli(study.lab, "put", document)
    document.write_text(json.dumps({**notice, "scope": "other-study", "subject": "Private review"}))
    private = cli(study.lab, "put", document)
    head = cli(study.lab, "snapshot", "After peer correction")
    study.configure(head)
    assert study.inspect(corrected, "live_impact")["affected_claims"] == [claim]
    assert study.call("inspect_research", record_id=private, view="live_impact", error=True)
    records = study.call("lookup_research", limit=10)["records"]
    recent = next(row["review"] for row in records if row["record_id"] == claim)
    for current in (recent, study.inspect(claim)["review"], study.call("assess_research", record_id=claim),
                    study.in_question(claim)):
        assert current["state"] == "needs_review" and current["head"] == head, current
        assert current["notices"] == [corrected] and private not in json.dumps(current)
        assert not current["limited_coverage"] and "assessment" not in current
    assert study.inspect(disjoint)["review"]["state"] == "supported_by_reading"
    assert study.in_question(disjoint)["state"] == "supported_by_reading"
    assert "correction" in study.claim(2, reading, error=True)
    # An unavailable pin must never silently restore the saved arithmetic standing.
    settings = json.loads(study.config.read_text())
    study.config.write_text(json.dumps({**settings, "nao": str(root / "missing-cli")}))
    for current in (study.inspect(claim)["review"], study.call("assess_research", record_id=claim)):
        assert current["state"] == "incomplete" and current["limited_coverage"] and "assessment" not in current
    study.configure(head)
    assert cli(study.lab, "replay", original["review"]["assessment"]["receipt"], "--require-match")["matches"]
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
    before = cli(study.lab, "snapshot", "Before checking calibration instrument")
    study.configure(before)
    assert study.in_question(claim)["state"] == "refuted_by_reading"
    dispute = study.write("correction", "Calibration report B concerns a different instrument",
                          inputs=[link("target", check)], sources=["Matched instrument serial numbers"])
    disputed = dispute["local_record"]
    assert study.inspect(disputed, "live_impact")["affected_claims"] == [claim]
    updated, = dispute["affected_claims"]
    assert updated["record_id"] == claim
    for current in (updated, study.inspect(claim)["review"], study.call("assess_research", record_id=claim)):
        assert current["state"] == "needs_review" and current["notices"] == [corrected["local_record"], disputed], current
        assert "assessment" not in current
    assert disputed not in json.dumps(study.in_question(claim))
    head = cli(study.lab, "snapshot", "After checking calibration instrument")
    study.configure(head)
    pinned = study.in_question(claim)
    assert pinned["state"] == "needs_review" and disputed in pinned["notices"]
    assert cli(study.lab, "replay", prior["assessment"]["receipt"], "--require-match")["matches"]


def external_intermediate(root):
    study = Study(root)
    source = study.note("observation", "Sensor log", sources=["Original log"])
    native = root / "reduction.json"
    native.write_text(json.dumps({"kind": "derivation", "scope": "study", "subject": "Peer reduction",
                                  "fields": {}, "inputs": [link("evidence", source)]}))
    derivation = cli(study.lab, "put", native)
    study.configure(cli(study.lab, "snapshot", "Admit peer reduction"))
    claim = study.claim(2, study.reading(3, derivation))["local_record"]
    result = study.write("correction", "Sensor log belongs to a different instrument",
                         inputs=[link("target", source)], sources=["Serial number check"])
    affected, = result["affected_claims"]
    assert affected["record_id"] == claim and affected["state"] == "needs_review"
    impact = study.inspect(result["local_record"], "live_impact")
    assert impact["affected_claims"] == [claim] and not impact["limited_coverage"]


def evaluated_findings(root):
    study = Study(root)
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
    other_plan = study.note("method", "Interpret the margin notes as contemporaneous", inputs=[question])
    method_consumer = result("Finding based on when the margin notes were written", link("evidence", new), method=other_plan)

    def rows():
        graph = study.call("inspect_research", record_id=question_id, view="question", include_workflow=True)
        return {row["record_id"]: row for row in graph["records"]}, graph

    def check(correction, plan_notice=None):
        by_id, _ = rows()
        for item in (affected, downstream, unknown):
            assert by_id[item]["evaluation"] == evaluation
            assert by_id[item]["evidence_review"] == {
                "state": "needs_review", "notices": [correction], "limited_coverage": False,
            }, by_id[item]
        for item in (disjoint, successor):
            assert "evidence_review" not in by_id[item], by_id[item]
        assert by_id[affected]["revised_by"] == [successor]
        if plan_notice:
            assert by_id[method_consumer]["evidence_review"]["notices"] == [plan_notice]
        else:
            assert "evidence_review" not in by_id[method_consumer]

    assert all("evidence_review" not in row for row in rows()[0].values())
    before = cli(study.lab, "snapshot", "Before correcting the transcription")
    corrected = study.note("correction", "The first two rows were miscopied", coverage=extent(0, 2),
                           inputs=[link("source-version", old), link("evidence", proof)])
    method_notice = study.note("correction", "The method treats a later hand as contemporaneous",
                               inputs=[link("target", other_plan)])
    by_id, journal = rows()
    assert all("evidence_review" not in row for row in by_id.values())
    assert by_id[affected]["evaluation"] == evaluation
    assert journal["study_analysis"]["open"] == [{"code": "study_snapshot_required"}]

    study.configure(before)
    assert all("evidence_review" not in row for row in rows()[0].values())

    head = cli(study.lab, "snapshot", "After correcting the transcription and the dating method")
    study.configure(head)
    if not NETWORK:
        settings = json.loads(study.config.read_text())
        study.config.write_text(json.dumps({**settings, "network": {"command": str(root / "absent-network")}}))
        by_id, offline = rows()
        assert by_id[affected]["evaluation"] == evaluation
        assert all("evidence_review" not in row for row in by_id.values())
        assert "workflow_analysis_unavailable" in offline["coverage_reasons"]
        return
    check(corrected, method_notice)

    document = root / "external.json"

    def native(kind, title, scope, fields, inputs=()):
        document.write_text(json.dumps({"kind": kind, "subject": title, "scope": scope, "fields": fields,
                                        "inputs": inputs}), encoding="utf-8")
        return cli(study.lab, "put", document)

    peer_notice = native("notice", "Independent evidence of a later annotation", "study",
                         {"reason": "The handwriting matches an entry dated a generation later."}, [link("target", other_plan)])
    hidden = native("occurrence", "External evidence outside the selected scope", "other-study", {})
    partial_result = native("derivation", "Finding with unavailable evidence", "study", {"evaluation": evaluation},
                            [question, link("plan", plan), link("evidence", hidden)])
    study.configure(cli(study.lab, "snapshot", "After importing peer research"))
    by_id, graph = rows()
    assert set(by_id[method_consumer]["evidence_review"]["notices"]) == {method_notice, peer_notice}
    assert by_id[partial_result]["evidence_review"] == {"state": "incomplete", "notices": [], "limited_coverage": True}
    assert "evaluation_review_incomplete" in graph["coverage_reasons"] and hidden not in json.dumps(graph)


def deferred_claims(root):
    study = Study(root)
    log = study.note("observation", "Uncorrected log", sources=["Test instrument"])
    check = study.note("observation", "Independent readback", sources=["Reference instrument"])
    old, new = study.reading(32, log), study.reading(5, log)
    claims = [study.claim(t, old)["local_record"] for t in range(1, 18)]
    def correct():
        return study.write("correction", "Replace original reading", inputs=[
            link("source-version", old), link("evidence", check), link("replacement-reading", new)])
    receipt = correct()
    notice = receipt["local_record"]
    assert len(receipt["affected_claims"]) == 16 and receipt["queued_claims"] == 1
    assert set(study.inspect(notice, "live_impact")["affected_claims"]) == set(claims)
    assert study.call("research_status")["chat_pending_reviews"] == 1
    assert study.call("retry_research_delivery")["chat_pending_reviews"] == 0
    for threshold, claim in enumerate(claims, 1):
        current = study.inspect(claim)["review"]
        assert current["notices"] == [notice] and current["reading"] == new
        assert current["assessment"]["standing"] == ("supported" if 5 > threshold else "refuted")
        assert cli(study.lab, "replay", current["assessment"]["receipt"], "--require-match")["matches"]
    assert correct()["queued_claims"] == 0 and study.call("research_status")["chat_pending_reviews"] == 0


if __name__ == "__main__":
    for scenario in (external_correction, corrected_justification, external_intermediate, evaluated_findings, deferred_claims):
        with tempfile.TemporaryDirectory() as tmp:
            scenario(Path(tmp))
        print("PASS:", scenario.__name__)
