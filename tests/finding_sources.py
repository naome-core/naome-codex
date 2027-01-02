"""Follow qualitative alternatives, citations, shared materials and corrections in the evidence view."""

import hashlib
import json
import tempfile
from pathlib import Path

from integration import metadata, value
from native_lab import Lab


def scenario(root):
    lab = Lab(root, scope="catalogue")
    text = "Two copies of the same inscription. No date.\n"
    (lab.workspace / "leaf.txt").write_text(text, encoding="utf-8")
    fields = dict(title="An inscription without a date", question="When was this hand active?",
                  method="Compare letter forms with a dated local exemplar and seek contradictory readings.",
                  observation="The letterforms resemble one hand but an apparent second copy may be a tracing.",
                  sources=["Inscription inventory, entry 2"], artifacts=["leaf.txt"],
                  summary="Common authorship remains open.", outcome="inconclusive",
                  limits="The exemplars may be dependent.", next_check="Check material layers independently.")
    initial = lab.tool("record_finding", **fields)
    first = initial["local_record"]
    assert lab.tool("record_finding", **fields)["local_record"] == first
    lab.start("independent-reading")
    match, = lab.tool("lookup_research", topic="contradictory")["hits"]
    assert match["record_id"] == first and match["method"] == fields["method"]
    alternate = lab.tool("record_finding", **{**fields, "title": "The second leaf is a tracing",
                         "observation": "The damaged edge is reproduced exactly.",
                         "method": "Examine identical accidental defects before assigning a new witness.",
                         "summary": "The copies supply one observation of the damaged edge.",
                         "references": [{"record_id": first, "relation": "counterevidence"}]})
    second = alternate["local_record"]
    lab.start("question-reopened")
    def evidence(*args, **kwargs):
        return lab.tool("inspect_research", view="evidence", record_id=first, against=list(args), **kwargs)
    pair = evidence(second)
    a, b = pair["findings"]
    assert [a["record_id"], b["record_id"]] == [first, second]
    assert a["author_evaluation"]["outcome"] == "inconclusive"
    assert a["follow_ups"][0]["relation"] == "counterevidence"
    assert a["plan"]["summary"] == fields["method"] and a["evidence"]["summary"] == fields["observation"]
    assert b["inputs"] == [{"role": "references", "qualifier": "counterevidence", "target": first}]
    digest = hashlib.sha256((lab.workspace / "leaf.txt").read_bytes()).hexdigest()
    assert {"source_sha256": digest, "findings": sorted([first, second])} in pair["shared_inputs"]
    for invalid in ([first], [second, second], ["missing"], [a["question"]["record_id"]]):
        assert evidence(*invalid, error=True)
    assert evidence(second, head=initial["evidence_head"], error=True)
    correction = lab.capture("correction", title="Inventory number was transposed",
                             summary="The photograph shows entry 3.", sources=["Register"],
                             inputs=[{"role": "target", "target": first}])["local_record"]
    assert correction in evidence(second)["findings"][0]["review"]["notices"]
    assert correction not in json.dumps(evidence(head=initial["evidence_head"]))
    # The same archive is not permission to inspect a non-participating project.
    peer = root / "reader"
    peer.mkdir()
    config = json.loads(lab.config.read_text())
    config["projects"][lab.scope]["shared_research"] = True
    config["projects"]["reader"] = {"workspace": str(peer), "lab": str(lab.path), "shared_research": True}
    lab.config.write_text(json.dumps(config))
    def from_peer(**kwargs):
        return value(lab.env, "inspect_research", meta=metadata(peer, "reader"), view="evidence",
                     record_id=first, **kwargs)
    assert "evidence_head" not in from_peer()["findings"][0]
    assert from_peer(project_only=True, error=True)
    config["projects"][lab.scope]["automatic_research"] = False
    lab.config.write_text(json.dumps(config))
    assert from_peer(error=True)


def attribution(root):
    lab = Lab(root)
    original = lab.put("occurrence", {"summary": "First transcription."}, subject="Register")
    cited_at = lab.snapshot()
    sources = ["Register A, page 1", "Marginal note", "Errata sheet"]
    link = {"record_id": original, "relation": "transcription"}
    first = lab.tool("record_finding", stage="observation", title="Two readings", question="When?",
                     method="Compare the dates.", observation="Two different years.", sources=sources,
                     references=[link])
    reading = first["local_record"]
    lab.start("later")
    conclusion = lab.tool("record_finding", title="Uncertain date", continue_from=reading, summary="Still open.",
                          outcome="inconclusive", limits="One register.")["local_record"]
    method = lab.capture("method", title="Check dates", summary="Compare both dates.", sources=sources)
    for ref in (method["local_record"], reading, conclusion):
        short, = lab.tool("lookup_research", topic=ref)["hits"]
        assert short["source_reference"] == sources[0] and short["additional_source_count"] == 2
        full, = lab.tool("lookup_research", topic=ref, detail="full")["hits"]
        assert full["sources"] == sources and "source_reference" not in full
        if ref == conclusion:
            assert full["references"] == [] and full["evidence_references"] == [
                {"target": original, "qualifier": link["relation"]}]
    later = lab.snapshot()
    notice = lab.put("notice", {"reason": "The year was copied incorrectly."},
                     [{"role": "target", "target": original}], subject="Date correction")
    current = lab.snapshot()
    assert len({cited_at, later, current}) == 3
    for head, options in ((current, {}), (later, {"head": later})):
        pair = lab.tool("inspect_research", view="evidence", record_id=conclusion, against=[reading], **options)
        a, b = pair["findings"]
        assert not pair["truncated"] and "inputs" not in a
        assert pair["shared_inputs"] == [{"evidence": reading, "findings": sorted([reading, conclusion])}]
        assert a["author_evaluation"]["outcome"] == "inconclusive" and "author_evaluation" not in b
        for item in (a["evidence"], b):
            assert item["sources"] == sources
            assert item["inputs"] == [{"role": "references", "qualifier": link["relation"], "target": original}]
            assert item["reference_heads"] == {original: cited_at}
            assert item["checked_reference_heads"] == {original: head}
        if head == current:
            assert all(notice in r["review"]["notices"] for r in (a, b))
        else:
            assert notice not in json.dumps(pair)
    assert lab.cli("show", first["evidence_head"], reading)["fields"]["reference_heads"] == {original: cited_at}


def usage_and_revision(root):
    lab = Lab(root)
    costs = {"scope": "Two sessions including a retry", "source_index": 2, "attempts": 2, "wall_ms": 1800,
             "input_tokens": 40, "cached_input_tokens": 0, "output_tokens": 5, "total_tokens": 45}
    args = dict(title="East basin mass", stage="observation", question="What was the measured mass?",
                method="Read the register.", sources=["Register A", "Usage sheet"], observation="A mass of 2 g.")
    for bad in ({"source_index": 3}, {"wall_ms": -1}, {"unknown": 42}, {"input_tokens": True},
                {"cached_input_tokens": 41}, {"reasoning_output_tokens": 6}, {"total_tokens": 44},
                {"scope": ""}, {"attempts": 2**53}, {"not_applicable": ["wall_ms"]},
                {"not_applicable": ["tool_calls", "tool_calls"]}, {"not_applicable": ["other"]}):
        assert lab.tool("record_finding", **args, costs={**costs, **bad}, error=True)
    old = lab.tool("record_finding", **args, costs=costs, detail="full")
    assert old["local_record"] and not old["pending_local"]
    reading = old["local_record"]
    usage = old["reported_costs"]
    assert all(usage[k] == v for k, v in costs.items()) and usage["usd_micros"] is None
    assert usage["tool_calls"] is None and usage["reasoning_output_tokens"] is None
    assert lab.cli("show", old["evidence_head"], reading)["fields"]["reported_costs"] == usage
    compact = lab.tool("record_finding", **args, costs=costs)
    assert compact["local_record"] == reading
    coverage = compact["recording_coverage"]
    assert coverage["plan"] == old["records"]["plan"] and coverage["plan_basis"] == "authored_description"
    assert coverage["costs"] == {
        "source_index": 2, "reported": ["attempts", "wall_ms", "input_tokens", "cached_input_tokens",
                                       "output_tokens", "total_tokens"], "unknown_count": 3}
    assert "view=evidence" in coverage["next_action"]
    final = dict(title=args["title"], continue_from=reading, summary="Recorded mass 2 g.", limits="One entry.")
    assert lab.tool("record_finding", **final, costs=costs, error=True)
    signed_off = lab.tool("record_finding", **final, detail="full")
    first = signed_off["local_record"]
    assert signed_off["reported_costs"] == usage
    lab.start("correction")
    updated = lab.tool("record_finding", title="Revised mass", continue_from=first, relation="correction",
                       change="Entry corrected.", observation="Erratum lists 8 g.", sources=["Register B"],
                       summary="Recorded mass 8 g.", limits="One revised entry.")
    second = updated["local_record"]
    revised_coverage = updated["recording_coverage"]
    assert revised_coverage == {"plan": coverage["plan"], "plan_basis": "retained",
                                "costs": {"state": "not_reported"}}
    lab.start("reader")
    current = lab.snapshot()
    pair = lab.tool("inspect_research", view="evidence", record_id=first, against=[second], project_only=True)
    a, b = pair["findings"]
    assert a["evidence"]["reported_costs"] == usage and a["evidence"]["sources"][usage["source_index"] - 1] == "Usage sheet"
    assert b["evidence"]["reported_costs"] is None and a["summary"] != b["summary"]
    assert a["corrections"][0]["revision"] == second and a["corrections"][0]["original"] == first
    for extra in ({}, {"head": current}):
        short = lab.tool("inspect_research", record_id=first, **extra)
        assert short["inspect_before_reuse"] and not {"summary", "evaluation"} & short.keys()
        assert updated["correction"] in short["review"]["notices"]
        detail = lab.tool("inspect_research", view="record", record_id=first, **extra)
        assert detail["fields"]["summary"] == final["summary"]
    historical = lab.tool("inspect_research", record_id=first, head=signed_off["evidence_head"])
    assert historical["summary"] == final["summary"] and updated["correction"] not in json.dumps(historical)
    match, = lab.tool("lookup_research", query=first, head=current)["hits"]
    assert match["inspect_before_reuse"] and "snippet" not in match
    revised, = lab.tool("lookup_research", topic=second, project_only=True)["hits"]
    assert revised["corrects"] == [first]

    lab.start("usage-limits")
    unknown = lab.tool("record_finding", **args, costs={
        "scope": "One manual reading with no API usage", "source_index": 2, "wall_ms": None,
        "not_applicable": ["usd_micros"]})
    assert unknown["recording_coverage"]["costs"] == {
        "source_index": 2, "reported": [], "unknown_count": 8, "not_applicable": ["usd_micros"]}
    usage = lab.cli("show", unknown["evidence_head"], unknown["local_record"])["fields"]["reported_costs"]
    assert usage["wall_ms"] is None and usage["not_applicable"] == ["usd_micros"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        scenario(Path(folder))
        attribution(Path(folder) / "attribution")
        usage_and_revision(Path(folder) / "usage")
    print("PASS: alternative readings, explicit citations, shared evidence, notices, pins and scope restrictions.")
