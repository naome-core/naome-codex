"""Reproduce native research decisions across snapshots, policies, sessions and archives."""

import tempfile
from pathlib import Path

from native_lab import Lab, link
from protocol_methods import dimensions, number


def threshold(lab, quantity, unit, value):
    return lab.define({"type": "rule", "parameters": ["x"], "steps": [
        {"op": "input", "name": "x"}, {"op": "constant", "value": [value, 1]},
        {"op": "greater", "left": 0, "right": 1}]}, [link("parameter", quantity, "x"), link("unit", unit, "1")])


def decide(lab, head, policy, step, error=False, **options):
    return lab.tool("investigate_research", head=head, policy=policy, request=step, error=error,
                    **{"seal": True, **options})


def revisit(lab, head, policy, record, **args):
    return lab.tool("inspect_research", view="revisit", head=head, policy=policy, record_id=record, **args)


def scenario(root):
    lab = Lab(root / "sensor")
    denied = lab.policy()
    qty, unit = dimensions(lab)
    rule = threshold(lab, qty, unit, 5)
    policy = lab.policy()
    reading = number(lab, unit, 4)
    objective = "estimate drift"
    question = lab.put("question", {"objective": objective})
    actions = {"false": "repeat", "true": "measure independently"}
    plans = {k: lab.put("plan", {"objective": objective, "action": action}, [link("question", question)])
             for k, action in actions.items()}
    head = lab.snapshot()
    step = {"step": "choose", "question": question, "rule": rule, "inputs": {"x": reading},
            "alternatives": plans, "reason": "Recheck the metronome above a tolerance of five marks."}
    initial = lab.cli("status")
    assert decide(lab, head, denied, step, error=True)
    assert decide(lab, head, policy, step, budget=1, error=True)
    missing = decide(lab, head, policy, {**step, "inputs": {"x": "1:0:" + "0"*64}})
    assert missing["state"] == "need_evidence" and not missing["events"] and "head" not in missing, missing
    assert missing["cli"][0]["effect"] == "none" and missing["cli"][0]["status"] == "open"
    assert lab.cli("status") == initial
    first = decide(lab, head, policy, step)
    action, = first["events"]
    assert first["state"] == "await_report" and action["finding"]["plan"] == plans["false"]
    assert action["request"] == step and action["snapshot"] == head and action["policy"] == policy
    assert decide(lab, head, policy, step, seal=False)["events"] == first["events"]
    assert revisit(lab, first["head"], denied, action["id"], error=True)
    assert revisit(lab, first["head"], policy, action["id"])["events"] == [action]
    lab.start("fresh-reviewer")
    leads = lab.tool("lookup_research", topic="metronome", methods_only=True)
    assert action["id"] in {row["record_id"] for row in leads["hits"]}, leads
    assert decide(lab, first["head"], policy, {"step": "observe", "decision": action["id"],
                                               "observation": reading}, error=True)
    fresh = number(lab, unit, 9)
    observed = decide(lab, lab.seal(), policy, {"step": "observe", "decision": action["id"], "observation": fresh})
    assert observed["state"] == "continue" and len(observed["events"]) == 2
    assert observed["events"][-1]["finding"] == {"result": "reported", "observation": fresh}
    again = {**step, "previous": observed["events"][-1]["id"]}
    assert decide(lab, observed["head"], policy, again, error=True)
    next_step = decide(lab, observed["head"], policy, {**again, "inputs": {"x": fresh}})
    assert next_step["events"][-1]["finding"]["plan"] == plans["true"]
    assert next_step["events"][:2] == observed["events"]
    assert revisit(lab, first["head"], policy, action["id"])["events"] == [action]
    assert lab.exchange("extract", head=next_step["head"], file="trace.nao", full=True)["completed"]
    peer = Lab(root / "reader")
    peer.options.update(exchange_directory=str(lab.path / "exchange"))
    peer.approve_opaque(lab.path / "exchange" / "trace.nao")
    peer.save()
    assert peer.exchange("merge", sources=[dict(expected_head=next_step["head"], file="trace.nao")])["completed"]
    terminal = next_step["events"][-1]["id"]
    trace = revisit(peer, next_step["head"], policy, terminal)
    assert trace["events"] == next_step["events"]
    assert trace["events"] == peer.cli("science", "revisit", next_step["head"], policy, terminal)["events"]
    lab.options["archive_access"] = False
    lab.save()
    assert decide(lab, head, policy, step, error=True)
    assert revisit(lab, first["head"], policy, action["id"], error=True)


def strategy(root):
    lab = Lab(root)
    qty, unit = dimensions(lab)
    rules = [threshold(lab, qty, unit, n) for n in (10, 2)]
    observer = lab.signer("curator", "notice")
    approved = lab.policy()
    grants = lab.cli("show", lab.snapshot(), approved)
    policy = lab.put("policy", {**grants["fields"], "keys": {"notice": [observer]}},
                     grants["inputs"], scope=grants["scope"], subject=grants["subject"])
    mission = lab.put("question", {"objective": "Locate divergence"})
    def branch(goal, action, reads):
        q = lab.put("question", {"objective": goal})
        return lab.put("plan", {"objective": goal, "action": action, "limits": {"reads": reads, "samples": 1}},
                       [link("question", q)])
    probe = branch("Does drift occur at the boundary?", "seek counterexample", 1)
    retry = branch("Does a second instrument agree?", "request replication", 2)
    def revise(change=None, reads=3):
        data = {"version": "2" if change else "1", "frozen": False, "limits": {"reads": reads, "samples": 2}}
        links = [link("question", mission), link("alternative", probe, "false"), link("alternative", retry, "true"),
                 link("method", rules[int(bool(change))])]
        if change:
            data["revision_reason"] = "Divergence below ten warrants an independent reading."
            links.extend([link("previous-version", base), link("revision-evidence", change)])
        return lab.put("plan", data, links)
    base = revise()
    signal = number(lab, unit, 1)
    step = {"step": "strategize", "strategy": base, "inputs": {"x": signal}}
    first = decide(lab, lab.seal(), policy, step)
    selected, = first["events"]
    assert selected["finding"]["plan"] == probe and not selected["finding"]["exploratory"]
    fresh = number(lab, unit, 4)
    def observe(decision, outcome, reads, error=False):
        data = lab.put("occurrence", {"spent": {"reads": reads, "samples": 1}},
                       [link("decision", decision), link("source-input", outcome)])
        return decide(lab, lab.seal(), policy, {"step": "observe", "observation": data, "decision": decision},
                      error=error)
    assert observe(selected["id"], fresh, 2, error=True)
    history = observe(selected["id"], fresh, 1)
    prior = history["events"][-1]["id"]
    revised = {"step": "strategize", "strategy": revise(prior), "inputs": {"x": fresh}, "previous": prior}
    reset = {**revised, "strategy": revise(prior, reads=4)}
    head = lab.seal()
    assert decide(lab, head, policy, reset, error=True)
    assert decide(lab, head, policy, {**revised, "inputs": {"x": signal}}, error=True)
    lab.start("replication")
    decision = decide(lab, head, policy, revised)["events"][-1]
    result = decision["finding"]
    assert result["plan"] == retry and result["exploratory"] and result["available"]["reads"] == 2
    complete = observe(decision["id"], number(lab, unit, 2), 2)
    assert complete["state"] == "stopped" and len(complete["events"]) == 4
    notice = lab.put("notice", {"action": "withdraw", "reason": "Wrong scale."}, [link("target", fresh)])
    lab.sign(lab.seal(), notice, "curator")
    lab.start("correction")
    event = complete["events"][-1]["id"]
    corrected = revisit(lab, lab.seal(), policy, event)
    assert corrected["state"] == "reassess" and corrected["notices"] == [notice]
    assert revisit(lab, complete["head"], policy, event)["events"] == complete["events"]


def revision(root):
    lab = Lab(root)
    qty, unit = dimensions(lab)
    rule = threshold(lab, qty, unit, 5)
    rule_zero = threshold(lab, qty, unit, 0)
    method = lab.define({"type": "method", "parameters": ["x"], "steps": [{"op": "input", "name": "x"}]},
                        [link("parameter", qty, "x"), link("result-type", qty)])
    test = lab.put("plan", {"recalibrate": "above five marks", "use_range": "positive"},
                   [link("method", method), link("trigger", rule, "recalibrate"),
                    link("trigger", rule_zero, "use_range")])
    policy = lab.policy()
    x = number(lab, unit, 5)
    q = lab.put("question", {"objective": "measure drift", "temperature_constant": True})
    a = lab.put("plan", {"objective": "measure drift", "action": "repeat"}, [link("question", q)])
    b = lab.put("plan", {"objective": "measure drift", "action": "compare time series"}, [link("question", q)])
    first = decide(lab, lab.snapshot(), policy, {"step": "choose", "question": q, "rule": rule, "inputs": {"x": x},
                   "alternatives": {"false": a, "true": b}, "reason": "Look for drift over five marks."})
    choice = first["events"][0]["id"]
    y = number(lab, unit, 6)
    def replace(reason):
        return lab.put("question", {"objective": "separate thermal response", "revision_reason": reason},
                       [link("revised-from", q), link("revision-evidence", y)])
    missing = replace(" ")
    why = "The reference temperature changed."
    new = replace(why)
    head = lab.seal()
    bad = {"step": "revise", "previous": choice, "question": missing}
    assert decide(lab, head, policy, bad, error=True)
    revised = decide(lab, head, policy, {**bad, "question": new})
    assert revised["events"][0] == first["events"][0]
    result = revised["events"][1]["finding"]
    assert result["original"] == q and result["question"] == new and result["reason"] == why
    assert result["evidence"] == [y] and not result.get("at_basis")
    for reading, expected in ((x, False), (y, True)):
        request = {"step": "check", "plan": test, "trigger": "recalibrate", "inputs": {"x": reading}}
        found = decide(lab, head, policy, request, seal=False)["events"][0]["finding"]
        assert found["rule"] == rule and found["explanation"] == "above five marks"
        assert found["calculation"]["value"]["value"] is expected, found


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        scenario(root)
        strategy(root / "strategy")
        revision(root / "revision")
    print("PASS: native decisions, missing evidence, actual reports, revised selection, finite resources and reopening.")
