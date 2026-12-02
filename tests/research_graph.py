"""Record and inspect an evolving study through hooks, MCP and the released evaluator."""

import json
import os
import re
import tempfile
from pathlib import Path

from integration import NAO, call, cli, initialize, instrument_cli, invoke, prompt, value

NETWORK = os.environ.get("NAOME_CODEX_NETWORK")


def link(role, target, **kwargs):
    return {"role": role, "target": target, **kwargs}


def workflow_records():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        lab, work, config = (root / name for name in ("lab", "work", "config.json"))
        work.mkdir()
        initialize(lab)
        study = {"workspace": str(work), "lab": str(lab)}
        settings = {"nao": str(NAO), "projects": {"study": study}}

        def configure():
            config.write_text(json.dumps(settings), encoding="utf-8")

        configure()
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
        token, _ = prompt(env, work, "interdisciplinary", "first")

        def capture(category, title, *, error=False, sources=(), **arguments):
            return value(env, "capture_research", error=error, binding_token=token, category=category, title=title,
                         summary=title, sources=list(sources), **arguments)

        def inspect(identifier, **arguments):
            return value(env, "inspect_research", binding_token=token, record_id=identifier, **arguments)

        first = capture("question", "When did the archive open?")["local_record"]
        second = capture("question", "Who could attend?")["local_record"]
        ask_first, ask_second = link("question", first), link("question", second)
        design = {"approach": "Compare the dated register and announcement", "scope": "Two primary sources",
                  "criterion": "An entry reporting a completed opening gives evidence of the date",
                  "outcome_access": "seen", "stopping_rule": "Compare the two named sources"}
        assert "explicit question" in capture("method", "Compare sources", design=design, error=True)
        assert "valid design" in capture("method", "Compare sources", inputs=[ask_first],
                                         design={**design, "outcome_access": "verified_unseen"}, error=True)
        method = capture("method", "Compare sources", inputs=[ask_first], design=design)["local_record"]
        assert inspect(method)["design"] == design
        revised_design = {**design, "scope": "Two primary sources and a visitor log"}
        revision = link("previous-version", method)
        assert "same kind for this question" in capture("method", "Extend the earlier search", design=revised_design,
                                                        inputs=[ask_second, revision], error=True)
        updated_method = capture("method", "Extend the earlier search", design=revised_design,
                                 inputs=[ask_first, revision])["local_record"]
        evidence = capture("observation", "One source is a proposed date", sources=["Announcement, line 7"],
                           inputs=[ask_first, link("plan", method)])["local_record"]
        evaluation = {"outcome": "inconclusive", "basis": "The announcement names a planned date only.",
                      "limits": "The dated register has no entry confirming execution.",
                      "next_check": "Find a contemporary visitor log."}
        assert "typed evidence" in capture("result", "Date remains open", inputs=[ask_first, link("plan", method)],
                                           sources=["Announcement, line 7"], evaluation=evaluation, error=True)
        assert "typed evidence" in capture("result", "Date remains open",
                                           inputs=[ask_first, link("plan", method), link("source-input", second)],
                                           evaluation=evaluation, error=True)
        support = [link("plan", method), link("evidence", evidence)]
        assert "belong to its question" in capture("result", "Date remains open", inputs=[ask_second, *support],
                                                  evaluation=evaluation, error=True)
        assert "Only a result" in capture("claim", "Date remains open", inputs=[ask_first, *support],
                                          evaluation=evaluation, error=True)
        result = capture("result", "Date remains open", inputs=[ask_first, *support], evaluation=evaluation)["local_record"]
        assert capture("result", "Date remains open", inputs=[ask_first, *support], evaluation=evaluation)["local_record"] == result
        summary = inspect(result)
        assert summary["evaluation"] == evaluation and "review" not in summary
        visitor_log = capture("observation", "A log records the first readers", sources=["Visitor log, first entry"],
                              inputs=[ask_first, link("plan", updated_method)])["local_record"]
        updated_evaluation = {"outcome": "supported", "basis": "The log timestamps the first public visit.",
                              "limits": "Earlier staff visits may have been unrecorded."}
        updated_inputs = [ask_first, link("plan", updated_method), link("evidence", visitor_log)]
        for invalid in ([link("previous-version", method)],
                        [link("previous-version", method), link("previous-version", result)]):
            assert "same kind for this question" in capture("result", "Public opening confirmed",
                                                           inputs=[*updated_inputs, *invalid],
                                                           evaluation=updated_evaluation, error=True)
        revised = capture("result", "Public opening confirmed", inputs=[*updated_inputs, link("previous-version", result)],
                          evaluation=updated_evaluation)["local_record"]
        second_method = capture("method", "Check admission conditions", inputs=[ask_second])["local_record"]
        assert "same kind for this question" in capture("result", "Admission conditions",
                                                       inputs=[ask_second, link("plan", second_method),
                                                               link("evidence", visitor_log), link("previous-version", result)],
                                                       evaluation=updated_evaluation, error=True)
        graph = inspect(first, view="question")
        assert {result, revised} <= {row["record_id"] for row in graph["records"]}
        assert all("design" not in row and "evaluation" not in row for row in graph["records"])
        assert "only with view=question" in inspect(first, error=True, include_workflow=True)
        assert "boolean" in inspect(first, error=True, view="question", include_workflow="true")
        authored = {method: design, updated_method: revised_design, result: evaluation, revised: updated_evaluation}

        def verify_workflow():
            graph = inspect(first, view="question", include_workflow=True)
            rows = {row["record_id"]: row for row in graph["records"]}
            assert second_method not in rows
            assert "workflow_details_incomplete" not in graph["coverage_reasons"]
            for identifier, workflow in authored.items():
                assert rows[identifier]["design" if rows[identifier]["kind"] == "plan" else "evaluation"] == workflow
            assert rows[method]["revised_by"] == [updated_method] and rows[result]["revised_by"] == [revised]
            assert rows[result]["evaluation"]["next_check"] == "Find a contemporary visitor log."
            assert "review" not in rows[result] and "reported_standing" not in rows[revised]
            return rows

        verify_workflow()
        card = call(env, "show_research", binding_token=token, record_id=first, view="question")
        assert card["structuredContent"] == graph
        snapshot = cli(lab, "snapshot", "Read the scientific workflow in Protocol")
        study["search_head"] = snapshot
        configure()
        verify_workflow()
        plan = cli(lab, "show", snapshot, method)
        derivation = cli(lab, "show", snapshot, result)
        assert plan["kind"] == "plan" and plan["fields"]["design"] == design
        assert derivation["kind"] == "derivation" and derivation["fields"]["evaluation"] == evaluation
        assert {edge["role"]: edge["target"] for edge in derivation["inputs"]} == {
            "question": first, "plan": method, "evidence": evidence,
        }
        successor = cli(lab, "show", snapshot, revised)
        assert successor["fields"]["evaluation"] == updated_evaluation
        assert any(edge["role"] == "previous-version" and edge["target"] == result for edge in successor["inputs"])

        # A peer's same-scope record is read at the approved head. Live successors and foreign records stay outside it.
        document = root / "record.json"

        def peer_plan(title, scope, fields):
            document.write_text(json.dumps({"kind": "plan", "subject": title, "scope": scope, "fields": fields,
                                            "inputs": [ask_first]}))
            return cli(lab, "put", document)

        foreign = peer_plan("Outside the approved scope", "foreign", {"design": design})
        peer_design = {**design, "scope": f"Compare local holdings and {foreign}."}
        peer = peer_plan("Alternative register study", "study", {"design": peer_design})
        document.write_text(json.dumps({"kind": "question", "subject": "Outside the approved project scope",
                                        "scope": "foreign", "fields": {}, "inputs": []}))
        foreign_root = cli(lab, "put", document)
        assert peer not in verify_workflow()
        study["search_head"] = cli(lab, "snapshot", "Include the alternative design")
        configure()
        rows = verify_workflow()
        assert foreign not in json.dumps(rows)
        assert rows[peer]["design"]["scope"] == "Compare local holdings and [unavailable record]."
        assert "unavailable in the approved scope" in inspect(foreign_root, view="question", include_workflow=True, error=True)

        revoke = instrument_cli(root / "revoke.py", "import json, sys\nfrom pathlib import Path\n"
            "if sys.argv[3:4] == ['show']:\n"
            f"    config = Path({str(config)!r})\n"
            "    settings = json.loads(config.read_text())\n"
            "    settings['projects']['study']['search_scope'] = 'foreign'\n"
            "    config.write_text(json.dumps(settings))\n")
        settings["nao"] = str(revoke)
        configure()
        assert "changed while the query was running" in inspect(first, view="question", include_workflow=True, error=True)
        settings["nao"] = str(NAO)
        del study["search_head"]
        configure()

        for i in range(17):
            capture("method", f"Other approach {i}", inputs=[ask_first], design=design)
        bounded = inspect(first, view="question", include_workflow=True)
        rows = {row["record_id"]: row for row in bounded["records"]}
        assert len(rows) > 16 and bounded["limited_coverage"]
        assert "workflow_details_incomplete" in bounded["coverage_reasons"]
        assert rows[revised]["evaluation"] == updated_evaluation and rows[updated_method]["design"] == revised_design
    print("PASS: structured workflows, exact visible revisions, scoped peer data and bounded question enrichment.")


def discriminating_tests():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        lab, work, cfg = (root / name for name in ("lab", "work", "config.json"))
        initialize(lab)
        work.mkdir()
        study = {"workspace": str(work), "lab": str(lab)}
        settings = {"nao": str(NAO), "projects": {"study": study}}
        if not NETWORK:
            settings["network"] = {"command": str(root / "network-unavailable")}
        cfg.write_text(json.dumps(settings), encoding="utf-8")
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
        token, _ = prompt(env, work, "rivals", "research")

        def capture(category, title, *, sources=(), **kw):
            return value(env, "capture_research", binding_token=token, category=category, title=title,
                         summary=title, sources=list(sources), **kw)

        question = capture("question", "Is the margin note contemporary with the archive opening?")["local_record"]
        second = capture("question", "Who could attend the opening?")["local_record"]
        context = link("question", question)
        original = capture("hypothesis", "The margin note belongs to the opening period", inputs=[context])["local_record"]
        added = capture("hypothesis", "The margin note was added later", inputs=[context])["local_record"]
        foreign = capture("hypothesis", "Only members could attend", inputs=[link("question", second)])["local_record"]
        rivals = [context, link("claim", original), link("claim", added)]
        design = {"approach": "Compare the note against dated writing from both periods.",
                  "scope": "The original register and two independently dated samples.",
                  "criterion": "A unique match to one period distinguishes the alternatives.",
                  "outcome_access": "unseen"}
        outcomes = {"early": "Matches the opening-period sample.",
                    "late": "Matches the later sample.",
                    "neither": "Matches neither sample."}
        contrast = {"outcomes": outcomes, "predictions": {original: ["early"], added: ["late"]}}
        weak = {"outcomes": outcomes, "predictions": {original: ["early", "late"], added: ["early", "late"]}}

        def method(title, comparison, *, inputs=rivals, method_design=design, **kw):
            return capture("method", title, inputs=inputs, design=method_design, contrast=comparison, **kw)

        assert "at least two linked hypotheses" in method("Missing hypothesis link", contrast, inputs=rivals[:-1], error=True)
        assert "declared outcomes" in method("Undefined prediction",
                                             {**contrast, "predictions": {original: ["unknown"], added: ["late"]}}, error=True)
        assert "belong to this question" in method("Unrelated hypothesis",
                                                   {**contrast, "predictions": {original: ["early"], foreign: ["late"]}},
                                                   inputs=[*rivals, link("claim", foreign)], error=True)
        strong_plan = method("Compare against dated samples", contrast)["local_record"]
        weak_plan = method("Use visual similarity without dates", weak, method_design={
            **design, "approach": "Compare the note against undated reproductions.",
            "criterion": "Ask whether a visual match can distinguish the alternatives without independent dates.",
        })["local_record"]

        def rows():
            study["search_head"] = cli(lab, "snapshot", "Read the current study")
            cfg.write_text(json.dumps(settings), encoding="utf-8")
            report = value(env, "inspect_research", binding_token=token, record_id=question, view="question", include_workflow=True)
            assert "contrast_check_incomplete" not in report["coverage_reasons"], report
            assert ("workflow_analysis_unavailable" in report["coverage_reasons"]) == (not NETWORK), report
            return {row["record_id"]: row for row in report["records"]}

        def check_plans(by_id):
            assert by_id[strong_plan]["contrast"] == contrast
            if not NETWORK:
                assert "discrimination" not in by_id[strong_plan]
                return
            assert by_id[strong_plan]["discrimination"] == {
                "disjoint_pairs": 1, "total_pairs": 1, "max_compatible": 1,
                "informative_outcomes": ["early", "late"], "unexplained_outcomes": ["neither"],
            }
            assert by_id[weak_plan]["discrimination"] == {
                "disjoint_pairs": 0, "total_pairs": 1, "max_compatible": 2,
                "informative_outcomes": [], "unexplained_outcomes": ["neither"],
            }

        journal = value(env, "inspect_research", binding_token=token, record_id=question, view="question", include_workflow=True)
        assert journal["study_analysis"]["open"] == [{"code": "study_snapshot_required"}]
        assert "discrimination" not in next(row for row in journal["records"] if row["record_id"] == strong_plan)
        check_plans(rows())
        early = capture("observation", "The ink matches the opening-period sample", sources=["Matched sample report"])["local_record"]
        neither = capture("observation", "An independent review found neither match", sources=["Second sample report"])["local_record"]
        evaluation = {"outcome": "inconclusive", "basis": "The sample comparison determines the observed category.",
                      "limits": "Dating the letterform alone depends on the accuracy of the reference samples."}

        def result(title, plan, observation, code, **kw):
            return capture("result", title, inputs=[context, link("plan", plan), link("evidence", observation)],
                           evaluation={**evaluation, "observed_outcome": code}, **kw)

        assert "code declared by the cited plan" in result("Unplanned code", strong_plan, early, "other", error=True)
        single = result("Early match under the dated plan", strong_plan, early, "early")["local_record"]
        ambiguous = result("Early match under the visual plan", weak_plan, early, "early")["local_record"]
        unexpected = result("Neither period explains the second observation", strong_plan, neither, "neither")["local_record"]
        new_plan = capture("method", "Revised interpretation after seeing the results",
                           inputs=[*rivals, link("previous-version", strong_plan)],
                           design={**design, "outcome_access": "seen"}, contrast={
                               **contrast, "predictions": {original: ["late"], added: ["early"]},
                           })["local_record"]

        def check_results(by_id):
            check_plans(by_id)
            assert by_id[strong_plan]["revised_by"] == [new_plan]
            assert by_id[unexpected]["evaluation"]["outcome"] == "inconclusive"
            if not NETWORK:
                assert "contrast_check" not in by_id[single]
                return
            assert by_id[single]["contrast_check"] == {"compatible": [original], "hypotheses": 2}
            assert by_id[ambiguous]["contrast_check"] == {"compatible": sorted((original, added)), "hypotheses": 2}
            assert by_id[unexpected]["contrast_check"] == {"compatible": [], "hypotheses": 2}

        expected_rows = rows()
        check_results(expected_rows)
        if NETWORK:
            settings["network"] = {"command": str(Path(NETWORK).resolve())}
            try:
                actual_rows = rows()
                check_results(actual_rows)
                assert actual_rows == expected_rows
            finally:
                settings.pop("network", None)
                cfg.write_text(json.dumps(settings), encoding="utf-8")
        if not NETWORK:
            unavailable = value(env, "inspect_research", binding_token=token, record_id=question, view="question",
                                include_workflow=True, focus_result=single)
            assert unavailable["test_selection"] == {"basis_result": single, "state": "analysis_unavailable"}

        native = root / "peer.json"
        native.write_text(json.dumps({
            "kind": "plan", "scope": "study", "subject": "Peer plan with an unrelated hypothesis",
            "fields": {"design": design, "contrast": {**contrast, "predictions": {original: ["early"], foreign: ["late"]}}},
            "inputs": [*rivals, link("claim", foreign)],
        }), encoding="utf-8")
        peer = cli(lab, "put", native)
        study["search_head"] = cli(lab, "snapshot", "Include the peer plan")
        cfg.write_text(json.dumps(settings), encoding="utf-8")
        assert "belong to this question" in result("Reject unrelated predictions", peer, early, "early", error=True)
        graph = value(env, "inspect_research", binding_token=token, record_id=question, view="question", include_workflow=True)
        assert "contrast_check_incomplete" in graph["coverage_reasons"]
        forged = next(row for row in graph["records"] if row["record_id"] == peer)
        assert "contrast" not in forged and "discrimination" not in forged
    print("PASS: exact plan revisions and scoped observations; "
          + ("Network calculated discrimination and compatibility." if NETWORK
             else "local recording and readback work without Network."))


def follow_up_selection():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        lab, work, cfg = (root / name for name in ("lab", "work", "config.json"))
        initialize(lab)
        work.mkdir()
        study = {"workspace": str(work), "lab": str(lab)}

        def configure():
            cfg.write_text(json.dumps({"nao": str(NAO), "projects": {"study": study}}), encoding="utf-8")

        configure()
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
        token, _ = prompt(env, work, "follow-up", "research")

        def capture(kind, title, *, sources=(), **kw):
            return value(env, "capture_research", binding_token=token, category=kind, title=title, summary=title,
                         sources=list(sources), **kw)["local_record"]

        question = capture("question", "When did the register acquire its marginal note?")
        context = link("question", question)
        a, b, c, d = [capture("hypothesis", title, inputs=[context]) for title in
                      ("Original entry", "Added before rebinding", "Added after rebinding", "Modern annotation")]
        scope = "Original note and the documented history of this register."
        design = {"approach": "Compare the note with independently dated materials.",
                  "scope": scope, "criterion": "Compare the declared signatures.", "outcome_access": "unseen"}
        outcomes = {"first": "Matches the first dated signature.", "middle": "Matches the middle signature.",
                    "last": "Matches the last signature.", "other": "Matches none of the declared signatures."}

        def plan(title, predictions, *, method_scope=scope):
            return capture("method", title, inputs=[context, *(link("claim", h) for h in predictions)],
                           design={**design, "scope": method_scope},
                           contrast={"outcomes": outcomes, "predictions": predictions})

        initial = plan("Compare dated documentary markers", {a: ["first"], b: ["middle"], c: ["middle"], d: ["last"]})
        overall = plan("Repeat the broad dating comparison", {a: ["first"], b: ["middle"], c: ["middle"], d: ["last"]})
        focused = {a: ["first", "middle", "last"], b: ["first"], c: ["last"], d: ["first", "middle", "last"]}
        specific = plan("Inspect whether the note crosses the old binding edge", focused)
        partial = plan("Compare again with the rebinding service records",
                       {**focused, b: ["first", "middle"], c: ["middle", "last"]})
        plan("Compare another volume", focused, method_scope="Another register in the collection.")
        tried = plan("Prior inspection of the binding edge", focused)
        corrected = plan("Inspect the misidentified binding edge", focused)
        plan("Compare only candidates predating the rebinding", {a: ["first"], b: ["middle"]})
        capture("correction", "The binding edge marks a repair unrelated to rebinding", inputs=[link("target", corrected)])
        observation = capture("observation", "Documentary markers place the note near the rebinding",
                              inputs=[context], sources=["Synthetic register images"])

        def result(title, source, method, code, *, extra=()):
            return capture("result", title, inputs=[context, link("plan", method), link("evidence", source), *extra],
                           evaluation={"outcome": "inconclusive", "basis": "Compare the declared signatures.",
                                       "limits": "Dating depends on the accuracy of the comparisons.", "observed_outcome": code})

        focus = result("Result of the broad dating comparison", observation, initial, "middle")
        result("Recorded outcome of the prior inspection", observation, tried, "first")
        unmatched = capture("observation", "No matching signature on a separately imaged fragment", inputs=[context],
                            sources=["Separate synthetic image"])
        early_match = capture("observation", "A separately imaged fragment matches the first signature", inputs=[context],
                              sources=["Other synthetic image"])
        none = result("A fragment matches no signature", unmatched, initial, "other")
        one = result("Only the first explanation fits a fragment", early_match, initial, "first")

        def inspect(basis):
            return value(env, "inspect_research", binding_token=token, record_id=question, view="question",
                         include_workflow=True, focus_result=basis)

        def check_rank():
            report = inspect(focus)
            rows = {row["record_id"]: row for row in report["records"]}
            assert rows[overall]["discrimination"]["max_compatible"] == 2
            assert rows[specific]["discrimination"]["max_compatible"] == 3
            selection = report["test_selection"]
            assert selection["basis_result"] == focus and selection["state"] == "ranked"
            assert set(selection["remaining_hypotheses"]) == {b, c}
            assert [(row["plan"], row["max_compatible"]) for row in selection["plans"]] == [(specific, 1), (partial, 2)]

        assert inspect(focus)["test_selection"]["state"] == "study_snapshot_required"
        study["search_head"] = cli(lab, "snapshot", "Before correcting the dated signature")
        configure()
        check_rank()
        assert inspect(none)["test_selection"]["state"] == "no_compatible_hypothesis"
        assert inspect(one)["test_selection"]["remaining_hypotheses"] == [a]
        assert inspect(observation)["test_selection"]["state"] == "basis_unavailable"
        assert "include_workflow=true" in value(env, "inspect_research", binding_token=token, record_id=question,
                                                view="question", focus_result=focus, error=True)

        before = study["search_head"]
        capture("correction", "The image was assigned to the wrong register", inputs=[link("target", observation)])
        study["search_head"] = cli(lab, "snapshot", "After correcting the dated signature")
        configure()
        assert inspect(focus)["test_selection"] == {"basis_result": focus, "state": "basis_needs_review"}
        study["search_head"] = before
        configure()
        check_rank()
        study["search_head"] = cli(lab, "snapshot", "After correcting the dated signature")
        configure()
        assert inspect(focus)["test_selection"]["state"] == "basis_needs_review"
        del study["search_head"]
        configure()
        corrected_source = capture("observation", "The replacement photograph identifies the original register",
                                   inputs=[context], sources=["Verified synthetic register image"])
        revision = result("Revised dating comparison", corrected_source, initial, "middle",
                          extra=[link("previous-version", focus)])
        study["search_head"] = cli(lab, "snapshot", "After revising the evaluation")
        configure()
        assert inspect(focus)["test_selection"]["state"] == "basis_revised"
        assert inspect(revision)["test_selection"]["plans"][0]["plan"] == specific
        conflicting = result("Conflicting coding of the same corrected photograph", corrected_source, initial, "first")
        study["search_head"] = cli(lab, "snapshot", "After adding the conflicting evaluation")
        configure()
        assert inspect(revision)["test_selection"] == {
            "basis_result": revision, "state": "basis_contested", "conflicting_results": [conflicting],
        }
    print("PASS: follow-up plans rerank after evidence, with scope, correction and revision guards.")


def joint_follow_up_selection():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        lab, work, cfg = (root / name for name in ("lab", "work", "config.json"))
        initialize(lab)
        work.mkdir()
        study = {"workspace": str(work), "lab": str(lab)}

        def configure():
            cfg.write_text(json.dumps({"nao": str(NAO), "projects": {"study": study}}), encoding="utf-8")

        configure()
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
        token, _ = prompt(env, work, "joint-results", "research")

        def capture(kind, title, *, sources=(), **kw):
            return value(env, "capture_research", binding_token=token, category=kind, title=title, summary=title,
                         sources=list(sources), **kw)["local_record"]

        question = capture("question", "Which proposed explanation accounts for the warm room?")
        context = link("question", question)
        sunlight, computer, heating, gauge = [capture("hypothesis", title, inputs=[context]) for title in
                                               ("Sunlight", "Computer heat", "Heating", "Faulty thermometer")]
        hypotheses = (sunlight, computer, heating, gauge)
        scope = "This room and the declared test conditions over the same afternoon."
        design = {"approach": "Compare the readings under controlled conditions.",
                  "scope": scope, "criterion": "The readings meet the declared temperature criterion.", "outcome_access": "unseen"}
        outcomes = {"warm": "The recorded temperature is above the declared threshold.",
                    "cool": "The recorded temperature is at or below the threshold."}

        def plan(title, predicts_warm, *, candidates=hypotheses, method_scope=scope):
            return capture("method", title, inputs=[context, *(link("claim", h) for h in candidates)],
                           design={**design, "scope": method_scope},
                           contrast={"outcomes": outcomes,
                                     "predictions": {h: ["warm" if h in predicts_warm else "cool"] for h in candidates}})

        def result(title, expects, **kw):
            method = plan(title, expects, **kw)
            source = capture("observation", f"Observed warmth for {title.lower()}", inputs=[context],
                             sources=[f"Synthetic same-room trial for {title.lower()}"])
            finding = capture("result", f"Evaluation of {title.lower()}",
                              inputs=[context, link("plan", method), link("evidence", source)],
                              evaluation={"outcome": "inconclusive", "basis": "The recorded temperature was above the threshold.",
                                          "limits": "The comparison assumes one of the proposed explanations.",
                                          "observed_outcome": "warm"})
            return finding, source

        first, _ = result("Reading with comparison thermometer", {sunlight, computer, heating})
        second, source = result("Reading with the shade closed", {computer, heating, gauge})
        third, _ = result("Reading after devices and radiators are isolated", {sunlight, gauge})
        redundant, _ = result("Reading with all conditions unchanged", set(hypotheses))
        fourth, _ = result("Reading after the computer is switched off", {heating, gauge})
        focused = plan("Isolate the heating circuit while the computer runs", {computer, sunlight, gauge})

        def selection(**options):
            return value(env, "inspect_research", binding_token=token, record_id=question, view="question",
                         include_workflow=True, **options)["test_selection"]

        def jointly(*identifiers):
            return selection(focus_results=list(identifiers))

        def check_joint():
            assert len(selection(focus_result=first)["remaining_hypotheses"]) == 3
            assert len(selection(focus_result=second)["remaining_hypotheses"]) == 3
            combined = jointly(first, second)
            assert jointly(second, first) == combined
            assert combined["state"] == "ranked" and set(combined["remaining_hypotheses"]) == {computer, heating}
            assert combined["excluded_by"] == {sunlight: [second], gauge: [first]}
            assert combined["plans"][0]["plan"] == focused and combined["plans"][0]["max_compatible"] == 1
            assert jointly(first, fourth)["remaining_hypotheses"] == [heating]
            for a, b in ((first, second), (first, third), (second, third)):
                assert jointly(a, b)["remaining_hypotheses"]
            conflict = jointly(first, second, third, redundant)
            assert conflict["state"] == "no_jointly_compatible_hypothesis" and conflict["remaining_hypotheses"] == []
            assert set(conflict["conflicting_subset"]) == {first, second, third}
            assert "plans" not in conflict

        before = cli(lab, "snapshot", "Before replacing the observation")
        study["search_head"] = before
        configure()
        check_joint()
        capture("correction", "The shade was left partly open", inputs=[link("target", source)])
        study["search_head"] = cli(lab, "snapshot", "After correcting the observation")
        configure()
        assert jointly(first, second)["blocked_results"] == {second: {"state": "basis_needs_review"}}
        study["search_head"] = before
        configure()
        check_joint()
        del study["search_head"]
        configure()

        other_scope, _ = result("Reading from the neighbouring room", {computer, heating}, method_scope="Another room.")
        other_set, _ = result("Reading under a narrower explanation set", {heating}, candidates=(computer, heating))
        study["search_head"] = cli(lab, "snapshot", "With the alternatives for different scopes")
        configure()
        assert jointly(first, other_scope)["state"] == "incomparable_results"
        assert jointly(first, other_set)["state"] == "incomparable_results"
        assert "distinct result IDs" in value(env, "inspect_research", binding_token=token, record_id=question,
                                             view="question", include_workflow=True, focus_results=[first, first], error=True)
    print("PASS: combined observations change follow-up selection, with a smallest conflict and bounded evidence checks.")


def shared_source_lineage():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        lab, work, cfg = (root / name for name in ("lab", "work", "config.json"))
        initialize(lab)
        work.mkdir()
        study = {"workspace": str(work), "lab": str(lab)}

        def configure():
            cfg.write_text(json.dumps({"nao": str(NAO), "projects": {"study": study}}), encoding="utf-8")

        configure()
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
        token, _ = prompt(env, work, "lineage", "research")

        def record(category, title, *, sources=(), **kw):
            return value(env, "capture_research", binding_token=token, category=category, title=title,
                         summary=title, sources=list(sources), **kw)["local_record"]

        question = record("question", "Did the archive's later opening improve public access?")
        context = link("question", question)
        plan = record("method", "Compare the declared evidence", inputs=[context])
        alternative = record("method", "Read the evidence as a historical account", inputs=[context])
        source = record("observation", "Attendance register", sources=["Original register"])
        manual = record("observation", "Shared reference for terminology", sources=["Editorial glossary"])
        independent = record("observation", "Separately collected interview notes", sources=["New interviews"])
        followup = record("observation", "Attendance from a separate sample", sources=["Separately sampled register"])
        left = record("observation", "First register extract", inputs=[link("source-input", source, coverage={
            "profile": "table-rows", "selector": {"ranges": [[0, 3]]},
        })])
        right = record("observation", "Second register extract", inputs=[link("source-input", source, coverage={
            "profile": "table-rows", "selector": {"ranges": [[3, 5]]},
        })])
        evaluation = {"outcome": "descriptive", "basis": "The material concerns use of the archive.",
                      "limits": "The finding applies to the evidence named in the analysis."}

        def result(title, evidence, *, method=plan, extra=()):
            return record("result", title, inputs=[context, link("plan", method), link("evidence", evidence),
                                                   link("references", manual), *extra], evaluation=evaluation)

        a = result("Finding from the first extract", left)
        b = result("Finding from the second extract", right, method=alternative)
        c = result("Finding from independently collected notes", independent)
        prior = result("Earlier finding from the same register", source)

        def graph(include_workflow=True):
            return value(env, "inspect_research", binding_token=token, record_id=question, view="question",
                         include_workflow=include_workflow)

        def shared(report):
            return {source: set(group["evaluations"]) for group in report.get("shared_evidence", [])
                    for source in group["evidence"]}

        assert graph()["study_analysis"]["status"] == "needs_evidence"
        before = cli(lab, "snapshot", "Before the new analysis")
        study["search_head"] = before
        configure()
        assert shared(graph()) == {source: {a, b, prior}}
        assert "shared_evidence" not in graph(False)
        successor = result("Revised finding using a different sample", followup, extra=[link("previous-version", prior)])
        study["search_head"] = cli(lab, "snapshot", "With the new analysis")
        configure()
        current = graph()
        assert shared(current) == {source: {a, b}}
        assert {c, successor} <= {row["record_id"] for row in current["records"]}
        study["search_head"] = before
        configure()
        assert shared(graph()) == {source: {a, b, prior}}

        path = root / "native.json"

        def put(kind, title, scope="study", fields=None, inputs=()):
            path.write_text(json.dumps({"kind": kind, "subject": title, "scope": scope, "fields": fields or {},
                                        "inputs": inputs}), encoding="utf-8")
            return cli(lab, "put", path)

        manuscript = put("occurrence", "Original manuscript")
        copy_1 = put("derivation", "First transcription", inputs=[link("manuscript", manuscript)])
        copy_2 = put("derivation", "Second transcription", inputs=[link("manuscript", manuscript)])
        hidden = put("occurrence", "Inaccessible folio", scope="outside")

        def peer_result(title, evidence):
            return put("derivation", title, fields={"evaluation": evaluation},
                       inputs=[context, link("plan", plan), link("evidence", evidence)])

        peer_a = peer_result("Assessment of the first transcription", copy_1)
        peer_b = peer_result("Assessment of the second transcription", copy_2)
        peer_result("Assessment using restricted material", hidden)
        study["search_head"] = cli(lab, "snapshot", "After the new and external analyses")
        configure()
        pinned = graph()
        assert shared(pinned) == {source: {a, b}, manuscript: {peer_a, peer_b}}, pinned
        assert "shared_evidence_incomplete" in pinned["coverage_reasons"]
        assert pinned["limited_coverage"] and hidden not in json.dumps(pinned)
    print("PASS: common recorded sources across distinct analyses, audit history, and scoped coverage.")


def pinned_input_scope():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        lab, work, cfg, source = (root / name for name in ("lab", "work", "config.json", "source.json"))
        work.mkdir()
        initialize(lab)

        def put(scope):
            source.write_text(json.dumps({"scope": scope, "kind": "occurrence", "subject": "Independent reading",
                                          "fields": {"summary": "The original instrument reading."}, "inputs": []}))
            return cli(lab, "put", source)

        local, peer = put("study"), put("peer")
        project = {"workspace": str(work), "lab": str(lab), "search_head": cli(lab, "snapshot", "Both scopes")}
        settings = {"nao": str(NAO), "projects": {"study": project}}
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))

        def configure():
            cfg.write_text(json.dumps(settings))

        configure()
        token, _ = prompt(env, work, "scope", "write")

        def inspect(record):
            return call(env, "inspect_research", binding_token=token, record_id=record, view="record")

        def cite(record, title):
            return call(env, "capture_research", binding_token=token, category="observation", title=title,
                        summary="Checked the source observation.", sources=[], inputs=[link("evidence", record)])

        assert not inspect(local)["isError"] and not cite(local, "Default scope")["isError"]
        assert inspect(peer)["isError"] and cite(peer, "Wrong scope")["isError"]
        project["search_scope"] = ""
        configure()
        for reply in (inspect(local), cite(local, "Invalid scope")):
            assert reply["isError"] and "search_scope" in reply["content"][0]["text"]
        project["search_scope"] = "peer"
        configure()
        assert inspect(local)["isError"] and cite(local, "Excluded by explicit scope")["isError"]
        assert inspect(peer)["isError"] is False
        accepted = cite(peer, "Explicit scope")
        assert not accepted["isError"] and json.loads(accepted["content"][0]["text"])["local_record"]

        # Revoke the scope after the tool selected it and before it reads the document.
        wrapper = instrument_cli(root / "revoke.py", "import json, sys\nfrom pathlib import Path\n"
            "if sys.argv[3:4] == ['show']:\n"
            f"    config = Path({str(cfg)!r})\n"
            "    settings = json.loads(config.read_text())\n"
            "    settings['projects']['study']['search_scope'] = 'study'\n"
            "    config.write_text(json.dumps(settings))\n")
        settings["nao"] = str(wrapper)
        configure()
        revoked = cite(peer, "Scope revoked during read")
        assert revoked["isError"] and "changed while the query was running" in revoked["content"][0]["text"]
        recent = value(env, "lookup_research", binding_token=token, limit=10)
        assert [row["title"] for row in recent["records"]] == ["Explicit scope", "Default scope"]
    print("PASS: typed inputs and reads share snapshot validation and reject revoked scope.")


def span(start, end):
    return {"profile": "instrument-time", "selector": {
        "start": start, "end": end, "time_basis": "sample-clock", "mode": "axial",
    }}


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        lab, workspace, other = root / "lab", root / "work", root / "other"
        initialize(lab)
        workspace.mkdir()
        other.mkdir()
        config = root / "config.json"
        study = {"workspace": str(workspace), "lab": str(lab)}
        settings = {"nao": str(NAO), "projects": {"study": study, "foreign": {"workspace": str(other), "lab": str(lab)}}}

        def configure():
            config.write_text(json.dumps(settings))

        configure()
        env = {**os.environ, "NAOME_CODEX_CONFIG": str(config), "NAOME_CODEX_STATE": str(root / "journal.sqlite")}
        token, _ = prompt(env, workspace, "graph", "one")

        def record(category, title, **extra):
            receipt = value(env, "capture_research", binding_token=token, category=category, title=title,
                            summary=title, sources=extra.pop("sources", []), **extra)
            assert receipt["local_record"] and receipt["pending_local"] == 0, receipt
            return receipt["local_record"]

        def inspect(identifier, view="record"):
            return value(env, "inspect_research", binding_token=token, view=view, record_id=identifier)

        q = record("question", "Does the detector drift?")
        plan = record("method", "Compare two positions")
        hook = {"hook_event_name": "PostToolUse", "cwd": str(workspace), "session_id": "graph", "turn_id": "one",
                "tool_name": "instrument", "tool_use_id": "readout", "tool_input": {},
                "tool_response": {"exit_code": 0, "reading": "sensitive raw trace"}}
        message = invoke(env, "hook", hook)["hookSpecificOutput"]["additionalContext"]
        event = re.search(r"NAOME observation (1:\d:[a-f0-9]{64})", message)[1]
        assert "sensitive raw trace" not in json.dumps(inspect(event))
        assert {e["role"]: e["target"] for e in inspect(event)["inputs"]} == {"question": q, "plan": plan}

        source = record("observation", "Original detector log", inputs=[link("evidence", event)])
        reading = {"gauge": "A", "positions": [-1, 12], "mode": "axial", "event": 12, "unit": "um", "source": "log"}
        def measure(title, extent, data):
            return record("measurement", title, measurement=data, inputs=[link("source-input", source, coverage=extent)])

        measured = measure("Axial displacement", span(10, 15), reading)
        outside = measure("Later temperature", span(20, 30), {"quantity": "temperature", "value": 21.5, "unit": "degC"})
        def displacement(error=False):
            return value(env, "capture_research", error=error, binding_token=token, category="claim", sources=[],
                         assertion={"difference_above": 12, "unit": "um"}, inputs=[link("reading", measured)])
        initial = displacement()
        assert initial["review"]["assessment"]["standing"] == "supported", initial
        claim = initial["local_record"]
        verification = record("observation", "Checked the transcription", sources=["Instrument readback"])
        old_head = cli(lab, "snapshot", "Before correction")
        notice = record("correction", "Samples in the first interval were transcribed incorrectly",
                        inputs=[link("source-version", source), link("evidence", verification)], coverage=span(11, 13))
        generic = record("correction", "Clarify the earlier wording", inputs=[link("target", claim)], sources=["Review note"])
        live = inspect(measured)
        assert live["measurement"] == reading and live["dependents"][0]["record_id"] == claim
        assert inspect(claim)["review"]["state"] == "needs_review"
        assert notice in inspect(claim)["review"]["notices"]
        assert inspect(notice)["coverage"] == span(11, 13)
        assert inspect(generic)["inputs"] == [link("target", claim)]
        recent = call(env, "show_research", binding_token=token, limit=10)
        measurement_card = recent["_meta"]["naome/research-details"][measured]
        assert measurement_card["measurement"] == reading
        assert measurement_card["measurement_display"] == {"positions": ["-1", "12"], "unit": "um"}

        foreign_token, _ = prompt(env, other, "foreign-chat", "one")
        foreign = value(env, "capture_research", binding_token=foreign_token, category="question",
                        title="Foreign question", summary="Private study", sources=[])["local_record"]
        assert "readable record" in value(env, "capture_research", error=True, binding_token=foreign_token,
                                          category="hypothesis", title="Cross-project reference", summary="Private finding",
                                          sources=[], inputs=[link("references", q)])
        foreign_ref = value(env, "capture_research", binding_token=foreign_token, category="hypothesis",
                            title="Foreign result", summary="Private finding",
                            sources=[], inputs=[link("references", foreign)])["local_record"]
        assert foreign_ref
        local = inspect(q, "question")
        assert local["source"] == "codex_archive_receipts" and "head" not in local
        assert local["limited_coverage"] and "codex_receipts_only" in local["coverage_reasons"]
        rows = {row["record_id"]: row for row in local["records"]}
        assert local["records"][0]["record_id"] == q
        assert {q, plan, measured, claim} <= rows.keys()
        assert rows[plan]["inputs"] == [link("question", q)]
        assert rows[claim]["review"]["state"] == "needs_review"
        assert event not in json.dumps(local) and foreign_ref not in json.dumps(local)
        assert {notice, generic}.isdisjoint(rows)
        no_snapshot_card = call(env, "show_research", binding_token=token, view="question", record_id=q)
        assert not no_snapshot_card["isError"] and no_snapshot_card["structuredContent"] == local
        content = no_snapshot_card["_meta"]["naome/question-content"]
        assert content[q]["summary"] == "Does the detector drift?"
        assert content[measured]["measurement"] == {"positions": ["-1", "12"], "unit": "um"}
        invalid_question = call(env, "show_research", binding_token=token, view="question", record_id=foreign)
        assert invalid_question["isError"] and foreign not in json.dumps(invalid_question)
        study["search_scope"] = "foreign"
        configure()
        assert value(env, "inspect_research", error=True, binding_token=token, view="question", record_id=q)
        del study["search_scope"]
        configure()
        for invalid in [
            {"category": "claim", "inputs": [link("question", q)]},
            {"category": "claim", "inputs": [link("source-input", q)]},
            {"category": "claim", "inputs": [link("reading", q)]},
            {"category": "claim", "inputs": [link("evidence", foreign)]},
            {"category": "correction", "inputs": [link("source-version", source)]},
            {"category": "measurement", "measurement": {"value": True, "unit": "s", "quantity": "duration"}},
            {"category": "observation", "inputs": [link("source-input", source, coverage=span(15, 10))]},
        ]:
            assert value(env, "capture_research", error=True, binding_token=token, title="Invalid",
                         summary="Rejected", sources=["Fixture"], **invalid)

        # A foreign record can point at a publicized ID in the same physical archive.
        document = root / "foreign.json"
        document.write_text(json.dumps({"kind": "claim", "subject": "Secret claim", "scope": "foreign",
                                        "fields": {}, "inputs": [link("question", q), link("reading", measured)]}))
        foreign_claim = cli(lab, "put", document)
        reason = "Several early samples were duplicated during transcription."
        document.write_text(json.dumps({"kind": "notice", "subject": "Correction to earlier samples", "scope": "study",
                                        "fields": {"action": "correct-input", "summary": "  ", "reason": reason},
                                        "inputs": [link("target", foreign)]}))
        peer_notice = cli(lab, "put", document)
        head = cli(lab, "snapshot", "With correction", "--parent", old_head)
        study["search_head"] = head
        configure()
        graph = inspect(q, "question")
        ids = {item["record_id"] for item in graph["records"]}
        assert {q, plan, event, source, measured, outside, claim, notice} <= ids, graph
        assert graph["limited_coverage"] and "scope_filtered" in graph["coverage_reasons"]
        assert foreign_claim not in json.dumps(graph) and graph["source"] == "protocol_snapshot"
        notice_card = call(env, "show_research", binding_token=token, record_id=peer_notice)
        assert not notice_card["isError"] and notice_card["structuredContent"]["summary"] == reason
        assert notice_card["_meta"]["naome/research-block"]["summary"] == reason
        impact = inspect(notice, "impact")
        assert impact["advisory"] and measured in impact["by_kind"]["occurrence"] and claim in impact["by_kind"]["claim"]
        assert outside in impact["outside_scope"]["occurrence"] and foreign_claim not in json.dumps(impact)
        assert impact["limited_coverage"] and impact["head"] == head
        assert value(env, "inspect_research", error=True, binding_token=token, view="question", record_id=foreign)
        assert cli(lab, "show", head, measured)["fields"]["positions"] == [-1, 12]
        assert cli(lab, "show", head, notice)["kind"] == "notice"
        study["search_head"] = old_head
        configure()
        assert notice not in json.dumps(inspect(q, "question"))
        assert value(env, "inspect_research", error=True, binding_token=token, view="impact", record_id=notice)

        # A later question, a repeated callback and an offline retry keep their original context.
        assert displacement()["local_record"] == claim
        other_q = record("question", "Second question")
        assert invoke(env, "hook", hook)["hookSpecificOutput"]["additionalContext"] == message
        assert "correction" in displacement(error=True)
        settings["nao"] = str(root / "absent")
        configure()
        deferred = value(env, "capture_research", binding_token=token, category="claim", title="Queued claim",
                         summary="One supporting observation.", inputs=[link("occurrence", source)], sources=[])
        assert not deferred["local_record"] and deferred["pending_local"] == 1
        del study["search_head"]
        configure()
        waiting = inspect(other_q, "question")
        assert [row["record_id"] for row in waiting["records"]] == [other_q]
        assert "Queued claim" not in json.dumps(waiting)
        study["search_head"] = old_head
        settings["nao"] = str(NAO)
        configure()
        token, _ = prompt(env, workspace, "graph", "two")
        last = value(env, "lookup_research", binding_token=token, detail="full")["records"][0]
        assert last["title"] == "Queued claim" and link("question", other_q) in last["inputs"]
        method = record("method", "New turn without an active question")
        assert not inspect(method)["linked_records"]
        print("PASS: typed research, background hook context, measurements, claims, correction impact, scope and replay.")


def predecessor_tasks():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        lab, work, cfg = (root / name for name in ("lab", "work", "config.json"))
        initialize(lab)
        work.mkdir()
        document = root / "record.json"

        def put(kind, title, fields, inputs=(), scope="study"):
            document.write_text(json.dumps({"kind": kind, "subject": title, "scope": scope,
                                            "fields": fields, "inputs": inputs}), encoding="utf-8")
            return cli(lab, "put", document)

        question_summary = "Establish the opening date from the original local register."
        question = put("question", "When did the bridge open?", {"summary": question_summary})
        claim = put("claim", "Opening date", {"predicate": "historical-attribution"}, [link("question", question)])
        profile = put("profile", "Archive dating", {
            "predicate": "historical-attribution", "polarity": "pro", "reviewer_role": "archivist",
            "criteria": {"dating": "Check the date"},
        }, scope="reviewed-warrant")
        policy = put("policy", "Assessment rules", {"keys": {}, "acquisition_basis": "admitted-custody",
                     "source_required_for": ["historical-attribution"]},
                     [link("warrant-profile", profile)], scope="research-policy")
        argument = put("argument", "Opening date", {"method": "reviewed-warrant"},
                       [link("claim", claim), link("warrant-profile", profile)])
        first_head = cli(lab, "snapshot", "Before reassessment")
        document.write_text(json.dumps({"target": claim, "policy": policy, "arguments": [argument], "budget": 32}))
        prior = cli(lab, "assess", first_head, document)
        task = {"code": "review-criterion", "message": "missing review for dating", "argument": argument}
        assert any(t["key"]["code"] == task["code"] and t["message"] == task["message"]
                   for t in prior["receipt"]["open_tasks"]), prior
        old_pin = cli(lab, "snapshot", "Prior assessment only")
        for i in range(32):
            put("occurrence", f"Other evidence {i}", {"number": i})
        reassessment_head = cli(lab, "snapshot", "Broader evidence")
        successor = cli(lab, "reassess", prior["id"], "--head", reassessment_head)
        assert any(t["message"] == task["message"] for t in successor["carried_open_tasks"]), successor
        assert all(t["message"] != task["message"] for t in successor["receipt"]["open_tasks"]), successor
        conclusion = "The available register mentions the bridge but gives no opening date."
        result = put("derivation", "What the register says", {"summary": conclusion}, [link("question", question)])
        pin = cli(lab, "snapshot", "Both assessments")
        settings = {"nao": str(NAO), "projects": {"study": {"workspace": str(work), "lab": str(lab), "search_head": pin}}}
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))

        def configure():
            cfg.write_text(json.dumps(settings), encoding="utf-8")

        configure()
        token, _ = prompt(env, work, "reassessment", "question")
        args = {"binding_token": token, "record_id": question, "view": "question"}
        graph = value(env, "inspect_research", **args)
        rows = {row["record_id"]: row for row in graph["records"]}
        assert "carried_open_tasks" not in rows[prior["id"]]
        assert rows[successor["id"]]["reassessed_from"] == prior["id"]
        assert task in rows[successor["id"]]["carried_open_tasks"]
        assert task["message"] not in rows[successor["id"]].get("open_checks", [])
        assert profile not in json.dumps(graph)
        shown = call(env, "show_research", **args)
        assert not shown["isError"] and shown["structuredContent"] == graph
        card_reply = json.loads(shown["content"][0]["text"])
        assert card_reply == {"project": "study", "lab": "default", "record_id": question, "title": "When did the bridge open?",
                              "view": "question", "source": "protocol_snapshot", "scope": "study", "head": pin,
                              "limited_coverage": graph["limited_coverage"], "coverage_reasons": graph["coverage_reasons"]}
        assert shown["_meta"]["naome/question-content"] == {
            question: {"summary": question_summary}, result: {"summary": conclusion},
        }

        settings["projects"]["study"]["search_head"] = old_pin
        configure()
        assert successor["id"] not in json.dumps(value(env, "inspect_research", **args))

        # Bound only the native question walk. The live CLI still reads the approved snapshot.
        bounded = instrument_cli(root / "bounded.py", "import sys\n"
            "if sys.argv[3:4] == ['question']:\n"
            "    sys.argv[sys.argv.index('--budget') + 1] = '1'\n")
        settings["nao"] = str(bounded)
        # Multiple candidates at the question make a budget of one incomplete.
        put("plan", "Second plan", {}, [link("question", question)])
        put("plan", "Third plan", {}, [link("question", question)])
        settings["projects"]["study"]["search_head"] = cli(lab, "snapshot", "More question candidates")
        configure()
        partial = value(env, "inspect_research", **args)
        assert partial["limited_coverage"] and "candidate_budget" in partial["coverage_reasons"], partial
        print("PASS: native question coverage causes and carried predecessor tasks survive the scoped MCP and card views.")


if __name__ == "__main__":
    main()
    predecessor_tasks()
    pinned_input_scope()
    workflow_records()
    discriminating_tests()
    if NETWORK:
        follow_up_selection()
        joint_follow_up_selection()
        shared_source_lineage()
    else:
        print("Set NAOME_CODEX_NETWORK to the Network executable for the shared analysis tests.")
