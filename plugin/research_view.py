"""Read acknowledged work in progress and scoped native research reports."""

import json
import re
import time

from archive_search import RECEIPT_SOURCE, TIMEOUT, matches_scope, recheck_evidence, recheck_read, search_runtime
from claim_review import live_impact, review
from evidence import (
    DESIGN, EVALUATION, ID, RECORD_ID, contrast_hypotheses,
    plan_contrast, question_targets, reading_value, record_details, workflow_value,
)
from journal import CONFIRMED_RESEARCH, CONFIRMED_RESEARCH_FILTER
from network_study import StudyUnavailable, study_report
from protocol_cli import DeliveryError, archive_file
from research_card import measurement_display, research_text, summary_preview

LIMIT = 64
TASK_LIMIT = 16
CARD_TEXT_LIMIT = 8
WORKFLOW_READ_LIMIT = 16
WORKFLOW_TEXT_LIMIT = 12_000
FOLLOW_UP_RESULT_LIMIT = 6
WORKFLOW_FIELDS = {"plan": ("design", DESIGN), "derivation": ("evaluation", EVALUATION)}
CARD_TEXT_KINDS = ("question", "closure", "derivation", "claim", "notice", "occurrence", "plan")
RECORD_REFERENCE = re.compile(r"1:[012]:[0-9a-f]{64}")
NATIVE_COVERAGE_REASONS = {
    "candidate_budget", "record_budget", "dependency_budget", "byte_budget", "unavailable_record", "unavailable_input",
}
RECEIPT_DESTINATION = (" CROSS JOIN binding b ON b.session=e.session "
                       "WHERE b.project=? AND b.lab=? AND e.record IS NOT NULL")


def receipt_dependents(db, target, identifier, *, include_details):
    source = (" FROM (SELECT DISTINCT owner FROM journal_link WHERE target=?) links "
              "CROSS JOIN entry e ON e.record=links.owner" + RECEIPT_DESTINATION)
    args = (identifier, target["project"], target["lab"])
    if not include_details:
        # A summary needs only the truncation signal, so earlier records need no ordering or decoding.
        overflow = db.execute("SELECT 1" + source + " LIMIT 1 OFFSET ?", (*args, LIMIT)).fetchone()
        return {"limited_coverage": overflow is not None}
    incoming = db.execute("SELECT e.record,e.document" + source + " ORDER BY e.rowid DESC LIMIT ?",
                          (*args, LIMIT + 1)).fetchall()
    dependents = []
    for row in incoming[:LIMIT]:
        citing = json.loads(row["document"])
        dependents.append({"record_id": row["record"], "kind": citing["kind"], "title": citing["subject"],
                           "roles": sorted({edge["role"] for edge in citing["inputs"] if edge["target"] == identifier})})
    return {"dependents": dependents, "limited_coverage": len(incoming) > LIMIT}


def receipt_view(bridge, target, identifier, *, journal_only=False, include_dependents=True):
    args = (target["project"], target["lab"])
    with bridge.open() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT e.document,e.captured_at FROM entry e" + RECEIPT_DESTINATION + " AND e.record=? LIMIT 1",
                         (*args, identifier)).fetchone()
        if row is None:
            return None
        related = receipt_dependents(db, target, identifier, include_details=include_dependents)
        document = json.loads(row["document"])
        status = {}
        if document["kind"] == "claim":
            snapshot = None if journal_only else bridge.pinned_evidence(target)
            status["review"] = review(bridge, db, target, identifier, document, snapshot)
    return {"source": RECEIPT_SOURCE, "kind": document["kind"], "title": document["subject"],
            "fields": document["fields"], **status, **record_details(document), **related,
            "captured_at": row["captured_at"].replace(" ", "T") + "Z"}


def snapshot_record(pinned, identifier):
    document = pinned.document(identifier) if pinned else None
    if not document:
        return None
    links = document["inputs"]
    visible = [edge for edge in links[:LIMIT] if pinned.document(edge["target"])]
    return {"source": "protocol_snapshot", "head": pinned.head, "scope": pinned.scope,
            "kind": document["kind"], "title": document["subject"], "fields": document["fields"],
            "inputs": visible, "linked_records": list(dict.fromkeys(edge["target"] for edge in visible)),
            "limited_coverage": len(visible) != len(links)}


def exact_search_record(bridge, target, arguments, session, report):
    identifier = report["hits"][0]["record_id"]
    snapshot = bridge.configured_snapshot(target)
    if report.get("source") == RECEIPT_SOURCE:
        data = receipt_view(bridge, target, identifier, journal_only=True, include_dependents=False)
    else:
        data = snapshot_record(bridge.pinned_evidence(target), identifier)
    if data is None:
        raise DeliveryError("The record could no longer be read in the selected search source.")
    selected = recheck_read(target, arguments, session, snapshot)
    return {"project": selected["project_name"], "lab": selected["lab_name"], "record_id": identifier,
            "view": "record", "scope": report["scope"], **data}


def question_view(report, root, head, scope):
    if report.get("question") != root or report.get("head") != head:
        raise DeliveryError("NAOME returned a different question or snapshot.")
    records = report["records"]
    if not any(row["id"] == root and row["scope"] == scope and row["kind"] == "question" for row in records):
        raise ValueError("The question is unavailable in the approved scope.")
    visible = [r for r in records if matches_scope(r, scope)]
    reasons = {reason for reason in report.get("coverage_reasons", ()) if reason in NATIVE_COVERAGE_REASONS}
    if report["limited_coverage"] and not reasons:
        reasons.add("protocol_limited")
    if len(visible) < len(records):
        reasons.add("scope_filtered")
    if len(visible) > LIMIT:
        reasons.add("display_limit")
    # Always include the question in a truncated view.
    visible.sort(key=lambda row: row["id"] != root)
    visible = visible[:LIMIT]
    ids = {r["id"] for r in visible}
    assessments = {r["id"] for r in visible if r["kind"] == "assessment"}
    rows = []
    for record in visible:
        links = [edge for edge in record["links"] if edge["target"] in ids]
        if len(links) != len(record["links"]):
            reasons.add("linked_records_omitted")
        row = {"record_id": record["id"], "kind": record["kind"], "title": record["subject"],
               "text": record.get("text"), "inputs": links,
               **{k: record[k] for k in ("selection_status", "reported_standing", "open_checks") if record.get(k)}}
        tasks = record.get("carried_open_tasks")
        if record["kind"] == "assessment" and tasks:
            predecessor = (record.get("assessment_scope") or {}).get("reassessed_from")
            if predecessor in assessments:
                row["reassessed_from"] = predecessor
                row["carried_open_tasks"] = [carried_task(task, ids) for task in tasks[:TASK_LIMIT]]
                if len(tasks) > TASK_LIMIT:
                    reasons.add("task_limit")
            else:
                reasons.add("predecessor_omitted")
        rows.append(row)
    return {"records": rows, "limited_coverage": bool(reasons), "coverage_reasons": sorted(reasons)}


def carried_task(task, visible):
    key = task["key"]
    return {"code": key["code"], "message": scoped_text(task["message"], visible),
            **{name: key[name] for name in ("argument", "condition") if key.get(name) in visible}}


def scoped_text(text, visible):
    return RECORD_REFERENCE.sub(lambda match: match[0] if match[0] in visible else "[unavailable record]", text)


def scoped_contrast(document, visible, read_document):
    contrast = plan_contrast(document)
    if (contrast and contrast["predictions"].keys() <= visible
            and contrast_hypotheses(contrast["predictions"], question_targets(document), read_document)):
        return contrast
    return None


def apply_study(report, rows, question, focuses, config, archive, head, read_document):
    if head is None:
        report["study_analysis"] = {"status": "needs_evidence", "open": [{"code": "study_snapshot_required"}]}
        if focuses:
            report["test_selection"] = {"state": "study_snapshot_required"}
        return
    request = {"head": head, "question": question, "focus_results": list(focuses)}
    try:
        analysis = study_report(config, request, archive)
    except StudyUnavailable:
        report["limited_coverage"] = True
        report["coverage_reasons"].append("workflow_analysis_unavailable")
        if focuses:
            basis = {"basis_result": focuses[0]} if len(focuses) == 1 else {"basis_results": list(focuses)}
            report["test_selection"] = {**basis, "state": "analysis_unavailable"}
        return
    report["study_analysis"] = {key: analysis[key] for key in ("status", "basis", "open")}
    if analysis["status"] == "needs_evidence":
        report["limited_coverage"] = True
        report["coverage_reasons"].append("study_evidence_incomplete")
    visible = {record["record_id"] for record in report["records"]}
    highlights = {key: analysis.get(key) for key in ("plans", "evaluations", "shared_evidence", "test_selection")}
    if set(RECORD_REFERENCE.findall(json.dumps(highlights))) - visible:
        report["limited_coverage"] = True
        report["coverage_reasons"].append("analysis_outside_visible_scope")
        return
    for field, result_key in (("plans", "discrimination"), ("evaluations", "contrast_check")):
        for identifier, result in analysis.get(field, {}).items():
            if identifier in rows:
                rows[identifier][result_key] = result
    for identifier, result in analysis.get("evaluation_reviews", {}).items():
        if identifier not in rows or "evaluation" not in rows[identifier]:
            continue
        notices = [notice for notice in result["notices"]
                   if (read_document(notice) or {}).get("kind") == "notice"]
        limited = result["limited_coverage"] or len(notices) != len(result["notices"])
        state = "incomplete" if result["notices"] and not notices else result["state"]
        rows[identifier]["evidence_review"] = {
            "state": state, "notices": notices, "limited_coverage": limited,
        }
        if limited:
            report["limited_coverage"] = True
            if "evaluation_review_incomplete" not in report["coverage_reasons"]:
                report["coverage_reasons"].append("evaluation_review_incomplete")
    if analysis.get("shared_evidence"):
        report["shared_evidence"] = analysis["shared_evidence"]
    if analysis.get("shared_evidence_incomplete"):
        report["limited_coverage"] = True
        report["coverage_reasons"].append("shared_evidence_incomplete")
    if analysis.get("test_selection") is not None:
        report["test_selection"] = analysis["test_selection"]


def add_workflow(report, root, load_documents, read_record, config, archive, focuses=(), *, head=None):
    records = report["records"]
    visible = {row["record_id"] for row in records}
    candidates = {row["record_id"]: row for row in records if row["kind"] in WORKFLOW_FIELDS
                  and any(edge["role"] == "question" and edge["target"] == root for edge in row["inputs"])}
    predecessors = {}
    for identifier, row in candidates.items():
        for edge in row["inputs"]:
            previous = candidates.get(edge["target"])
            if edge["role"] == "previous-version" and previous and previous["kind"] == row["kind"]:
                predecessors.setdefault(edge["target"], []).append(identifier)
    preferred = sorted(candidates, key=lambda identifier: (identifier not in focuses, identifier in predecessors,
                                                           candidates[identifier]["kind"] == "plan"))
    ordered = dict.fromkeys(identifier for identifier in focuses if identifier in candidates)
    for identifier in preferred:
        ordered[identifier] = None
        # A current evaluation needs the exact plan that set its criterion, even if the plan was later revised.
        for edge in candidates[identifier]["inputs"]:
            if edge["role"] == "plan" and edge["target"] in candidates:
                ordered[edge["target"]] = None
    text_remaining = WORKFLOW_TEXT_LIMIT
    incomplete = len(ordered) > WORKFLOW_READ_LIMIT
    contrast_incomplete = False
    selected = list(ordered)[:WORKFLOW_READ_LIMIT]
    structured = False
    documents = load_documents(selected) if selected else {}

    def read_document(identifier):
        if identifier not in documents:
            documents[identifier] = read_record(identifier)
        return documents[identifier]

    for identifier in selected:
        document = read_document(identifier)
        if document is None:
            incomplete = True
            continue
        row = candidates[identifier]
        if document["kind"] != row["kind"] or question_targets(document) != {root}:
            continue
        name, schema = WORKFLOW_FIELDS[row["kind"]]
        details = workflow_value(document["fields"].get(name), schema)
        if details is None:
            continue
        details = {key: scoped_text(value, visible) for key, value in details.items()}
        size = sum(map(len, details.values()))
        if size > text_remaining:
            incomplete = True
            continue
        text_remaining -= size
        row[name] = details
        if identifier in predecessors:
            row["revised_by"] = sorted(predecessors[identifier])
        if name == "design":
            if "contrast" not in document["fields"]:
                continue
            contrast = scoped_contrast(document, visible, read_document)
            if contrast is None:
                contrast_incomplete = True
                continue
            outcomes = {code: scoped_text(text, visible) for code, text in contrast["outcomes"].items()}
            size = sum(map(len, outcomes.values()))
            if size > text_remaining:
                contrast_incomplete = True
                continue
            text_remaining -= size
            row["contrast"] = {**contrast, "outcomes": outcomes}
            structured = True
            continue

        structured = True
    if incomplete:
        report["limited_coverage"] = True
        report["coverage_reasons"].append("workflow_details_incomplete")
    if contrast_incomplete:
        report["limited_coverage"] = True
        report["coverage_reasons"].append("contrast_check_incomplete")
    if structured or focuses:
        apply_study(report, candidates, root, focuses, config, archive, head, read_document)



def pinned_workflow_documents(db, target, pinned, selected, visible):
    # The native graph already established which exact IDs are readable at this head and scope.
    placeholders = ",".join("?" for _ in visible)
    receipts = db.execute("SELECT e.record,e.document FROM entry e" + RECEIPT_DESTINATION
                          + f" AND e.record IN ({placeholders})", (target["project"], target["lab"], *visible))
    documents = {}
    for identifier, encoded in receipts:
        document = json.loads(encoded)
        if document["scope"] == pinned.scope:
            documents[identifier] = document
    for identifier in selected:
        if identifier not in documents:
            documents[identifier] = pinned.document(identifier)
    return documents


def question_card_content(rows, read_document):
    candidates = [row for row in rows if row["kind"] in CARD_TEXT_KINDS]
    candidates.sort(key=lambda row: CARD_TEXT_KINDS.index(row["kind"]))
    content = {}
    for row in candidates[:CARD_TEXT_LIMIT]:
        identifier = row["record_id"]
        document = read_document(identifier)
        if document is None:
            continue
        display = {}
        text = research_text(document["fields"])
        if text:
            display["summary"] = text
        if row["kind"] == "occurrence":
            try:
                display["measurement"] = measurement_display(reading_value(document))
            except ValueError:
                pass
        if display:
            content[identifier] = display
    return content


def journal_question(bridge, target, root, scope, include_question_content, include_workflow, focuses):
    if scope != target["project"]:
        raise ValueError("No confirmed Codex question at this ID in the selected scope.")
    select = "SELECT e.record, e.document"
    destination = (target["project"], target["lab"])
    reasons = {"codex_receipts_only"}
    with bridge.open() as db:
        db.execute("BEGIN")
        question = db.execute(select + CONFIRMED_RESEARCH + " AND e.record=? LIMIT 1",
                              (*destination, root)).fetchone()
        document = json.loads(question["document"]) if question else None
        if not document or document["kind"] != "question":
            raise ValueError("No confirmed Codex question at this ID in the selected scope.")
        # Walk the link and record indexes before filtering journal destinations.
        related = db.execute(
            select + ", MAX(e.rowid) AS latest FROM "
            "(SELECT owner AS record FROM journal_link WHERE target=? "
            "UNION SELECT target FROM journal_link WHERE owner=?) links "
            "CROSS JOIN entry e ON e.record=links.record CROSS JOIN binding b ON b.session=e.session "
            "WHERE " + CONFIRMED_RESEARCH_FILTER + " AND e.record<>? "
            "GROUP BY e.record ORDER BY latest DESC LIMIT ?",
            (root, root, *destination, root, LIMIT),
        ).fetchall()
        if len(related) == LIMIT:
            reasons.add("display_limit")
        documents = {root: document}
        documents.update((row["record"], json.loads(row["document"])) for row in related[:LIMIT - 1])
        rows = []
        for identifier, doc in documents.items():
            inputs = [edge for edge in doc["inputs"] if edge["target"] in documents]
            if len(inputs) != len(doc["inputs"]):
                reasons.add("linked_records_omitted")
            row = {"record_id": identifier, "kind": doc["kind"], "title": doc["subject"],
                   "text": summary_preview(research_text(doc["fields"])), "inputs": inputs}
            if doc["kind"] == "claim":
                row["review"] = review(bridge, db, target, identifier, doc)
                if row["review"]["limited_coverage"]:
                    reasons.add("claim_review_incomplete")
            rows.append(row)
        report = {"source": RECEIPT_SOURCE, "scope": scope, "records": rows,
                  "limited_coverage": True, "coverage_reasons": sorted(reasons)}
        if include_workflow:
            add_workflow(report, root, lambda identifiers: documents, documents.get,
                         bridge.config, archive_file(target["lab"]), focuses)
    if include_question_content:
        report["card_content"] = question_card_content(rows, documents.get)
    return report


def inspect_research(bridge, binding, arguments, session, *, include_question_content=False, include_dependents=True):
    view = arguments.get("view", "record")
    include_workflow = arguments.get("include_workflow", False)
    if "include_workflow" in arguments and (view != "question" or type(include_workflow) is not bool):
        raise ValueError("Use a boolean include_workflow only with view=question.")
    focus = arguments.get("focus_result")
    if "focus_result" in arguments and (not include_workflow or not isinstance(focus, str)
                                        or re.fullmatch(RECORD_ID, focus) is None):
        raise ValueError("Use a result record ID as focus_result with include_workflow=true.")
    focuses = (focus,) if focus else ()
    if "focus_results" in arguments:
        selected = arguments["focus_results"]
        if (not include_workflow or focus is not None or not isinstance(selected, list)
                or not 2 <= len(selected) <= FOLLOW_UP_RESULT_LIMIT
                or not all(isinstance(item, str) and re.fullmatch(RECORD_ID, item) for item in selected)
                or len(set(selected)) != len(selected)):
            raise ValueError("Use two to six distinct result IDs as focus_results with include_workflow=true and omit focus_result.")
        focuses = tuple(sorted(selected))
    if "tool_call_id" in arguments:
        call_id = arguments["tool_call_id"]
        if (set(arguments) - {"binding_token", "tool_call_id", "view"} or view != "record"
                or not isinstance(call_id, str) or not 0 < len(call_id) <= 180):
            raise ValueError("Use a tool call ID from this chat and lab for a record lookup.")
        with bridge.open() as db:
            rows = db.execute("SELECT DISTINCT record FROM entry WHERE session=? AND record IS NOT NULL "
                              "AND event GLOB 'tool:*' AND json_extract(document,'$.fields.tool_call_id')=? LIMIT 2",
                              (binding["session"], call_id)).fetchall()
        if len(rows) != 1:
            raise ValueError("No unique confirmed tool observation for this ID in the selected chat and lab.")
        arguments = {"binding_token": arguments["binding_token"], "record_id": rows[0][0]}
    root = arguments.get("record_id")
    if (arguments.keys() - {"binding_token", "project", "lab", "record_id", "view", "include_workflow", "focus_result", "focus_results"}
            or view not in ("record", "question", "impact", "live_impact") or not isinstance(root, str) or not ID.fullmatch(root)):
        raise ValueError("Provide a record ID and a supported research view.")
    target = bridge.read_destination(binding, arguments)
    result = {"project": target["project_name"], "lab": target["lab_name"], "record_id": root, "view": view}
    bridge.require_lab(target["lab"])
    if view in ("record", "live_impact"):
        receipt = (receipt_view(bridge, target, root, include_dependents=include_dependents) if view == "record" else
                   {"source": RECEIPT_SOURCE, **live_impact(bridge, target, root)})
        if receipt is None:
            receipt = snapshot_record(bridge.pinned_evidence(target), root)
            if receipt is None:
                raise ValueError("No confirmed receipt or readable record in the approved snapshot and scope.")
        recheck_evidence(bridge, target, arguments, session)
        return {**result, **receipt}

    snapshot = bridge.configured_snapshot(target, required=view != "question")
    head, scope, executable = snapshot
    if head is None:
        data = journal_question(bridge, target, root, scope, include_question_content, include_workflow, focuses)
        recheck_read(target, arguments, session, snapshot)
        return {**result, **data}
    if view == "question":
        native = bridge.call(target["lab"], "question", root, "--head", head, "--budget", "512",
                             executable=executable, timeout=8)
        data = question_view(native, root, head, scope)
        pinned = bridge.pinned_evidence(target)
        with bridge.open() as db:
            for row in data["records"]:
                if row["kind"] != "claim":
                    continue
                identifier = row["record_id"]
                document = pinned.document(identifier)
                if document is None:
                    row["review"] = {"state": "incomplete", "limited_coverage": True,
                                     "basis": "approved_snapshot", "head": head, "scope": scope}
                else:
                    row["review"] = review(bridge, db, target, identifier, document, pinned, historical=True)
                if row["review"]["limited_coverage"] and "claim_review_incomplete" not in data["coverage_reasons"]:
                    data["coverage_reasons"].append("claim_review_incomplete")
                    data["limited_coverage"] = True
            if include_workflow:
                visible = [row["record_id"] for row in data["records"]]
                add_workflow(data, root, lambda selected: pinned_workflow_documents(db, target, pinned, selected, visible),
                             pinned.document, bridge.config, archive_file(target["lab"]), focuses, head=head)
        if include_question_content:
            result["card_content"] = question_card_content(data["records"], pinned.document)
    else:
        session.connect(executable, target, *search_runtime(bridge))
        deadline = time.monotonic() + TIMEOUT

        def scoped_kind(identifier):
            found = session.find(head, scope, identifier, "lexical", 1, deadline)
            return next((hit["kind"] for hit in found["hits"] if matches_scope(hit, scope)
                         and hit["id"] == identifier and hit.get("exact_id") is True), None)

        if scoped_kind(root) != "notice":
            raise ValueError("The approved snapshot has no readable notice at this ID in the selected scope.")
        native = bridge.call(target["lab"], "impact", head, root, "--compact", "--budget", "512",
                             executable=executable, timeout=8)
        if native.get("snapshot") != head or native.get("notice") != root:
            raise DeliveryError("NAOME returned a different notice or snapshot.")
        data = {"limited_coverage": bool(native["frontier"] or native.get("unscanned")), "advisory": True}
        checked = {root: "notice"}
        for group in ("by_kind", "needs_reassessment", "outside_scope"):
            visible = {}
            for kind, identifiers in native.get(group, {}).items():
                for identifier in identifiers:
                    if identifier not in checked:
                        if len(checked) >= LIMIT:
                            data["limited_coverage"] = True
                            continue
                        checked[identifier] = scoped_kind(identifier)
                    if checked[identifier] == kind:
                        visible.setdefault(kind, []).append(identifier)
                    else:
                        data["limited_coverage"] = True
            data[group] = visible
    recheck_read(target, arguments, session, snapshot)
    return {**result, "source": "protocol_snapshot", "head": head, "scope": scope, **data}
