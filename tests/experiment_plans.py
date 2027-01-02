"""Behavioral checks at the MCP boundary, with independent Protocol readback."""
import json
import tempfile
from pathlib import Path

from integration import metadata, value
from native_lab import Lab, link


def design():
    return {
        "subject": "Alpine station signal gain",
        "responsible": "Field methods team",
        "files": {"procedure": "measure.py"},
        "rule": {"unit": "ticks", "parameters": ["start", "end"],
                 "steps": [{"op": "subtract", "left": 1, "right": 0},
                           {"op": "constant", "value": [3, 1]},
                           {"op": "constant", "value": [0, 1]},
                           {"op": "greater", "left": 4, "right": 0},
                           {"op": "not", "input": 5},
                           {"op": "greater", "left": 2, "right": 3}],
                 "requires": [6]},
        "plan": {"question": "Did gain exceed three ticks from a nonnegative start?",
                 "predicate": "gain-above-three", "budget": 4096},
    }


def run(plan, filename="output.csv"):
    return {"subject": "Alpine field batch", "files": {"raw": filename},
            "policy": {"receiver": "Local analysis", "definitions": ["dimension", "quantity", "unit", "rule"]},
            "test": {"plan": plan, "source": "raw", "table": {
                "key": "sample", "columns": {"start": "lo", "end": "hi"}}}}


def targets(doc, role):
    return [edge["target"] for edge in doc["inputs"] if edge["role"] == role]


def finding(**extra):
    return {"title": "Station A passed", "question": "Was its signal gain above three ticks?",
            "method": "Checked the distinction between strict gain and equality.",
            "observation": "A gained four ticks.", "summary": "A passed.", "outcome": "supported",
            "limits": "One observation.", "sources": ["Station report"], **extra}


def plan_and_import(root):
    lab = Lab(root)
    sentinel = lab.workspace / "ran"
    (lab.workspace / "measure.py").write_text("open('ran', 'w').close()")
    saved = lab.capture("study", study=design())
    assert saved["complete"] and saved["assessments"] == [] and "policy" not in saved, saved
    plan, rule = saved["ids"]["plan"], saved["ids"]["rule"]
    doc = lab.cli("show", saved["head"], plan)
    assert doc["kind"] == "plan" and targets(doc, "science-rule") == [rule]
    assert targets(doc, "source-input") == [saved["ids"]["procedure"]]
    lab.start("later-session")
    search = lab.tool("lookup_research", topic="alpine station")
    match = next(x for x in search["science"]["plans"] if x["record_id"] == plan)
    assert match["head"] == saved["head"] and match["inspect_before_reuse"]
    inspected = lab.tool("inspect_research", view="study", head=match["head"], record_id=plan)
    assert inspected["use"]["rule"] == rule and inspected["plan"]["budget"] == 4096
    assert inspected["run"]["test"]["plan"] == plan and not inspected["notices"]
    data = "sample,lo,hi\nA,0.10,4.10\nB,1,4\nC,-1,8\n"
    (lab.workspace / "output.csv").write_text(data, encoding="utf-8")
    experiment = run(plan)
    experiment["test"]["controls"] = {"positive": {"start": [0, 1], "end": [4, 1]}}
    result = lab.capture("study", study=experiment, detail="full")
    assert result["complete"] and result["ids"]["rule"] == rule and result["ids"]["plan"] == plan
    assert result["table"]["total"] == 3 and result["table"]["complete"]
    rows = result["assessments"]
    assert [r["result"] for r in rows] == ["supported", "refuted", "unresolved", "supported"], rows
    assert [r.get("synthetic_control", False) for r in rows] == [False, False, False, True]
    q = lab.cli("show", result["head"], result["ids"]["question"])
    assert targets(q, "plan") == [plan] and q["fields"]["table"]["columns"] == {"start": "lo", "end": "hi"}
    for index, row in enumerate(rows):
        replay = lab.report("replay", row["receipt"], "--head", result["head"])
        assert replay["matches"] and replay["replayed"]["result"] == row["result"]
        argument = lab.cli("show", result["head"], result["ids"][f"argument{index}"])
        reading, = [e["target"] for e in argument["inputs"] if e["role"] == "input" and e["qualifier"] == "start"]
        data_doc = lab.cli("show", result["head"], reading)
        source = result["ids"]["control_source" if index == 3 else "raw"]
        assert targets(data_doc, "source-input") == [source]
        if index == 0:
            assert data_doc["fields"]["value"] == [1, 10]
    assert not sentinel.exists()
    # Selecting a study is a citation, never an assertion that all rows agree.
    answer = lab.tool("record_finding", **finding(study_head=result["head"], assessment=rows[0]["receipt"]))
    assert answer["local_record"] and not answer["assessment"]["conflict"]
    assert answer["verification"]["reported_results"] == {"supported": 1, "refuted": 1, "unresolved": 1}
    assert "open cases" in answer["verification"]["next_action"]
    assert set(answer["references"]) == {plan, rule, *[r["receipt"] for r in rows[:3]]}
    recorded = answer["recording_coverage"]
    assert recorded["definition_citations"] == [rule] and set(recorded["receipt_dependencies"]) == {rule, plan}
    assert recorded["plan_basis"] == "authored_description" and recorded["plan"] != plan
    assert recorded["costs"] == {"state": "not_reported"} and "next_action" not in recorded
    persisted = lab.cli("show", answer["evidence_head"], answer["local_record"])
    assert persisted["fields"]["evaluation"]["assessment"] == rows[0]["receipt"]
    assert set(targets(persisted, "references")) == set(answer["references"])
    # Neither the alias nor the new question shares vocabulary with the method title.
    aliased = lab.tool("record_finding", **finding(study_head=result["head"], aliases=["Zephyr"]))
    lab.start("later-repeat")
    recalled = lab.tool("lookup_research", topic="Zephyr")["science"]
    assert recalled["plans"][0]["record_id"] == plan
    assert recalled["methods"][0]["record_id"] == rule
    assert recalled["plans"][0]["cited_by"] == aliased["local_record"]
    follow = lab.tool("record_finding", title="Zephyr repeat", continue_from=aliased["local_record"],
                      relation="replication", observation="Repeated result.", sources=["Independent repeat"],
                      summary="Same result.", limits="One repeat.", outcome="supported")
    assert follow["verification"]["plans"][0]["record_id"] == plan
    assert follow["references"] == [aliased["local_record"]]
    assert follow["recording_coverage"] == {
        "plan": aliased["recording_coverage"]["plan"], "plan_basis": "retained", "costs": {"state": "not_reported"}}
    assert lab.tool("record_finding", error=True, **finding(study_head=result["head"], assessment=rows[3]["receipt"]))
    notice = lab.put("notice", {"reason": "Calibration under review."}, [link("target", saved["ids"]["unit"])])
    lab.snapshot()
    lab.start("later-citation")
    repeated = lab.tool("record_finding", **finding(study_head=result["head"]))
    assert repeated["verification"]["reported_results"] == answer["verification"]["reported_results"]
    assert notice in repeated["verification"]["review"]["notices"], repeated
    assert "notices" in repeated["verification"]["next_action"]
    return lab, saved, result


def revision_chain(root):
    lab = Lab(root)
    spec = design()
    spec.pop("files")
    saved = lab.capture("study", study=spec)
    answer = lab.tool("record_finding", **finding(title="Alpine station signal gain"))
    assert answer["verification"]["state"] == "author_only"
    assert answer["verification"]["plans"][0]["record_id"] == saved["ids"]["plan"]
    assert answer["verification"]["methods"][0]["record_id"] == saved["ids"]["rule"]
    prior = answer["local_record"]
    lab.start("later-review")
    contrary = dict(title="Replication falls below threshold", continue_from=prior,
                    observation="A second instrument read two ticks.", sources=["Independent row"],
                    limits="Second instrument only.", outcome="refuted", relation="counterevidence",
                    summary="The new reading contradicts the original.")
    negative = lab.tool("record_finding", **contrary)
    assert negative["references"] == [prior] and "correction" not in negative
    before, = lab.tool("lookup_research", topic=prior)["hits"]
    assert before["outcome"] == "supported"
    assert before["follow_ups"][0]["relation"] == "counterevidence"
    revision = dict(contrary, title="Corrected reading for A", relation="correction",
                    observation="Raw input was transcribed with the wrong sign.", sources=["Original ledger"])
    assert lab.tool("record_finding", error=True, **revision)
    revision["change"] = "The transcription was corrected."
    corrected = lab.tool("record_finding", **revision)
    assert corrected["correction"] and not corrected["pending_local"], corrected
    again = lab.tool("record_finding", **revision)
    assert corrected["correction"] == again["correction"] and corrected["local_record"] == again["local_record"]
    notice = lab.cli("show", corrected["evidence_head"], corrected["correction"])
    assert notice["kind"] == "notice" and targets(notice, "target") == [prior]
    assert targets(notice, "evidence") == [corrected["local_record"]]
    original = lab.cli("show", answer["evidence_head"], prior)
    assert original["fields"]["evaluation"]["outcome"] == "supported"
    lab.start("later-reader")
    old, = lab.tool("lookup_research", topic=prior)["hits"]
    assert "summary" not in old and corrected["correction"] in old["review"]["notices"], old
    assert old["follow_ups"][0]["record_id"] == corrected["local_record"]
    assert old["follow_ups"][0]["relation"] == "correction"
    info, = old["corrections"]
    assert info["notice_head"] == corrected["evidence_head"] and info["notice"] == corrected["correction"]
    assert info["reason"] == revision["change"] and info["revision"] == corrected["local_record"]
    assert lab.cli("show", info["notice_head"], info["notice"]) == notice
    scoped = lab.tool("inspect_research", view="record", head=info["notice_head"],
                      record_id=info["notice"], project_only=True)
    assert scoped["kind"] == "notice" and scoped["fields"]["reason"] == revision["change"]
    revised, = lab.tool("lookup_research", topic=corrected["local_record"])["hits"]
    assert revised["outcome"] == "refuted" and revised["corrects"] == [prior], revised
    assert "plans" not in revised and "methods" not in revised
    history = lab.tool("inspect_research", view="related", head=answer["evidence_head"], record_id=prior)
    assert corrected["local_record"] not in json.dumps(history)
    related = lab.tool("inspect_research", view="related", record_id=prior)
    assert related["corrections"] == old["corrections"]


def revised_plan(root):
    lab = Lab(root)
    spec = design()
    spec.pop("files")
    initial = lab.capture("study", study=spec)
    earlier = initial["ids"]["plan"]
    competing = lab.capture("study", study={**spec, "subject": "Independent station check"})["ids"]["plan"]
    change = lab.tool("record_finding", **finding(title="Lower end of the range",
                      observation="The second station has a stricter acceptance limit.",
                      summary="A needs a separate criterion.", outcome="descriptive",
                      references=[{"record_id": earlier, "relation": "application"}]))
    lineage = {"revises": earlier, "compares": competing, "motivated_by": change["local_record"]}
    lab.start("adjust-criterion")
    proposal = design()
    proposal.pop("files")
    proposal["plan"].update(lineage)
    proposal["rule"]["steps"][1]["value"] = [5, 1]
    proposal["plan"].update(question="Did gain exceed five ticks?", predicate="gain-above-five")
    damaged = {**proposal, "plan": {**proposal["plan"], "revises": initial["ids"]["rule"]}}
    before = lab.cli("status")
    assert lab.capture("study", study=damaged, error=True)
    assert before == lab.cli("status")
    saved = lab.capture("study", study=proposal)
    assert saved["complete"] and saved["ids"]["rule"] != initial["ids"]["rule"]
    current = saved["ids"]["plan"]
    doc = lab.cli("show", saved["head"], current)
    assert set(targets(doc, "references")) == set(lineage.values())
    assert "revises" not in doc["fields"]["test"]
    assert not targets(lab.cli("show", initial["head"], earlier), "references")
    lab.start("replicate")
    report = lab.tool("lookup_research", topic="Alpine station signal gain")
    selected, = [item for item in report["science"]["plans"] if item["record_id"] == current]
    assert selected["lineage"] == lineage
    old, = lab.tool("lookup_research", topic=earlier)["science"]["plans"]
    assert old["revisions"][0]["record_id"] == current and old["revisions"][0]["inspect_before_reuse"]
    assert "revisions" not in selected
    inspect = lab.tool("inspect_research", view="study", head=selected["head"], record_id=current)
    assert inspect["lineage"] == lineage
    revision = inspect["revision"]
    assert revision == {"plan": {**inspect["plan"], "revises": current},
                        "subject": inspect["subject"], "use": inspect["use"]}
    assert "design" not in revision["plan"]
    assert "head" in lab.tool("inspect_research", view="study", record_id=current, error=True)
    before = lab.cli("status")
    assert "revision template" in lab.capture("study", study={**revision, "plan": {"revises": current}}, error=True)
    assert "Omit policy" in lab.capture("study", study={**revision, "policy": {}}, error=True)
    assert lab.cli("status") == before
    revision["plan"]["question"] = "Does the sheltered station also gain more than five ticks?"
    child = lab.capture("study", study=revision)
    assert child["complete"] and child["ids"]["rule"] == saved["ids"]["rule"]
    updated = lab.cli("show", child["head"], child["ids"]["plan"])
    assert targets(updated, "references") == [current] and "design" not in updated["fields"]
    assert not targets(updated, "source-input") and not child["assessments"]
    (lab.workspace / "output.csv").write_text("sample,lo,hi\nA,0,4\n")
    for version, expected in ((earlier, "supported"), (current, "refuted")):
        experiment = run(version)
        experiment["test"]["controls"] = {"backwards": {"start": [-1, 1], "end": [3, 1]}}
        observed = lab.capture("study", study=experiment)
        assert observed["complete"] and observed["assessments"][0]["result"] == expected
        assert all(row["matches"] for row in observed["assessments"])
        assert observed["review_request"]["cases"] == [{"receipt": observed["assessments"][0]["receipt"]}]
        report = lab.tool("review_research", request=observed["review_request"])
        assert len(report["rows"]) == 1 and report["rows"][0]["receipt"] == observed["assessments"][0]["receipt"]


def page_coverage(root):
    lab = Lab(root)
    spec = design()
    spec.pop("files")
    saved = lab.capture("study", study=spec)
    data = "sample,lo,hi\n" + "".join(f"S{i},1,{i}\n" for i in range(13))
    (lab.workspace / "output.csv").write_text(data)
    request = run(saved["ids"]["plan"])

    def page(start, count):
        request["test"]["table"].update(start=start, count=count)
        return lab.capture("study", study=request)

    first = page(0, 8)
    assert first["next_table"]["start"] == 8 and first["next_table"]["count"] == 5
    last = page(8, 5)
    assert "next_table" not in last and "Last page" in last["next_action"]
    heads = [first["head"], last["head"]]
    attempt = lab.tool("record_finding", **finding(title="Omitted series"))
    assert attempt["verification"]["state"] == "author_only" and "references" not in attempt
    assert {s["study_head"] for s in attempt["verification"]["available_series"]} == set(heads)
    for bad in ([], [heads[0], heads[0]], [heads[0], saved["head"]], [None], [saved["ids"]["rule"]]):
        assert lab.tool("record_finding", error=True, **finding(study_head=bad))
    # All receipts of two pages survive one result, even beyond the manual reference limit.
    lab.start("later")
    result = lab.tool("record_finding", **finding(study_head=heads))
    assert result["local_record"] and not result["pending_local"], result
    report = result["verification"]
    assert report["state"] == "series_cited" and report["observed_receipts"] == 13
    assert report["reported_results"] == {"refuted": 5, "supported": 8}
    assert report["tables"] == [dict(heads=heads, rows=13, total=13, missing=0, repeated=0)]
    expected = {r["receipt"] for run in (first, last) for r in run["assessments"]}
    doc = lab.cli("show", result["evidence_head"], result["local_record"])
    assert set(targets(doc, "references")) == expected | {saved["ids"]["rule"], saved["ids"]["plan"]}
    assert doc["fields"]["evaluation"]["study_head"] == heads
    overlap = page(7, 5)
    response = lab.tool("record_finding", **finding(study_head=[heads[0], overlap["head"]]))
    coverage, = response["verification"]["tables"]
    assert coverage["missing"] == coverage["repeated"] == 1
    assert response["verification"]["next_action"]
    (lab.workspace / "output.csv").write_text(data.replace("S0,1,0", "S0,1,1"))
    new = page(8, 5)
    response = lab.tool("record_finding", **finding(study_head=[heads[0], new["head"]]))
    assert [row["missing"] for row in response["verification"]["tables"]] == [5, 8]


def table_formats(root):
    lab = Lab(root)
    example = lab.tool("inspect_research", view="study", definition="plan")
    saved = lab.tool("capture_research", **example["example"])
    assert saved["complete"] and saved["run"]["test"]["plan"] == saved["ids"]["plan"]
    plan = saved["ids"]["plan"]
    for extension, text in [
        ("csv", "sample,lo,hi\nK,2.1,5.1\n"),
        ("tsv", "sample\tlo\thi\nK\t2.1\t5.1\n"),
        ("jsonl", '{"sample":"K","lo":2.1,"hi":5.1}\n'),
        ("json", '{"readings":[{"sample":"K","lo":[42,20],"hi":5.1}]}'),
    ]:
        name = "result." + extension
        (lab.workspace / name).write_bytes(text.encode())
        payload = run(plan, name)
        if extension == "json":
            payload["test"]["table"]["rows"] = "readings"
        result = lab.capture("study", study=payload)
        row, = result["assessments"]
        assert row["case"] == "K" and row["matches"] and row["result"] == "refuted"
        assert result["finding"] == {"study_head": result["head"]}
    table = lab.workspace / "output.csv"
    before = lab.cli("status")["archive"]
    # csv.writer renders a Python Fraction as a slash-separated string.
    # Do not silently interpret an ambiguous date as a measurement.
    table.write_text("sample,lo,hi\nK,25/3,34/3\nL,10/6,5\n")
    refused = lab.capture("study", study=run(plan), error=True)
    assert "lo at index 0" in refused and "fractions=true" in refused
    for fields, hint in (({"id": "sample"}, "table.key"), ({"fractions": 1}, "boolean")):
        request = run(plan)
        request["test"]["table"].update(fields)
        assert hint in lab.capture("study", study=request, error=True)
    assert lab.cli("status")["archive"] == before
    accepted = run(plan)
    accepted["test"]["table"]["fractions"] = True
    checked = lab.capture("study", study=accepted)
    assert checked["table"]["fractions"] is True
    assert [r["result"] for r in checked["assessments"]] == ["refuted", "supported"]
    assert all(r["matches"] for r in checked["assessments"])
    assert checked["files"]["raw"]["bytes"] == len(table.read_bytes())
    before = lab.cli("status")["archive"]
    for malformed in ("7/0", "1/2/3", "7/-2", "3.5/2", "9" * 128 + "/1"):
        table.write_text(f"sample,lo,hi\nK,{malformed},9\n")
        assert "lo at index 0" in lab.capture("study", study=accepted, error=True)
        assert lab.cli("status")["archive"] == before
    for data in (b"", b"\xef\xbb\xbf\t\n"):
        table.write_bytes(data)
        refused = lab.capture("study", study=run(plan), error=True)
        assert "output is empty" in refused and "producer" in refused
        assert lab.cli("status")["archive"] == before
    table.write_text("sample,lo,hi\n" + "".join(f"{i},1,{i}\n" for i in range(10)))
    assert lab.capture("study", study=run(plan), error=True)
    request = run(plan)
    request["test"]["table"].update(start=7, count=2)
    page = lab.capture("study", study=request)
    assert page["table"]["total"] == 10 and not page["table"]["complete"]
    assert [r["case"] for r in page["assessments"]] == ["7", "8"]
    assert [r["result"] for r in page["assessments"]] == ["supported", "supported"]
    assert not ({"control_source", "script"} & page["ids"].keys())
    # Incomplete and malformed output must not turn into zeroes or partial writes.
    before = lab.cli("status")["archive"]
    for data in ("sample,lo,lo,hi\nA,0,0,4\n", "sample,lo,hi\nA,1\n", "sample,lo,hi\nA,,4\n",
                 "sample,lo,hi\nA,2,4\nA,2,4\n", "sample,lo,hi\nA,nan,3\n", "sample,lo,hi\nA,3,1e9999\n"):
        table.write_text(data)
        assert lab.capture("study", study=run(plan), error=True)
    for data in ('{"sample":"R","lo":3,"lo":1,"hi":5}', '{"sample":"R","lo":false,"hi":5}',
                 '{"sample":"R","lo":1,"hi":NaN}', '{"sample":"R","lo":null,"hi":4}',
                 '{"sample":"R","lo":[1,0],"hi":4}', '{"sample":"R","lo":[true,1],"hi":4}'):
        (lab.workspace / "out.json").write_text(data)
        assert lab.capture("study", study=run(plan, "out.json"), error=True)
    table.write_text("sample,lo,hi\nA,0,7\n")
    for mutation in (lambda s: s["test"].update(budget=0), lambda s: s["test"].update(cases={"A": {}}),
                     lambda s: s.pop("policy"), lambda s: s["test"].update(controls={"A": {}}),
                     lambda s: s["test"]["table"].update(columns={"start": "lo"}),
                     lambda s: s["test"].update(rule=saved["ids"]["unit"])):
        payload = run(plan)
        mutation(payload)
        assert lab.capture("study", study=payload, error=True)
    assert lab.cli("status")["archive"] == before
    unapproved = run(plan)
    unapproved["policy"]["definitions"].remove("rule")
    missing, = lab.capture("study", study=unapproved)["assessments"]
    assert missing["matches"] and missing["result"] == "unresolved" and missing["open_tasks"]


def categorical_plan(root):
    lab = Lab(root)
    sample = lab.tool("inspect_research", view="study", definition="categories")["example"]
    assert lab.tool("inspect_research", view="study", definition="series") == lab.tool("inspect_research", view="study")
    saved = lab.tool("capture_research", **sample)
    assert saved["complete"] and saved["assessments"] == []
    (lab.workspace / "output.csv").write_text(
        "sample,signal,session\nA,present,qualified\nB,absent,qualified\nC,masked,qualified\n"
        "D,present,pending\nE,absent,pending\nF,masked,pending\n")
    run = saved["run"]
    run["test"]["table"] = {"key": "sample"}
    result = lab.capture("study", study=run)
    assert [row["result"] for row in result["assessments"]] == ["supported", "refuted"] + ["unresolved"] * 4
    assert all(row["matches"] for row in result["assessments"])
    topic = sample["study"]["subject"]
    # An unmet prerequisite must never look like an invalid definition.
    found = lab.tool("lookup_research", topic=topic)["science"]
    assert not any("prior_issue" in item for item in found["plans"] + found["methods"])
    # A malformed symbol step fails in Protocol. Later readers need this evidence
    # before trying another plan with the same title.
    sample["study"]["definitions"]["rule"]["definition"]["steps"][-1] = {"op": "symbol", "term": ["present"]}
    invalid = lab.tool("capture_research", **sample)
    attempt = invalid["run"]
    attempt["test"]["table"] = {"key": "sample", "count": 1}
    failed = lab.capture("study", study=attempt)
    assert "invalid_science_definition" in failed["next_action"] and "next_table" in failed, failed
    bad, = failed["assessments"]
    assert bad["matches"] and bad["result"] == "unresolved"
    lab.start("after-definition-error")
    for group, key in (("plans", "plan"), ("methods", "rule")):
        title = topic if key == "plan" else sample["study"]["definitions"]["rule"]["title"]
        found = lab.tool("lookup_research", topic=title, project_only=True)["science"]
        by_id = {x["record_id"]: x for x in found[group]}
        assert "prior_issue" not in by_id[saved["ids"][key]]
        issue = by_id[invalid["ids"][key]]["prior_issue"]
        assert issue["receipt"] == bad["receipt"] and issue["code"] == "invalid_science_definition"
        assert lab.cli("show", issue["head"], issue["receipt"])["kind"] == "assessment"
        request = dict(head=issue["head"], record_id=issue["receipt"], project_only=True)
        assert "view='record'" in issue["next_action"]
        assert "view='record'" in lab.tool("inspect_research", view="study", error=True, **request)
        record = lab.tool("inspect_research", view="record", **request)
        assert record["kind"] == "assessment" and issue["code"] in json.dumps(record)
    lab.project["search_head"] = invalid["head"]
    lab.save()
    lab.start("at-the-original-plan")
    previous = lab.tool("lookup_research", topic=topic)
    assert invalid["ids"]["plan"] in json.dumps(previous)
    assert "prior_issue" not in json.dumps(previous) and bad["receipt"] not in json.dumps(previous)
    assert lab.tool("inspect_research", view="record", error=True, **request)
    assert lab.tool("inspect_research", view="record", head=invalid["head"], record_id=bad["receipt"],
                    project_only=True, error=True)


def proportional_rule(root):
    lab = Lab(root)
    spec = lab.tool("inspect_research", view="study", definition="plan")["example"]["study"]
    spec["subject"] = "Dune cover"
    spec["plan"].update(question="Is cover above 60 percent of the transect?", predicate="cover",
                        design=dict(approach="Count covered intervals.", scope="Complete transects",
                                    criterion="Strictly over three fifths", outcome_access="unseen"))
    spec["rule"] = {"unit": "intervals", "parameters": ["covered", "total"],
                    "steps": [{"op": "constant", "value": [3, 5], "scale": "scalar"},
                              {"op": "multiply", "left": 1, "right": 2, "scale": "unit"},
                              {"op": "constant", "value": [0, 1]},
                              {"op": "greater", "left": 1, "right": 4},
                              {"op": "greater", "left": 0, "right": 3}], "requires": [5]}
    before = lab.cli("status")["archive"]
    spec["rule"]["steps"][1].pop("scale")
    assert lab.capture("study", study=spec, error=True)
    spec["rule"]["steps"][1]["scale"] = "unit"
    spec["plan"]["design"]["outcome_access"] = "not sure"
    assert lab.capture("study", study=spec, error=True)
    assert lab.cli("status")["archive"] == before
    spec["plan"]["design"]["outcome_access"] = "unseen"
    plan = lab.capture("study", study=spec)
    details = lab.tool("inspect_research", view="study", head=plan["head"], record_id=plan["ids"]["plan"])
    assert details["design"] == spec["plan"]["design"] and "design" not in details["plan"]
    (lab.workspace / "output.csv").write_text("covered,total\n10,15\n9,15\n0,0\n")
    report = lab.capture("study", study=details["run"])
    assert [a["result"] for a in report["assessments"]] == ["supported", "refuted", "unresolved"], report
    assert all(a["matches"] for a in report["assessments"])


def wide_table(root):
    lab = Lab(root)
    spec = design()
    spec.pop("files")
    spec["rule"] = {"unit": "ticks", "parameters": ["start", "end", "threshold"],
                    "steps": [{"op": "subtract", "left": 1, "right": 0},
                              {"op": "greater", "left": 3, "right": 2}]}
    study = lab.capture("study", study=spec)["run"]
    for name in ("producer", "protocol"):
        study["files"][name] = name + ".txt"
        (lab.workspace / study["files"][name]).write_text(name)
    (lab.workspace / "output.csv").write_text("start,end,threshold\n" + "0,4,3\n" * 8)
    before = lab.cli("status")["archive"]
    error = lab.capture("study", study=study, error=True)
    assert "7 observed rows" in error and lab.cli("status")["archive"] == before
    study["test"]["table"] = {"count": 7}
    first = lab.capture("study", study=study)
    assert len(first["assessments"]) == 7 and first["next_table"] == {"start": 7, "count": 1}
    study["test"]["table"] = first["next_table"]
    last = lab.capture("study", study=study)
    assert [row["case"] for row in last["assessments"]] == ["7"]


def permissions(root):
    lab = Lab(root)
    earlier = lab.snapshot()
    spec = design()
    spec.pop("files")
    saved = lab.capture("study", study=spec)
    plan = saved["ids"]["plan"]
    peer = root / "other"
    peer.mkdir()
    (peer / "output.csv").write_text("sample,lo,hi\nA,0,7\n")

    def configure(**fields):
        project = {"workspace": str(peer), "lab": str(lab.path), "shared_research": True,
                   "protocol": {"archive_access": True}, **fields}
        config = json.loads(lab.config.read_text())
        config["projects"][lab.scope]["shared_research"] = True
        config["projects"]["peer"] = project
        lab.config.write_text(json.dumps(config))

    def call(tool, **args):
        return value(lab.env, tool, meta=metadata(peer, "peer"), **args)

    def search(**kwargs):
        return call("lookup_research", topic="alpine station", **kwargs)

    configure()
    assert plan in json.dumps(search()) and plan not in json.dumps(search(project_only=True))
    assert plan not in json.dumps(search(project="peer"))
    assert call("inspect_research", view="study", head=saved["head"], record_id=plan, project_only=True, error=True)
    assert call("inspect_research", view="record", head=saved["head"], record_id=plan, project_only=True, error=True)
    result = call("capture_research", category="study", study=run(plan))
    assert result["ids"]["rule"] == saved["ids"]["rule"]
    # Discovery in a shared lab is not authorization to apply a method outside its original domain.
    case, = result["assessments"]
    assert case["result"] == "unresolved" and case["matches"]
    assert "outside_science_scope" in {task["key"]["code"] for task in case["open_tasks"]}
    receipt = dict(view="record", head=result["head"], record_id=case["receipt"], project_only=True)
    assert call("inspect_research", **receipt)["kind"] == "assessment"
    assert lab.tool("inspect_research", error=True, **receipt)
    assert lab.tool("record_finding", **finding(study_head=result["head"]), error=True)
    configure(search_head=earlier)
    assert plan not in json.dumps(search())
    assert call("capture_research", category="study", study=run(plan), error=True)
    configure(protocol={})
    limited = search()
    assert plan not in json.dumps(limited) and limited["archive_access"] is False
    assert "Skip study calls" in limited["next_action"]
    guide = call("inspect_research", view="study", definition="plan")
    assert not guide["archive_access"] and "example" not in guide and "record_finding" in guide["next_action"]
    assert call("capture_research", category="study", study=run(plan), error=True)
    configure()
    notice = lab.put("notice", {"reason": "Scale definition disputed."}, [link("target", saved["ids"]["unit"])])
    lab.snapshot()
    candidate, = search()["science"]["plans"]
    assert notice in candidate["review"]["notices"], candidate
    verified = call("inspect_research", view="study", head=candidate["head"], record_id=plan)
    assert notice in verified["notices"], verified
    assert notice in call("capture_research", category="study", study=run(plan))["review"]["notices"]
    # Only an explicitly authored, domain-independent scale can cover both scopes.
    spec["subject"] = "Shared counter gain"
    spec["rule"]["domain"] = "*"
    portable = lab.capture("study", study=spec)
    test = call("capture_research", category="study", study=run(portable["ids"]["plan"]))
    assert test["ids"]["rule"] == portable["ids"]["rule"] != saved["ids"]["rule"]
    assert test["assessments"][0]["result"] == "supported", test
    revision = design()
    revision.pop("files")
    revision["subject"] = "Regional thresholds"
    revision["plan"]["revises"] = plan
    child = call("capture_research", category="study", study=revision)
    request = dict(view="study", head=child["head"], record_id=child["ids"]["plan"])
    assert call("inspect_research", **request)["lineage"] == {"revises": plan}
    restricted = call("inspect_research", **request, project_only=True)
    assert restricted["lineage_limited"] and restricted["limited"] and plan not in json.dumps(restricted)
    own = call("lookup_research", topic="Regional thresholds", project_only=True)
    assert own["science"]["plans"][0]["lineage_limited"] and plan not in json.dumps(own)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        plan_and_import(Path(tmp))
        revision_chain(Path(tmp) / "revision")
        revised_plan(Path(tmp) / "new-plan")
        page_coverage(Path(tmp) / "pages")
        table_formats(Path(tmp) / "tables")
        categorical_plan(Path(tmp) / "categories")
        proportional_rule(Path(tmp) / "proportions")
        wide_table(Path(tmp) / "wide")
        permissions(Path(tmp) / "permissions")
    print("Verified saved plans, later experiments, exact table sources and linked assessments.")
