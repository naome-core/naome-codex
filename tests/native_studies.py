"""End-to-end Protocol planning, signed observation and controlled study examples."""

import json
import tempfile
from pathlib import Path

from native_lab import Lab, link

# A test-only WASM module. It exports two memory pages, nao_alloc -> 65536
# and nao_eval -> (offset=0, length=95), pointing at these two alternatives.
# No compiler, network access or model is required by the integration tests.
PLANS = b'[{"action_type":"sample","costs":{"samples":2}},{"action_type":"repeat","costs":{"samples":1}}]'
GENERATOR = ("0061736d01000000010c0260017f017f60027f7f017e03030200010503010002072103066d656d6f72790200"
             "096e616f5f616c6c6f630000086e616f5f6576616c00010a0e020600418080040b050042df000b0b65010041000b5f"
             + PLANS.hex())


def proposals(root):
    lab = Lab(root)
    question = lab.put("question", {"objective": "Measure repeatability."}, subject="Is the device stable?")
    raw = lab.define({"type": "bytes"})
    generator = lab.define({"type": "wasm", "abi": "nao-wasm/1", "parameters": ["question"], "module": GENERATOR},
                           [link("parameter", raw, "question"), link("result-type", raw)])
    unapproved = lab.policy()
    policy = lab.policy(wasm=[[generator, {"fuel": 100000, "pages": 2}]])
    head = lab.snapshot()
    request = {"question": question, "generator": generator, "limit": 2, "budget": 1000}
    assert lab.tool("propose_research", head=head, policy=unapproved, request=request, error=True)
    assert lab.tool("propose_research", head=head, policy=policy, request={**request, "limit": 1}, error=True)
    proposed = lab.tool("propose_research", head=head, policy=policy, request=request)
    assert proposed == lab.tool("propose_research", head=head, policy=policy, request=request)
    assert len(proposed["proposals"]) == 2
    selected = proposed["proposals"][1]
    alternatives = lab.tool("propose_research", head=head, policy=policy, request=request, seal=True)
    assert alternatives["proposals"] == proposed["proposals"] and alternatives["generation"] == proposed["generation"]
    assert set(alternatives["plans"]) == set(proposed["proposals"])
    for ref, doc in alternatives["plans"].items():
        assert doc == lab.cli("show", alternatives["head"], ref)
        assert link("generated-by", proposed["generation"]) in doc["inputs"]
    prior = lab.cli("status")
    assert lab.tool("propose_research", head=head, policy=policy, request={**request, "limit": 9}, seal=True, error=True)
    assert lab.cli("status") == prior
    sealed = lab.seal()
    item = lab.tool("inspect_research", view="record", record_id=selected, head=sealed)
    assert item["fields"]["action_type"] == "repeat" and item["fields"]["costs"] == {"samples": 1}
    assert link("generated-by", proposed["generation"]) in item["inputs"]
    lab.start("independent-turn")
    assert lab.tool("resume_research", question=question, plan=selected, head=head, error=True)
    continued = lab.tool("resume_research", question=question, plan=selected, head=sealed, include_workflow=True)
    assert continued["workflow"]["head"] == sealed and continued["plan"] == selected
    chosen, = [r for r in continued["workflow"]["codex_workflow"]["records"] if r["record_id"] == selected]
    assert chosen["action_type"] == "repeat" and chosen["costs"] == {"samples": 1}
    observed = lab.capture("observation", title="Repeated observation", summary="Instrument unchanged.",
                           sources=["Synthetic fixture"])["local_record"]
    assert {e["target"] for e in lab.cli("show", lab.seal(), observed)["inputs"]} == {selected, question}


def verify_execution(root):
    lab = Lab(root)
    author = lab.signer("author", "procedure")
    operator = lab.signer("operator", "readback")
    question = lab.put("question", {"title": "How many observations are above six?"})
    samples = [9, 0, 9, 0, 8, 7]
    data = lab.blob(json.dumps(samples))
    program = lab.blob("count above threshold")
    tool = lab.put("profile", {"version": "2"}, [link("artifact", program)])
    prior_tool = lab.put("profile", {"version": "1"}, [link("artifact", lab.blob("count above seven"))])
    environment = lab.blob(json.dumps({"instrument": {"record": tool}, "lab": "synthetic"}))
    plan = lab.put("plan", {"parameters": {"threshold": 6}, "worker": operator,
                            "valid": [10, 20], "limits": {"cycles": 5}}, [
        link("question", question), link("program", program),
        link("environment", environment), link("input", data, "samples")])
    signature = lab.sign(lab.snapshot(), plan, "author")
    policy = lab.policy(procedures=[plan], procedure_keys=[author], readback_keys=[operator],
                        require_execution=True, require_source_bytes=True)
    count = sum(x > 6 for x in samples)

    def report(cost):
        observation = lab.put("occurrence", {"execution": "observed", "time": 12, "spent": {"cycles": cost}}, [
            link("plan", plan), link("procedure-signature", signature),
            link("outcome", lab.blob(str(count))), link("trace", lab.blob(f"Counted {count} observations."))])
        return lab.sign(lab.seal(), observation, "operator")

    valid, excess = report(4), report(6)
    before_claims = lab.seal()
    proof = lab.assess("verify_execution", head=before_claims, policy=policy, plan=plan, signature=valid)
    observed_output = proof["output"]

    def claim(tool_id, output):
        return lab.put("claim", {"summary": "Recorded fixture output"}, [
            link("references", tool_id, "tool-use"), link("evidence", valid, "execution"),
            link("references", output, "result")])

    correct = claim(tool, observed_output)
    outdated = claim(prior_tool, observed_output)
    misreported = claim(tool, data)
    head = lab.seal()
    proof = lab.assess("verify_execution", head=head, policy=policy, plan=plan, signature=valid)
    assert proof == lab.report("verify-execution", head, policy, plan, valid)
    assert proof["parameters"] == {"threshold": 6}
    assert lab.assess("verify_execution", head=head, policy=policy, plan=plan, signature=excess, error=True)

    def attribution(record):
        result = lab.assess("verify_execution", head=head, policy=policy, plan=plan, signature=valid,
                            attribution={"claim": record, "tool_link": {"role": "references", "qualifier": "tool-use"},
                                         "artifact_link": {"role": "artifact"},
                                         "signature_link": {"role": "evidence", "qualifier": "execution"},
                                         "output_link": {"role": "references", "qualifier": "result"},
                                         "environment_tool": ["instrument", "record"]})
        checked = result.pop("attribution")
        assert {k: v for k, v in result.items() if k != "cli"} == {k: v for k, v in proof.items() if k != "cli"}
        return checked

    assert attribution(correct) == {"state": "identity_match", "tool": tool, "signed_output_linked": True,
                                    "scientific_scope": "not_checked"}
    assert attribution(outdated) == {"state": "unverified", "reason": "claim_tool_link"}
    assert attribution(misreported) == {"state": "unverified", "reason": "claim_output_link"}


def formal_goal(root):
    """The same proof reaches its goal under one grant and remains open under another."""
    lab = Lab(root)
    state = lab.define({"type": "datatype", "constructors": {"start": [], "finish": []}})
    standing = lab.define({"type": "datatype", "constructors": {"supported": [], "unresolved": []}})

    def evaluator(schema, cases, returns=True):
        links = [link("parameter", schema, "x")]
        if returns:
            links.append(link("result-type", schema))
        return lab.define({"type": "evaluator", "parameters": ["x"], "cases": cases}, links)

    identity = [{"when": ["s"], "then": "s"}]
    copy = evaluator(state, identity)
    done = evaluator(state, [{"when": [["finish"]], "then": True}, {"when": ["_"], "then": False}], False)
    advance = evaluator(state, [{"when": [["start"]], "then": ["finish"]}])
    machine = lab.define({"type": "machine", "parameters": ["x"]}, [
        link("parameter", state, "x"), link("result-type", state), link("initialize", copy),
        link("halt", done), link("step", advance), link("output", copy)])
    question = lab.put("question", {"title": "Can the terminal state be reached?"})
    initial = lab.put("occurrence", {"value": ["start"]},
                      [link("type", state), link("source-input", lab.blob("start"))])
    claim = lab.put("claim", {"predicate": "derivable", "goal": ["finish"], "statement": "The terminal state is reachable."},
                    [link("question", question), link("goal-type", state)])
    argument = lab.put("argument", {"method": "defined-rule"}, [
        link("claim", claim), link("science-rule", machine), link("input", initial, "x")])
    summary = lab.put("derivation", {"facts": {"x": ["standing", "proof"]}}, [
        link("method", evaluator(standing, identity)), link("argument", argument, "proof")])
    policies = [lab.policy(arguments=[argument], machines=[[machine, limit]], synthesis=summary) for limit in (0, 1)]
    head = lab.snapshot()
    for policy, expected in zip(policies, ("unresolved", "supported")):
        query = {"target": claim, "arguments": [argument], "policy": policy, "budget": 2000}
        result = lab.assess("assess", head=head, request=query)
        receipt = result["receipt"]
        assert receipt["result"] == expected and receipt["synthesis"]["facts"]["x"] == expected
        if expected == "supported":
            assert receipt["branches"][0]["calculation"]["machines"][machine]["transitions"] == 1
        else:
            assert receipt["open_tasks"]
        replay = lab.assess("replay", record_id=result["id"])
        assert replay["matches"] and replay["replayed"] == receipt
    final = lab.seal()
    question_view = lab.tool("inspect_research", view="question", record_id=question, head=final)
    assert question_view == lab.report("question", question, "--head", final)
    row, = [item for item in question_view["records"] if item["id"] == claim]
    assert "finish" in row["text"] and row["authored_text"] == "The terminal state is reachable."


def comparison(root):
    lab = Lab(root)
    controller = lab.signer("witness", "trial-controller")
    dimension = lab.define({"type": "base_dimension"})
    time = lab.define({"type": "quantity"}, [link("dimension", dimension)])
    tick = lab.define({"type": "unit", "symbol": "ms", "factor": [1, 1]}, [link("quantity", time)])
    sequence = lab.define({"type": "sequence"}, [link("item-type", time)])
    plus = lab.define({"type": "method", "parameters": ["total", "item"], "steps": [
        {"op": "input", "name": "total"}, {"op": "input", "name": "item"}, {"op": "add", "left": 0, "right": 1}]},
        [link("parameter", time, k) for k in ("total", "item")] + [link("result-type", time)])
    arms = ["candidate", "baseline"]
    delta = lab.define({"type": "method", "parameters": arms, "steps": [
        {"op": "input", "name": "candidate"}, {"op": "input", "name": "baseline"},
        {"op": "constant", "value": [0, 1]}, {"op": "fold", "sequence": 0, "initial": 2},
        {"op": "fold", "sequence": 1, "initial": 2}, {"op": "subtract", "left": 4, "right": 3}]},
        [link("parameter", sequence, k) for k in arms] + [
            link("unit", tick, "2"), link("function", plus, "3"), link("function", plus, "4"), link("result-type", time)])
    tasks = [lab.put("question", {"measure": "latency"}, [link("sample", lab.blob(text))]) for text in ("a", "b")]
    held = lab.put("manifest", {}, [link("task", task) for task in tasks])
    owners = [lab.cli("keygen", root / (name + ".key")) for name in arms]
    methods = [lab.define({"type": "bytes"}, owner=owner) for owner in owners]

    def register(threshold):
        criterion = lab.define({"type": "rule", "parameters": ["x"], "steps": [
            {"op": "input", "name": "x"}, {"op": "constant", "value": [threshold, 1]},
            {"op": "greater", "left": 0, "right": 1}]}, [link("parameter", time, "x"), link("unit", tick, "1")])
        return lab.put("plan", {"rule": "defined-study", "comparison_budget": 1000, "independent_roles": ["sample"],
                                "design": "Paired latency comparison", "schedule": arms,
                                "limits": {k: {"runs": 2} for k in arms}, "use_range": "Synthetic tasks",
                                "reassess_when": "Workload changes"},
                       [link("arm", method, arm) for arm, method in zip(arms, methods)] + [
                           link("protected", held), link("comparison", delta), link("criterion", criterion)])

    loose, strict = register(1), register(4)
    sealed = lab.snapshot()
    policy = lab.policy()
    rows = [{"id": f"{i}-{arm}", "task": task, "arm": arm, "value": [n, 1], "costs": {"runs": 1}}
            for i, (task, pair) in enumerate(zip(tasks, [(1, 5), (6, 5)])) for arm, n in zip(arms, pair)]

    def witness(plan, exposures=0):
        observed = lab.put("occurrence", {"concealed_until_test": True, "previous_exposures": exposures,
                                          "observations": rows}, [link("plan", plan), link("sealed-head", sealed)])
        signed = lab.sign(lab.seal(), observed, "witness")
        return {"plan": plan, "sealed_head": sealed, "observation": observed, "signature": signed}

    first, second, exposed = witness(loose), witness(strict), witness(loose, exposures=1)
    head = lab.seal()

    def compare(request, key=controller, error=False):
        return lab.tool("compare_research", rule="defined-study", head=head, policy=policy,
                        controller_key=key, request=request, error=error, seal=True)

    assert compare(first, key=owners[0], error=True)
    assert "exposure" in compare(exposed, error=True)
    decisions = []
    for trial, passed in ((first, True), (second, False)):
        result = compare(trial)
        assert "decision" in result, result
        assert result["decision"] == lab.cli("show", result["head"], result["record_id"])
        outcome = result["decision"]["fields"]
        assert outcome["criterion_met"] is passed and outcome["calculation"]["value"]["value"] == [3, 1]
        assert outcome["registered"] == outcome["tested"] == 2 and outcome["observations"] == 4
        decisions.extend(result["finding"]["references"])
    finding = lab.tool("record_finding", title="Latency depends on the decision rule",
                       question="Do the paired savings qualify?", method="Compare two registered thresholds.",
                       observation="Savings of three ticks meet only the first criterion.",
                       sources=["Controlled timing fixture."], summary="The stricter test failed.",
                       limits="Two synthetic tasks.", references=decisions)
    lab.start("later-review")
    row = lab.tool("inspect_research", view="evidence", record_id=finding["local_record"])["findings"][0]
    reports = row["registered_comparisons"]
    assert {v["record_id"] for v in reports} == {d["record_id"] for d in decisions}
    assert {v["criterion_met"] for v in reports} == {True, False}
    assert all(v["rule"] == "defined-study" and v["tested"] == 2 and v["observations"] == 4 for v in reports)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp).resolve()
        proposals(base / "proposals")
        verify_execution(base / "execution")
        formal_goal(base / "formal")
        comparison(base / "comparison")
    print("PASS: admitted planning, authorized selection, signed execution and two registered comparison criteria.")
