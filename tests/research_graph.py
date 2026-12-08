"""Record and inspect an evolving study through hooks, MCP and the released Protocol CLI."""

import json
import os
import tempfile
from pathlib import Path

from integration import NAO, call, cli, initialize, instrument_cli, invoke, prompt, value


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


def authored_contrasts():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        lab, work, cfg = (root / name for name in ("lab", "work", "config.json"))
        initialize(lab)
        work.mkdir()
        study = {"workspace": str(work), "lab": str(lab)}
        settings = {"nao": str(NAO), "projects": {"study": study}}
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
            assert report["coverage_reasons"] == [], report
            return {row["record_id"]: row for row in report["records"]}

        def check_plans(by_id):
            assert by_id[strong_plan]["contrast"] == contrast
            assert by_id[weak_plan]["contrast"] == weak

        journal = value(env, "inspect_research", binding_token=token, record_id=question, view="question", include_workflow=True)
        assert journal["limited_coverage"] and "codex_receipts_only" in journal["coverage_reasons"]
        check_plans({row["record_id"]: row for row in journal["records"]})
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

        actual = rows()
        check_plans(actual)
        assert actual[strong_plan]["revised_by"] == [new_plan]
        for identifier, code in ((single, "early"), (ambiguous, "early"), (unexpected, "neither")):
            assert actual[identifier]["evaluation"] == {**evaluation, "observed_outcome": code}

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
        assert "contrast" not in forged
    print("PASS: authored contrasts, exact plan revisions and scoped observations.")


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
        assert message == "NAOME journal tool call readout."
        event = value(env, "archive_tool_event", binding_token=token, tool_call_id="readout")["local_record"]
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
        assert invoke(env, "hook", hook)["hookSpecificOutput"]["additionalContext"] == f"NAOME observation {event}."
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
    authored_contrasts()
