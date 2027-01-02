"""Study authoring must produce ordinary, replayable Protocol evidence across conversations."""

import copy
import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from integration import instrument_cli
from integration import inventory
from native_lab import Lab, link


def pulse_example(lab, *, series=False):
    options = {} if series else {"definition": "records"}
    rows = b"A,10,14\nB,10,13\n" if series else b"A,10,14\n"
    (lab.workspace / "run.csv").write_bytes(b"pulse,start_ms,end_ms\n" + rows)
    return lab.tool("inspect_research", view="study", **options)


def author(root):
    lab = Lab(root, scope="timing")
    outsider = lab.put("question", {"title": "Unrelated project draft"})
    before = lab.cli("status")["archive"]["full_snapshot"]
    guide = pulse_example(lab)
    assert lab.tool("inspect_research", view="study", definition="records", project_only=True) == guide
    assert guide["archive_access"]
    example = guide["example"]
    study = example["study"]
    saved = lab.tool("capture_research", **example)
    assert saved["complete"] and saved["head"] and saved["policy"], saved
    assert saved["ids"].keys() == study["files"].keys() | study["definitions"].keys() | study["records"].keys()
    ids = saved["ids"]
    head = saved["head"]
    assert lab.cli("status")["archive"]["full_snapshot"] == before
    assert outsider not in inventory(lab.path, head)["ids"]
    assert saved["inventory"] == "selected"
    check, = saved["assessments"]
    assert check["matches"] and check["result"] == "supported", check
    assert check["target"] == ids["claim"] and not check["open_tasks"]
    assert saved["computations"][0]["value"]["value"] == [4, 1]
    direct = lab.report("replay", check["receipt"], "--head", head)
    assert direct["matches"] and direct["replayed"]["result"] == "supported"
    calc = direct["replayed"]["branches"][0]["calculation"]
    assert {ids[k] for k in study["definitions"]} <= set(calc["definitions"])
    assert [ids["start"], ids["raw"]] in calc["sources"]
    assert [ids["end"], ids["raw"]] in calc["sources"]
    assert lab.cli("show", head, ids["rule"])["fields"]["definition"] == study["definitions"]["rule"]["definition"]
    assert all(lab.cli("show", head, ids[k])["scope"] == lab.scope for k in study["records"])
    assert lab.cli("show", head, ids["end"])["fields"] == {"value": [14, 1]}
    assert saved["files"]["raw"]["file"] == "run.csv"

    lab.start("different-conversation")
    hit = lab.tool("lookup_research", topic=study["definitions"]["rule"]["title"])["hits"][0]
    assert hit["record_id"] == ids["rule"] and hit["head"] == head
    method = lab.tool("inspect_research", view="study", record_id=ids["rule"], head=head)
    assert set(method["use"].values()) == {ids[k] for k in study["definitions"]}, method
    assert not method["limited"] and not method["notices"]
    assert method["same_study_assessments"][0]["reported_standing"] == "supported"
    assert all(row["inputs"] for row in method["definitions"].values())
    assert lab.assess("replay", record_id=check["receipt"], head=head)["matches"]
    prior = lab.tool("record_finding", title="Duration of pulse A", question="Above 3 ms?",
                     method="Applied the local rule.", observation="4 ms.", sources=["run.csv"],
                     summary="It exceeded 3 ms.", limits="One pulse.", outcome="supported",
                     artifacts=["run.csv"], references=[ids["rule"], check["receipt"]])
    assert prior["local_record"] and not prior["pending_local"]
    assert prior["recording_coverage"]["definition_citations"] == [ids["rule"]]
    assert "receipt_dependencies" not in prior["recording_coverage"]
    hit, = lab.tool("lookup_research", topic=prior["local_record"])["hits"]
    assert set(hit["references"]) == {ids["rule"], check["receipt"]}
    cited, = hit["cited_assessments"]
    assert cited["record_id"] == check["receipt"] and cited["reported_standing"] == "supported"
    assert hit["evaluation_by"] == "author"
    wrong = dict(title="Opposite author judgment", question="Above 3 ms?", method="Read the report.",
                 observation="4 ms.", sources=["run.csv"], summary="It was not above 3 ms.",
                 limits="One pulse.", outcome="refuted", assessment=check["receipt"])
    conflict = lab.tool("record_finding", **wrong)
    assert conflict["local_record"] and conflict["assessment"]["conflict"]
    lab.start("independent-check")
    contrary, = lab.tool("lookup_research", topic=conflict["local_record"])["hits"]
    assert "summary" not in contrary and contrary["inspect_before_reuse"]
    assert contrary["review"]["conflicting_assessment"] == check["receipt"]
    historical, = lab.tool("lookup_research", head=conflict["evidence_head"], query=conflict["local_record"])["hits"]
    assert historical["review"]["conflicting_assessment"] == check["receipt"]
    prior = lab.tool("inspect_research", view="summary", head=conflict["evidence_head"],
                     record_id=conflict["local_record"])
    assert prior["review"]["conflicting_assessment"] == check["receipt"]
    assert lab.tool("record_finding", **dict(wrong, assessment=ids["claim"]), error=True)
    return lab, study, saved


def transfer(root):
    lab, study, saved = author(root)
    (lab.workspace / "run.csv").write_bytes(b"pulse,start_ms,end_ms\nB,10,13\n")
    study.update(subject="Pulse B", use={k: saved["ids"][k] for k in study.pop("definitions")})
    study.pop("responsible")
    study["records"]["end"]["fields"]["value"] = [13, 1]
    result = lab.capture("study", study=study)
    assert result["complete"] and result["ids"]["raw"] != saved["ids"]["raw"]
    check, = result["assessments"]
    assert check["result"] == "refuted" and check["matches"]
    assert result["computations"][0]["value"]["value"] == [3, 1]
    assert result["head"] != saved["head"]
    assert result["policy"] == saved["policy"]
    # Omit an explicit grant. The helper must never fill it in from discovered methods.
    study.pop("compute")
    study["policy"]["definitions"].remove("duration")
    partial = lab.capture("study", study=study)
    incomplete, = partial["assessments"]
    assert incomplete["result"] == "unresolved" and incomplete["matches"] and incomplete["open_tasks"]
    assert partial["policy"] != result["policy"]
    lab.start("readback")
    for run in (saved, result, partial):
        row, = run["assessments"]
        assert lab.assess("replay", head=run["head"], record_id=row["receipt"])["matches"]
    notice = lab.put("notice", {"reason": "The original counter wrapped."}, [link("target", saved["ids"]["duration"])])
    current = lab.snapshot()
    inspected = lab.tool("inspect_research", view="study", head=current, record_id=saved["ids"]["rule"])
    assert notice in inspected["notices"]
    # Selected inventories contain the inputs, but may predate or omit a notice
    # at the working tip. Check dependencies even when only the receipt is cited.
    study["policy"]["definitions"].append("duration")
    study["subject"] = "New application after correction"
    rerun = lab.capture("study", study=study)
    check, = rerun["assessments"]
    assert check["matches"] and check["result"] == "refuted"
    assert rerun["review"]["notices"] == [notice]
    saved_finding = lab.tool("record_finding", title="Duration of pulse B", question="Above 3 ms?",
                             method="Local rule.", observation="3 ms.", sources=["run.csv"],
                             summary="At the boundary.", limits="One pulse.", outcome="refuted",
                             assessment=check["receipt"])
    assert not saved_finding["assessment"]["conflict"]
    assert saved_finding["assessment"]["review"]["notices"] == [notice]
    lab.start("later-reader")
    cited, = lab.tool("lookup_research", topic=saved_finding["local_record"])["hits"]
    assert cited["review"]["notices"] == [notice] and "summary" not in cited
    assert cited["inspect_before_reuse"] and "outcome" not in cited
    # A historical read at the original study remains unchanged.
    prior = lab.tool("inspect_research", view="study", head=saved["head"], record_id=saved["ids"]["rule"])
    assert prior["notices"] == []


def typed_computation_handoff(root):
    lab = Lab(root, scope="timing")
    example = pulse_example(lab)["example"]
    study = example["study"]
    study["definitions"]["seconds"] = {
        "title": "Pulse seconds",
        "definition": {"type": "unit", "symbol": "s", "factor": [1000, 1]},
        "inputs": [["quantity", "elapsed"]],
    }
    study["policy"]["definitions"].append("seconds")
    requested = {"record_id": "value", "unit": "seconds"}
    # A bad name is rejected before recording any part of the study.
    before = lab.cli("status")
    study["compute"] = [{**requested, "unit": "unknown"}]
    assert "Unknown study input" in lab.tool("capture_research", **example, error=True)
    assert lab.cli("status") == before

    study["compute"] = ["value", requested]
    run = lab.tool("capture_research", **example)
    assert run["complete"], run
    ids = run["ids"]
    plain, converted = run["computations"]
    assert plain["record_id"] == converted["record_id"] == ids["value"]
    assert plain["value"]["value"] == [4, 1]
    assert converted["value"]["value"] == [1, 250] and converted["value"]["unit"] == ids["seconds"]
    references = [{"record_id": ids["value"], "relation": "typed computation"},
                  {"record_id": ids["seconds"], "relation": "reporting unit"}]
    assert run["finding"] == {"references": references}
    lab.start("later-author")
    prior = lab.tool("lookup_research", topic="Pulse duration")["hits"][0]
    assert prior["record_id"] == ids["duration"]
    method = lab.tool("inspect_research", view="study", record_id=prior["record_id"], head=prior["head"])
    assert ids["duration"] in method["use"].values()
    value = lab.tool("assess_research", operation="compute", head=converted["head"], policy=run["policy"],
                     record_id=converted["record_id"], unit=ids["seconds"])
    assert value["value"] == converted["value"]
    finding = lab.tool("record_finding", title="Pulse A in seconds", question="How long was pulse A?",
                       method="Applied the recorded pulse duration method.", observation="1/250 s.",
                       sources=["Original run.csv", "Fixture timing log"], summary="Pulse A lasted 0.004 s.",
                       limits="One pulse. Monetary cost unavailable.", **run["finding"],
                       costs={"scope": "One observation", "source_index": 2, "attempts": 1})
    assert finding["local_record"] and not finding["pending_local"]
    persisted = lab.tool("inspect_research", view="record", record_id=finding["local_record"])
    assert persisted["fields"]["reference_heads"] == {item["record_id"]: run["head"] for item in references}
    links = lab.cli("show", run["head"], ids["value"])["inputs"]
    assert {(edge["role"], edge["target"]) for edge in links} == {
        ("method", ids["duration"]), ("input", ids["start"]), ("input", ids["end"])}
    original = lab.tool("inspect_research", view="artifact", head=run["head"], record_id=ids["raw"])
    assert original["content"].encode() == (lab.workspace / "run.csv").read_bytes()
    evidence = lab.tool("inspect_research", view="evidence", record_id=finding["local_record"])
    costs = evidence["findings"][0]["evidence"]["reported_costs"]
    assert costs["attempts"] == 1 and costs["usd_micros"] is None

    # Reuse the recorded definitions directly, including the selected output unit.
    definitions = study.pop("definitions")
    study["use"] = {name: ids[name] for name in definitions}
    study.pop("responsible")
    study["compute"] = [requested]
    (lab.workspace / "run.csv").write_bytes(b"pulse,start_ms,end_ms\nA,10,15\n")
    study["records"]["end"]["fields"]["value"] = [15, 1]
    reused = lab.tool("capture_research", **example)
    assert reused["complete"] and reused["ids"]["duration"] == ids["duration"]
    assert reused["computations"][0]["value"]["value"] == [1, 200]
    assert reused["computations"][0]["value"]["unit"] == ids["seconds"]

    study["use"].pop("duration")
    study["responsible"] = "Timing group"
    study["definitions"] = {"duration": {
        "title": "Pulse duration, revised", "version": "2",
        "definition": definitions["duration"]["definition"],
        "inputs": [["parameter", "elapsed", "start"], ["parameter", "elapsed", "end"],
                   ["result-type", "elapsed"], ["previous-version", ids["duration"]]],
    }}
    revised = lab.tool("capture_research", **example)
    assert revised["complete"] and revised["ids"]["duration"] != ids["duration"]
    definition = lab.cli("show", revised["head"], revised["ids"]["duration"])
    assert definition["fields"]["version"] == "2"
    assert any(edge["role"] == "previous-version" and edge["target"] == ids["duration"]
               for edge in definition["inputs"])
    assert revised["computations"][0]["value"] == reused["computations"][0]["value"]

    # Unit selection does not grant use of the unit.
    study["policy"]["definitions"].remove("seconds")
    rejected = lab.tool("capture_research", **example)
    assert not rejected["complete"] and rejected["step"] == "compute", rejected
    assert "finding" not in rejected and not rejected["computations"]

    # A full unit ID with an unchanged policy still carries notices from the current inventory.
    notice = lab.put("notice", {"reason": "The specified reporting unit is under review."},
                     [link("target", ids["seconds"])], subject="Unit review")
    lab.snapshot()
    study["policy"] = revised["policy"]
    study["use"].pop("seconds")
    study["compute"] = [{**requested, "unit": ids["seconds"]}]
    reviewed = lab.tool("capture_research", **example)
    assert reviewed["complete"] and reviewed["review"]["notices"] == [notice], reviewed


def two_questions(root):
    # A question view can omit the other question even with complete coverage.
    lab = Lab(root)
    sample = pulse_example(lab)["example"]
    records = sample["study"]["records"]
    records["other"] = {"kind": "question", "fields": {"title": "Was the clock monotonic?"}}
    records["claim"]["inputs"].append(["question", "other"])
    run = lab.tool("capture_research", **sample)
    check, = run["assessments"]
    assert check["matches"] and check["result"] == "supported"
    claim = lab.cli("show", run["head"], check["target"])
    questions = {edge["target"] for edge in claim["inputs"] if edge["role"] == "question"}
    assert questions == {run["ids"]["q"], run["ids"]["other"]}
    method = lab.tool("inspect_research", view="study", head=run["head"], record_id=run["ids"]["rule"])
    citation, = method["same_study_assessments"]
    assert citation == {"record_id": check["receipt"], "head": run["head"], "report_unavailable": True}, citation


def invalid(root):
    lab = Lab(root)
    original = pulse_example(lab)["example"]["study"]
    before = lab.cli("status")["archive"]
    for operation in (lambda s: s.pop("responsible"), lambda s: s.pop("policy"),
                      lambda s: s["assess"][0].update(target="missing"),
                      lambda s: s["definitions"]["time"]["definition"].update(type="unknown-type"),
                      lambda s: s["policy"].update(definitions=["missing"]),
                      lambda s: s.update(use={"raw": "1:0:" + "0"*64}),
                      lambda s: s["records"]["end"].update(inputs=[["unit", "end"]]),
                      lambda s: s["files"].update(bad="../config.json"),
                      lambda s: s.update(unrecognized=True)):
        study = copy.deepcopy(original)
        operation(study)
        assert lab.capture("study", study=study, error=True)
        assert before == lab.cli("status")["archive"]
    lab.options["archive_access"] = False
    lab.save()
    assert lab.capture("study", study=original, error=True)
    assert before == lab.cli("status")["archive"]
    assert not lab.tool("inspect_research", view="study")["archive_access"]


def series(root):
    lab = Lab(root)
    sample = pulse_example(lab, series=True)["example"]
    test = sample["study"]["test"]
    before = lab.cli("status")["archive"]
    for measurement in ({"cases": {}}, {"controls": {"A": test["cases"]["A"]}},
                        {"source": "control_source"}, {"controls": []},
                        {"controls": {str(i): test["cases"]["A"] for i in range(7)}}):
        trial = copy.deepcopy(sample)
        trial["study"]["test"].update(measurement)
        assert lab.tool("capture_research", **trial, error=True)
        assert before == lab.cli("status")["archive"]
    saved = lab.tool("capture_research", **sample)
    assert saved["complete"] and saved["inventory"] == "selected", saved
    raw = saved["ids"]["raw"]
    control = saved["ids"]["control_source"]
    assert raw != control
    body = lab.tool("inspect_research", view="artifact", record_id=control, head=saved["head"])
    assert body["payload_sha256_verified"] and json.loads(body["content"]) == {"synthetic_controls": test["controls"]}
    expected = {"A": "supported", "B": "refuted", "C": "unresolved"}
    assert {row["case"]: row["result"] for row in saved["assessments"]} == expected
    for row in saved["assessments"]:
        synthetic = row["case"] == "C"
        assert row.get("synthetic_control", False) is synthetic
        if synthetic:
            assert "unmet_prerequisite" in {task["key"]["code"] for task in row["open_tasks"]}
        proof = lab.assess("replay", record_id=row["receipt"], head=saved["head"])
        assert row["matches"] and proof["matches"] and proof["replayed"]["result"] == row["result"]
        replay = lab.report("replay", row["receipt"], "--head", saved["head"])
        arg, = replay["assessment_scope"]["selected_arguments"]
        document = lab.cli("show", saved["head"], arg)
        occurrences = [e["target"] for e in document["inputs"] if e["role"] == "input"]
        assert len(occurrences) == 2
        for rid in occurrences:
            reading = lab.cli("show", saved["head"], rid)
            assert ("synthetic control" in reading["subject"]) is synthetic
            source, = [e["target"] for e in reading["inputs"] if e["role"] == "source-input"]
            assert source == (control if synthetic else raw)
    test.pop("controls")
    test["cases"]["C"] = {"start": [23, 1]}
    assert lab.tool("capture_research", **sample, error=True)


def structured_input(root):
    """A new record shape and prerequisite need no changes in the adapter."""
    lab = Lab(root)
    sample = lab.tool("inspect_research", view="study")["example"]
    study = sample["study"]
    defs = study["definitions"]
    defs["flag"] = {"title": "Timing status", "definition": {"type": "datatype",
                    "constructors": {"locked": [], "lost": []}}}
    defs["pair"] = {"title": "Timing window", "definition": {"type": "structure"},
                    "inputs": [["field-type", "elapsed", "start"], ["field-type", "elapsed", "end"],
                               ["field-type", "flag", "clock"]]}
    defs["usable"] = {"title": "Clock locked", "inputs": [["parameter", "flag", "clock"]],
                      "definition": {"type": "evaluator", "parameters": ["clock"], "cases": [
                          {"when": [["locked"]], "then": True}, {"when": [["lost"]], "then": False}]}}
    defs["rule"] = {"title": "Long pulse with locked clock",
                    "inputs": [["parameter", "pair", "run"], ["function", "usable", "2"],
                               ["function", "duration", "5"], ["unit", "ms", "6"]],
                    "definition": {"type": "rule", "parameters": ["run"], "requires": [2], "steps": [
                        {"op": "input", "name": "run"}, {"op": "field", "record": 0, "name": "clock"},
                        {"op": "call", "args": [1]}, {"op": "field", "record": 0, "name": "start"},
                        {"op": "field", "record": 0, "name": "end"}, {"op": "call", "args": [3, 4]},
                        {"op": "constant", "value": [3, 1]}, {"op": "greater", "left": 5, "right": 6}]}}
    study["policy"]["definitions"] = list(defs)
    cases = {name: {"run": {"start": [10, 1], "end": [end, 1], "clock": [flag]}} for name, end, flag in (
        ("pass", 14, "locked"), ("boundary", 13, "locked"), ("excluded", 14, "lost"),
        ("unknown", 14, "drifting"), ("missing", 14, "locked"))}
    del cases["missing"]["run"]["end"]
    (lab.workspace / "pulses.json").write_text(json.dumps(cases))
    study["files"]["raw"] = "pulses.json"
    study["test"].pop("controls")
    study["test"].update(inputs={"run": ["type", "pair"]}, cases=cases)
    run = lab.tool("capture_research", **sample)
    assert run["complete"] and len(run["assessments"]) == len(cases)
    lab.start("later")
    for row in run["assessments"]:
        expected = {"pass": "supported", "boundary": "refuted"}.get(row["case"], "unresolved")
        assert row["matches"] and row["result"] == expected, row
        replay = lab.assess("replay", head=run["head"], record_id=row["receipt"])
        assert replay["matches"] and replay["replayed"]["result"] == expected
        if expected == "unresolved":
            assert row["open_tasks"]
        else:
            calculated = replay["replayed"]["branches"][0]["calculation"]
            assert set(calculated["definitions"]) == {run["ids"][key] for key in defs}
            assert calculated["sources"][0][1] == run["ids"]["raw"]


def interrupted(root):
    lab = Lab(root)
    sample = pulse_example(lab, series=True)["example"]
    blocked = instrument_cli(root / "busy.py", "import sys\nif 'replay' in sys.argv:\n    sys.exit(1)\n")
    lab.save(executable=blocked)
    partial = lab.tool("capture_research", **sample)
    assert not partial["complete"] and partial["step"] == "replay" and partial["failure"]
    assert "finding" not in partial
    first, = partial["assessments"]
    assert "matches" not in first
    lab.save()
    lab.start("later")
    rule = partial["ids"]["rule"]
    hit, = lab.tool("lookup_research", topic=rule)["hits"]
    assert hit["inspect_before_reuse"] and hit["head"] == partial["head"]
    inspection = lab.tool("inspect_research", view="study", head=hit["head"], record_id=rule)
    assert not inspection["same_study_assessments"]
    recovered = lab.tool("capture_research", detail="full", **sample)
    assert recovered["complete"] and recovered["ids"] == partial["ids"]
    assert first["receipt"] == recovered["assessments"][0]["receipt"]
    assert all(row["matches"] for row in recovered["assessments"])
    hit, = lab.tool("lookup_research", topic=rule)["hits"]
    assert hit["head"] == recovered["head"]


def interrupted_turn(root):
    lab = Lab(root)
    sample = pulse_example(lab)["example"]
    # Another connection must be able to advance the turn during a deposit.
    # The first receipt survives. The old turn may not enqueue the next input.
    lab.save(instrument_cli(root / "advance.py",
        "import os, sqlite3, sys\n"
        "if 'blob' in sys.argv:\n"
        "    with sqlite3.connect(os.environ['NAOME_CODEX_STATE'], timeout=0) as db:\n"
        "        db.execute(\"UPDATE conversation SET active_turn='later'\")\n"))
    assert "active turn changed" in lab.tool("capture_research", error=True, **sample)
    with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
        (first,), = db.execute("SELECT record FROM entry")
        assert first and not db.execute("SELECT 1 FROM queued_payload").fetchone()
    lab.save()
    lab.start("resumed")
    recovered = lab.tool("capture_research", **sample)
    assert recovered["complete"] and first in recovered["ids"].values()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        for scenario in (transfer, typed_computation_handoff, two_questions, invalid, series, structured_input,
                         interrupted, interrupted_turn):
            scenario(Path(temp) / scenario.__name__)
    print("PASS: named definitions, linked bytes, authentic assessments, explicit grants, transfer and replay")
