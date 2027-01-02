"""Read the source records for selected findings without assigning a scientific verdict."""

from collections import defaultdict
from pathlib import Path

from agent_view import select
from artifact_view import INLINE_BYTES
from claim_review import linked
from connections import connected_origin, corrections, follow_ups, review_at, source_records
from evidence import ID
from local_paths import exchange_path
from protocol_capture import archive_access

MAX_FINDINGS = 8


def evidence_head(db, shared, target, record):
    lab = shared.bridge.configured_lab(target)
    if not archive_access(shared.active) or not archive_access(lab):
        return
    if shared.head or lab["search_head"]:
        return shared.head or lab["search_head"]
    row = db.execute("SELECT e.evidence_head FROM entry e JOIN binding b USING(session) "
                     "WHERE e.record=? AND b.project=? AND b.lab=? AND e.evidence_head IS NOT NULL",
                     (record, target["project"], target["lab"])).fetchone()
    return row[0] if row else None


def comparison_at(db, shared, target, pin, record):
    """Only attribute a calculation to Protocol if this lab recorded the comparison call."""
    row = db.execute(
        "SELECT json_extract(e.document,'$.comparison_rule') FROM entry e JOIN binding b USING(session) "
        "WHERE b.project=? AND b.lab=? AND e.record=? AND e.event GLOB 'protocol:study:*' "
        "AND json_extract(e.document,'$.comparison_rule') IS NOT NULL LIMIT 1",
        (target["project"], shared.directory, record)).fetchone()
    if not row:
        return
    doc = pin.document(record)
    if doc and doc["kind"] == "derivation" and doc["fields"].get("rule") == row[0]:
        fields = doc["fields"]
        report = {"record_id": record, "head": pin.head,
                  **select(fields, "rule", "criterion_met", "registered", "tested", "observations",
                           "use_range", "reassess_when")}
        if row[0] == "evidence-comparison":
            report["limits"] = "Signed inputs only. No controlled exposure, independence or matched resources."
        elif "result" in fields:
            report["selected"] = [e["qualifier"] for e in doc["inputs"] if e["role"] == "selected"]
        return report


def citations(db, shared, document, row):
    """Keep the author's source inventory separate from the one visible at inspection."""
    partial = False
    heads = document["fields"].get("reference_heads", {})
    for edge in document["inputs"]:
        if edge["role"] not in ("previous-version", "references"):
            continue
        ref = edge["target"]
        source = shared.reference(db, ref)
        if not source:
            partial = True
            continue
        row.setdefault("inputs", []).append(edge)
        if ref not in heads:
            continue
        pin = shared.snapshot(source)
        if not pin or not pin.document(ref):
            partial = True
            continue
        row.setdefault("reference_heads", {})[ref] = heads[ref]
        if pin.head != heads[ref]:
            row.setdefault("checked_reference_heads", {})[ref] = pin.head
        comparison = comparison_at(db, shared, source, pin, ref)
        if comparison:
            row.setdefault("registered_comparisons", []).append(comparison)
    return partial


def overlap(rows):
    """Expose exact reuse across accounts without inferring which observations are independent."""
    uses = defaultdict(set)
    for row in rows:
        if row.get("stage") == "observation":
            uses["evidence", row["record_id"]].add(row["record_id"])
        elif "evidence" in row:
            uses["evidence", row["evidence"]["record_id"]].add(row["record_id"])
        for item in row.get("artifacts", []):
            uses["source_sha256", item.get("source_sha256") or item["sha256"]].add(row["record_id"])
    return [{kind: key, "findings": sorted(refs)} for (kind, key), refs in uses.items() if len(refs) > 1]


def findings(bridge, binding, args):
    args = dict(args)
    against = args.pop("against", [])
    if (not isinstance(against, list) or len(against) >= MAX_FINDINGS
            or not all(isinstance(ref, str) and ID.fullmatch(ref) for ref in against)
            or len(set(against)) != len(against) or args.get("record_id") in against):
        raise ValueError(f"Use up to {MAX_FINDINGS-1} other distinct finding IDs in against.")
    with connected_origin(bridge, binding, args) as (db, shared, origin, doc, result):
        rows = []
        partial = False
        for record in [result["record_id"], *against]:
            item = (origin, doc) if record == result["record_id"] else shared.visible(db, record)
            if not item or "project" in args and item[0]["project"] != origin["project"]:
                raise ValueError("Select visible findings in the authorized scope.")
            target, document = item
            fields = document["fields"]
            if not (fields.get("retrospective") and (fields["category"] == "result" or
                                                     fields.get("stage") == "observation")):
                raise ValueError("Use a finding or observation ID. For native decisions use view=revisit.")
            status = review_at(db, shared, target, record, document)
            row = {"record_id": record, "project": target["project_name"], "title": document["subject"],
                   "summary": fields["summary"], **select(fields, "stage", "limits", "next_check", "sources"), **status}
            row.update(corrections(db, shared, record, status.get("review", {}).get("notices", [])))
            row.update(follow_ups(db, shared, record))
            if "evaluation" in fields:
                row["author_evaluation"] = fields["evaluation"]
            if fields.get("stage") == "observation":
                row["reported_costs"] = fields.get("reported_costs")
            partial |= citations(db, shared, document, row)
            for role in ("question", "plan", "evidence"):
                for ref in linked(document, role):
                    related = shared.visible(db, ref)
                    if related:
                        data = related[1]["fields"]
                        row[role] = {"record_id": ref, **select(data, "summary", "sources")}
                        if role == "evidence":
                            row[role]["reported_costs"] = data.get("reported_costs")
                            partial |= citations(db, shared, related[1], row[role])
                    else:
                        partial = True
            head = evidence_head(db, shared, target, record)
            if head:
                row["evidence_head"] = head
                artifacts = [select(s, "record_id", "file", "sha256", "commit", "root", "bytes", "lines", "byte_range",
                                    "retained", "selection_sha256", "source_sha256", "source_bytes")
                             for s in source_records(db, shared, record, document)]
                if artifacts:
                    row["artifacts"] = artifacts
            rows.append(row)
        if any(type(a.get("bytes")) is int and a["bytes"] > INLINE_BYTES
               for row in rows for a in row.get("artifacts", [])):
            try:
                path = exchange_path(shared.active)
                inside = bool(binding["cwd"]) and path.is_relative_to(Path(binding["cwd"]).resolve())
            except (OSError, RuntimeError, ValueError):
                result["file_recovery"] = {"available": False, "reason": "Check the configured exchange directory."}
            else:
                result["file_recovery"] = {
                    "tool": "exchange_research", "operation": "recover", "exchange_in_workspace": inside,
                    "use": "If allowed, supply head=evidence_head, parts=[source occurrence IDs for one file], "
                           "expected_sha256=whole source digest and file=new plain filename. Check notices first.",
                }
        if against:
            result["shared_inputs"] = overlap(rows)
        result.update(findings=rows, truncated=partial,
                      next_action="Check the original sources and notices. Author evaluations and shared inputs "
                                  "cannot establish independence. Use related for additional citations.")
        if len({r["evidence_head"] for r in rows if "evidence_head" in r}) > 1:
            result["next_action"] += " These findings have separate evidence snapshots. No common inventory was checked."
    return result
