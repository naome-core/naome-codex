"""Project a Protocol question report into the authorized scope for reads and cards."""

import re

from evidence import ID
from protocol_cli import DeliveryError

LIMIT = 64
TASK_LIMIT = 16
RECORD_REFERENCE = re.compile(r"1:[012]:[0-9a-f]{64}")
NATIVE_COVERAGE_REASONS = {
    "candidate_budget", "record_budget", "dependency_budget", "byte_budget", "unavailable_record", "unavailable_input",
    "relation_unknown",
}


def matches_scope(hit, scope):
    return (isinstance(hit, dict) and hit.get("scope") == scope
            and isinstance(hit.get("id"), str) and ID.fullmatch(hit["id"]))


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
               "text": record.get("text"), "inputs": links}
        for name in ("authored_text", "execution_status", "chunk_availability", "assessment_status", "reported_standing",
                     "open_checks", "judgment", "synthesis", "interpretations", "assessment_scope", "open_tasks"):
            if record.get(name) is not None:
                row[name] = record[name]
        if record.get("readback_attestations"):
            signatures = [sig for sig in record["readback_attestations"] if sig["id"] in ids]
            if signatures:
                row["readback_attestations"] = signatures
            if len(signatures) != len(record["readback_attestations"]):
                reasons.add("linked_records_omitted")
        if record["kind"] == "assessment":
            successors = record.get("visible_reassessments", [])
            if successors:
                row["visible_reassessments"] = [ref for ref in successors if ref in assessments]
                if len(row["visible_reassessments"]) != len(successors):
                    reasons.add("reassessment_omitted")
                    row["reassessment_omitted"] = True
            predecessor = (record.get("assessment_scope") or {}).get("reassessed_from")
            tasks = record.get("carried_open_tasks") or []
            if predecessor in assessments:
                row["reassessed_from"] = predecessor
                if tasks:
                    row["carried_open_tasks"] = [carried_task(task, ids) for task in tasks[:TASK_LIMIT]]
                if len(tasks) > TASK_LIMIT:
                    reasons.add("task_limit")
            elif predecessor:
                reasons.add("predecessor_omitted")
        row = scoped_data(row, ids)
        rows.append(row)
    return {"records": rows, "limited_coverage": bool(reasons), "coverage_reasons": sorted(reasons),
            **{name: report[name] for name in ("relation_operations", "relation_problems") if name in report}}


def carried_task(task, visible):
    key = task["key"]
    return {"code": key["code"], "message": scoped_text(task["message"], visible),
            **{name: key[name] for name in ("argument", "condition") if key.get(name) in visible}}


def scoped_text(text, visible):
    return RECORD_REFERENCE.sub(lambda match: match[0] if match[0] in visible else "[unavailable record]", text)


def scoped_data(value, visible):
    # Typed outputs can contain references in nested values and map keys.
    # Archive-wide inspection returns the original, unprojected Protocol report.
    if isinstance(value, dict):
        return {key: scoped_data(item, visible) for key, item in value.items() if scoped_text(key, visible) == key}
    if isinstance(value, list):
        return [scoped_data(item, visible) for item in value]
    return scoped_text(value, visible) if isinstance(value, str) else value
