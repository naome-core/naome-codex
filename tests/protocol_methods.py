"""Verify the independently built CLI through Codex MCP, including negative decisions."""

import copy
import tempfile
from pathlib import Path

from native_lab import Lab, link


def dimensions(lab):
    dimension = lab.define({"type": "base_dimension"})
    count = lab.define({"type": "quantity"}, [link("dimension", dimension)])
    unit = lab.define({"type": "unit", "symbol": "marks", "factor": [1, 1]}, [link("quantity", count)])
    return count, unit


def number(lab, unit, value):
    return lab.put("occurrence", {"value": [value, 1]},
                   [link("unit", unit), link("source-input", lab.blob(str(value)))])


def compare_readings(root):
    lab = Lab(root)
    runtime = lab.tool("inspect_research", view="capabilities")["protocol"]
    reports = runtime["science"]["comparison_rules"]
    assert "defined-study" in reports
    assert "evidence-comparison" in reports
    witness = lab.signer("source", "comparison-witness")
    controller = lab.signer("controller", "trial-controller")
    count, unit = dimensions(lab)
    metric = lab.define({"type": "method", "parameters": ["new", "prior"], "steps": [
        {"op": "input", "name": "new"}, {"op": "input", "name": "prior"},
        {"op": "subtract", "left": 0, "right": 1}]}, [
            link("parameter", count, "prior"), link("parameter", count, "new"), link("result-type", count)])
    criterion = lab.define({"type": "rule", "parameters": ["gain"], "steps": [
        {"op": "input", "name": "gain"}, {"op": "constant", "value": [0, 1]},
        {"op": "greater", "left": 0, "right": 1}]}, [link("parameter", count, "gain"), link("unit", unit, "1")])
    plan = lab.put("plan", {"rule": "evidence-comparison", "comparison_budget": 4096,
                            "design": {"source": "Two transcriptions of a register."}},
                   [link("comparison", metric), link("criterion", criterion)])
    prior, new = number(lab, unit, 3), number(lab, unit, 7)
    policy = lab.policy()
    sealed = lab.snapshot()

    def readings(a, b):
        observation = lab.put("occurrence", {}, [link("plan", plan), link("sealed-head", sealed),
                              link("input", a, "prior"), link("input", b, "new")])
        signature = lab.sign(lab.seal(), observation, "source")
        return {"plan": plan, "sealed_head": sealed, "observation": observation, "signature": signature}

    forward, reverse = readings(prior, new), readings(new, prior)
    head = lab.seal()
    base = dict(head=head, policy=policy, request=forward, controller_key=witness)
    before = lab.cli("status")
    assert "Select rule" in lab.tool("compare_research", error=True, **base)
    assert lab.tool("compare_research", rule="defined-study", error=True, **base)
    assert lab.tool("compare_research", rule="evidence-comparison", error=True,
                    **{**base, "controller_key": controller})
    assert lab.cli("status") == before
    compared = []
    for request, expected in [(forward, 4), (reverse, -4)]:
        result = lab.tool("compare_research", rule="evidence-comparison", **{**base, "request": request}, seal=True)
        assert result["rule"] == "evidence-comparison" and "No controlled exposure" in result["limits"]
        doc = lab.cli("show", result["head"], result["record_id"])
        assert doc == result["decision"]
        assert doc["fields"]["rule"] == result["rule"]
        assert doc["fields"]["calculation"]["value"]["value"] == [expected, 1]
        assert doc["fields"]["criterion_met"] is (expected > 0)
        assert {plan, policy, request["signature"], request["observation"]} <= {e["target"] for e in doc["inputs"]}
        assert result["finding"]["references"] == [{"record_id": result["record_id"], "relation": "evidence-comparison"}]
        compared.append(result["record_id"])
    # A user-authored record with the same field names is not a registered calculation.
    custom = lab.put("derivation", {"rule": "defined-study", "criterion_met": True})
    lab.snapshot()
    report = lab.tool("record_finding", title="Effect of reversing the readings", question="Does order matter?",
                      method="Compare the two readings in each order.", observation="Four marks and minus four marks.",
                      sources=["Register and its copy."], summary="Reversing the inputs changes the result.",
                      limits="Signed readings only.", references=[custom, *[
                          {"record_id": ref, "relation": name} for name, ref in zip(("forward", "reverse"), compared)]])
    lab.start("later-review")
    row = lab.tool("inspect_research", view="evidence", record_id=report["local_record"])["findings"][0]
    verified = {v["record_id"]: v for v in row["registered_comparisons"]}
    assert set(verified) == set(compared)
    for i, record in enumerate(compared):
        assert verified[record]["criterion_met"] is (i == 0)
        assert verified[record]["rule"] == "evidence-comparison" and "No controlled" in verified[record]["limits"]
        assert lab.cli("show", verified[record]["head"], record)["kind"] == "derivation"
    return True


def checker_contributions(root):
    lab = Lab(root)
    count, unit = dimensions(lab)
    echo = lab.define({"type": "method", "parameters": ["voice"], "steps": [{"op": "input", "name": "voice"}]},
                      [link("parameter", count, "voice"), link("result-type", count)])
    checker = lab.define({"type": "checker", "method": "displacement", "predicate": "entry",
                          "witnesses": {"voice": None}}, [link("method", echo)])
    target = lab.put("claim", {"predicate": "entry"}, [link("checker", checker)])
    witness = number(lab, unit, 3)
    argument = lab.put("argument", {"method": "displacement", "result": 3, "origin": "synthetic"},
                       [link("claim", target), link("checker", checker), link("witness", witness, "voice")])
    judgment = lab.put("derivation", {"facts": {"voice": ["value", "part"]}},
                       [link("method", echo), link("argument", argument, "part")])
    denied = lab.policy(judgment=judgment)
    assert lab.capture("policy", receiver="lab", definitions=[echo], permissions={"checkers": [checker]}, error=True)
    policy = lab.policy(checkers=[checker], judgment=judgment)
    head = lab.snapshot()
    for active in (denied, policy):
        request = {"target": target, "arguments": [argument], "policy": active, "budget": 4096}
        response = lab.assess("assess", head=head, request=request)
        receipt = response["receipt"]
        assert lab.assess("replay", record_id=response["id"])["matches"]
        if active == denied:
            assert receipt["open_tasks"] and receipt["judgment"]["status"] == "open"
        else:
            assert receipt["judgment"]["status"] == "issued"
            assert [3, 1] == receipt["judgment"]["calculation"]["value"]["value"]
            assert not receipt.get("result")
            assert not receipt["argument_evidence"][0].get("result")
        assert lab.cli("replay", response["id"], "--require-match")["replayed"] == receipt


def independent_equation(lab, ids, value):
    """Only the public equation is attested. No source was independently re-observed."""
    key = lab.signer("verification", "selected-fields")
    fields = {"method": "selected-fields", "values": {"marks": [3, 1]},
              "preserves": {"method": ids["literal"], "value": value}}
    public = lab.put("projection", fields)
    altered = lab.put("projection", {**fields, "values": {"marks": [6, 1]}})
    policy = lab.put("policy", {"keys": {"selected-fields": [key]}},
                     [link("admit-definition", ids[n]) for n in ("dimension", "count", "literal")],
                     scope="research-policy")
    horizon = lab.snapshot()
    signature, other = (lab.sign(horizon, r, "verification") for r in (public, altered))
    head = lab.seal()
    args = dict(head=head, record_id=public, signature=signature, policy=policy)
    checked = lab.assess("verify_disclosure", **args)
    assert checked == lab.report("science", "verify-disclosure", head, policy, public, signature)
    assert checked["value"] == value
    assert lab.assess("verify_disclosure", **args, budget=0, error=True)
    for sig in (signature, other):
        assert lab.assess("verify_disclosure", **dict(args, record_id=altered, signature=sig), error=True)


def alternatives(root):
    lab = Lab(root)
    guide = lab.tool("inspect_research", view="study", definition="methods")
    options = lab.tool("inspect_research", view="study", definition="checker")
    assert "defined-study" in guide["compare"]["rules"]
    assert "checker" in guide["definition_types"]
    example = options["example"]
    (lab.workspace / "tally.txt").write_text("|||\n")
    current = lab.cli("status")
    for choice in ({"checkers": ["unknown"]}, {"interpretations": [["pairs", "missing"]]},
                   {"interpretations": [["name"]]}, {"interpretations": ["ab"]},
                   {"judgment": "unknown"}, {"arguments": ["missing"]}, {"wasm": [["literal", {"fuel": 500, "pages": 2}]]}):
        invalid = copy.deepcopy(example)
        invalid["study"]["policy"]["permissions"] = choice
        assert lab.tool("capture_research", **invalid, error=True)
    assert current == lab.cli("status")
    denied = copy.deepcopy(example)
    del denied["study"]["policy"]["permissions"]["checkers"]
    unapproved = lab.tool("capture_research", **denied)
    assert unapproved["complete"] and unapproved["assessments"][0]["judgment"]["status"] == "open"

    experiment = lab.tool("capture_research", **example)
    assert experiment["complete"]
    ids = experiment["ids"]
    row, = experiment["assessments"]
    assert row["matches"] and not row.get("result")
    assert row["judgment"]["calculation"]["value"]["value"] == [3, 1]
    assert row["interpretations"]["pairs"]["calculation"]["value"]["value"] == [6, 1]
    assert any(task["key"]["code"] == "compare-interpretations" for task in row["open_tasks"])
    replay = lab.cli("replay", row["receipt"], "--require-match")["replayed"]
    assert not replay["argument_evidence"][0].get("result") and replay["interpretations"] == row["interpretations"]
    request = experiment["review_request"]
    assert request == {"horizon": experiment["head"], "policy": experiment["policy"], "cases": [{"receipt": row["receipt"]}]}
    rejection = lab.tool("review_research", request=request)["rows"][0]["rejection"]
    assert rejection["code"] == "origin_unverified"
    assert lab.tool("review_research", request={**request, "cases": [{"features": []}]}, error=True)
    lab.start("later-reader")
    hit, = lab.tool("lookup_research", topic="Transcribed tally")["science"]["methods"]
    assert hit["record_id"] == ids["checker"] and hit["definition_type"] == "checker" and hit["version"] == "1"
    selected = lab.tool("inspect_research", view="study", head=hit["head"], record_id=hit["record_id"])
    assert ids["literal"] in selected["use"].values()
    assert {"judgment", "interpretations"} <= set(selected["same_study_assessments"][0]["typed_outputs"])
    finding = lab.tool("record_finding", title="Tally remains ambiguous", question="Which count?",
                       method="Read as pairs and single marks.", observation="Two readings produce 3 and 6.",
                       sources=["Tally, line 1."], summary="Both readings survive.", limits="No key.",
                       references=[row["receipt"], {"record_id": ids["checker"], "relation": "applied"}])
    stored = lab.tool("inspect_research", view="evidence", record_id=finding["local_record"])["findings"][0]
    assert set(stored["reference_heads"]) == {row["receipt"], ids["checker"]}
    assert link("references", ids["checker"], "applied") in stored["inputs"]
    independent_equation(lab, ids, row["judgment"]["calculation"]["value"])


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        alternatives(root / "alternatives")
        compare_readings(root / "named")
        checker_contributions(root / "typed")
        print("Verified named evidence, signed input order, rule choice and non-voting checker output.")
