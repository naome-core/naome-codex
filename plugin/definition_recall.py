"""Project the readable part of the native definition inventory for automatic recall."""

import json
from archive_search import topic_filter, topic_parts
from evidence import ID
from experiment_plan import FORMAT, plan_links, visible_lineage
from pinned_evidence import notice_review
from protocol_capture import archive_access
from protocol_cli import DeliveryError
from research_card import summary_preview

METHOD_TYPES = ("rule", "method", "evaluator", "checker", "wasm")


def search(view, topics, kind):
    hits = []
    limited = False
    for group in topic_parts(topics):
        if group:
            page = view.sample(topic_filter(group), 32, kind=kind)
            hits.extend(hit["id"] for hit in page["hits"])
            limited |= page["limited"]
    return list(dict.fromkeys(hits)), limited


def candidates(view, topics):
    """Keep an unranked sample separate from actual Protocol query matches."""
    hits, partial = search(view, topics, "profile")
    if len(topics) == 1 and ID.fullmatch(topics[0]):
        return hits, set(hits), partial
    page = view.sample({"kind": "profile"}, 32)
    ids = [*hits, *(hit["id"] for hit in page["hits"])]
    return list(dict.fromkeys(ids)), set(hits), partial or page["limited"]


def candidate(target, view, record, pins, visible):
    doc = view.document(record)
    if not doc or doc["kind"] != "profile":
        return
    definition = doc["fields"].get("definition")
    if not isinstance(definition, dict) or not isinstance(definition.get("type"), str):
        return
    hit = {"source": "protocol_snapshot", "scope": view.scope, "head": view.head,
           "project": target["project_name"], "lab": target["lab_name"], "record_id": record,
           "kind": "profile", "definition_type": summary_preview(definition["type"], 64),
           "title": summary_preview(doc["subject"], 150), "inspect_before_reuse": True}
    review = notice_review(pins, [record], visible=visible)
    if review:
        hit["review"] = review
    return hit


def definition_issue(db, shared, target, record):
    """A journal hint can locate a previous failure. Only report it at an authorized native receipt."""
    row = db.execute(
        "SELECT e.record FROM entry e JOIN binding b USING(session) WHERE b.project=? AND b.lab=? "
        "AND e.event GLOB 'protocol:study:*' AND e.record IS NOT NULL AND e.evidence_head IS NOT NULL "
        "AND json_extract(e.document,'$.definition_issue')=1 AND json_extract(e.document,'$.control')=0 "
        "AND ? IN (json_extract(e.document,'$.rule'),json_extract(e.document,'$.plan')) "
        "ORDER BY e.rowid DESC LIMIT 1", (target["project"], shared.directory, record)).fetchone()
    if not row:
        return
    receipt = row[0]
    for pin in shared.inventories(db, target, receipt):
        report = pin.cited_assessment(receipt)
        if not report or "invalid_science_definition" not in report.get("open_checks", []):
            continue
        doc = pin.document(receipt)
        if not any(edge["target"] == record and edge["role"] in ("science-rule", "dependency")
                   for edge in doc["inputs"]):
            continue
        return {"receipt": receipt, "head": pin.head, "code": "invalid_science_definition",
                "next_action": ("Use inspect_research(view='record', head=prior_issue.head, "
                                "record_id=prior_issue.receipt). Check inputs and revisions before reuse.")}


def revisions(db, shared, earlier, hints):
    """Only direct native links at an authorized head count as later versions."""
    for row, target in hints:
        ref = row["record"]
        for pin in shared.inventories(db, target, ref):
            view = shared.definition_view(target, pin) if row["kind"] == "profile" else pin
            doc = view.document(ref) if view else None
            if not doc:
                continue
            if ((doc["kind"] == "plan" and doc["fields"].get("format") == FORMAT
                 and plan_links(doc).get("revises") == earlier) or
                    (doc["kind"] == "profile" and any(e["role"] == "previous-version" and e["target"] == earlier
                                                    for e in doc["inputs"]))):
                yield {"record_id": ref, "title": summary_preview(doc["subject"], 150), "head": pin.head,
                       "project": target["project_name"], "inspect_before_reuse": True}
            break


def method_suggestions(db, shared, targets, topics, profiles=None, *, findings=()):
    """Resolve direct citations and Protocol search results in readable inventories."""
    if not archive_access(shared.active):
        return {}
    cited_by = {}
    for hit in findings:
        for ref in hit.get("references", ()):
            cited_by.setdefault((hit.get("scope"), ref), hit["record_id"])
    selected, later, limited = {}, {}, False
    for target in targets:
        if not archive_access(shared.bridge.configured_lab(target)):
            continue
        rows = db.execute(
            "SELECT e.record, json_extract(e.document,'$.subject') AS subject, "
            "json_extract(e.document,'$.kind') AS kind, json_extract(e.document,'$.predecessors') AS predecessors, "
            "e.captured_at, MAX(e.rowid) AS receipt_order "
            "FROM entry e JOIN binding b USING(session) WHERE b.project=? AND b.lab=? "
            "AND e.event GLOB 'protocol:study:*' AND e.record IS NOT NULL AND e.evidence_head IS NOT NULL "
            "AND (json_extract(e.document,'$.kind')='profile' OR json_extract(e.document,'$.format')=?) "
            "AND (json_extract(e.document,'$.definition_type') IS NULL OR "
            "json_extract(e.document,'$.definition_type') IN (SELECT value FROM json_each(?))) "
            "AND json_type(e.document,'$.subject')='text' GROUP BY e.record ORDER BY receipt_order DESC",
            (target["project"], shared.directory, FORMAT, json.dumps(METHOD_TYPES))).fetchall()
        for row in rows:
            if row["predecessors"]:
                for earlier in json.loads(row["predecessors"]):
                    later.setdefault(earlier, []).append((row, target))
        if not rows and not shared.put_receipt(db, target):
            continue
        shared.load_snapshots()
        scope = target["project"]
        matches = {r for owner, r in cited_by if owner == scope}
        profiles_here = {item["record_id"]: item for item in profiles or () if item
                         and item["project"] == target["project_name"] and item["definition_type"] in METHOD_TYPES}
        matches.update(profiles_here)
        try:
            exact = topics[0] if len(topics) == 1 and ID.fullmatch(topics[0]) else None
            pins = list(shared.study_pins(db, target, exact, topics))
            limited |= len(pins) > 8
            for pin in dict.fromkeys([shared.snapshot(target), *pins[:8]]):
                if not pin:
                    continue
                ids, more = search(pin, topics, "plan")
                matches.update(ids)
                limited |= more
                for ref in ids:
                    plan = pin.document(ref)
                    if plan and plan["fields"].get("format") == FORMAT:
                        matches.update(edge["target"] for edge in plan["inputs"] if edge["role"] == "science-rule")
                if profiles is None:
                    view = shared.definition_view(target, pin)
                    if view:
                        ids, more = search(view, topics, "profile")
                        matches.update(ids)
                        limited |= more
        except DeliveryError:
            limited = True
        for record in dict.fromkeys([*profiles_here, *sorted(matches)]):
            if shared.put_receipt(db, target, record) and (scope, record) not in selected:
                selected[scope, record] = ({"record": record, "kind": "profile"}, target)
        for row in rows:
            if row["record"] in matches:
                selected[scope, row["record"]] = row, target
    results = {}
    seen = set()
    for key in sorted(selected, key=lambda k: k not in cited_by)[:16]:
        row, target = selected[key]
        record = row["record"]
        if record in seen:
            continue
        current = shared.snapshot(target)
        try:
            for pin in shared.inventories(db, target, record):
                view = shared.definition_view(target, pin)
                if not view:
                    continue
                refs = {record}
                if row["kind"] == "plan":
                    doc = pin.document(record)
                    if not doc or doc["kind"] != "plan" or doc["fields"].get("format") != FORMAT:
                        continue
                    refs.update(e["target"] for e in doc["inputs"])
                    group = "plans"
                else:
                    doc = view.document(record)
                    if not doc or doc["kind"] != "profile":
                        continue
                    definition = doc["fields"].get("definition")
                    kind = definition.get("type") if isinstance(definition, dict) else None
                    if kind not in METHOD_TYPES:
                        break
                    group = "methods"
                item = {"record_id": record, "head": pin.head, "project": target["project_name"],
                        "title": summary_preview(doc["subject"], 150), "inspect_before_reuse": True}
                if (target["project"], record) in cited_by:
                    item["cited_by"] = cited_by[target["project"], record]
                    refs.add(item["cited_by"])
                if group == "methods":
                    item["definition_type"] = kind
                    if isinstance(doc["fields"].get("version"), str):
                        item["version"] = summary_preview(doc["fields"]["version"], 80)
                else:
                    item.update(visible_lineage(db, shared, doc))
                    limited |= item.get("lineage_limited", False)
                if record in later:
                    newer = list(revisions(db, shared, record, later[record][:8]))
                    if newer:
                        item["revisions"] = newer[:3]
                    limited |= len(newer) > 3 or len(later[record]) > 8
                issue = definition_issue(db, shared, target, record)
                if issue:
                    item["prior_issue"] = issue
                review = notice_review([pin, view, current, shared.definition_view(target)], refs,
                                       visible=shared.notice_filter(db))
                if review:
                    item["review"] = review
                seen.add(record)
                batch = results.setdefault(group, [])
                if len(batch) < 3:
                    batch.append(item)
                else:
                    limited = True
                break
        except DeliveryError:
            limited = True
    if limited or len(selected) > 16:
        results["limited"] = True
    return results


def definition_matches(bridge, db, shared, targets, topics, result, limit, *, methods_only=False):
    """Look up candidates even when ordinary findings fill the first page."""
    matches, available, scanned, seen = [], [], {}, set()
    limited = False
    exact = topics[0] if ID.fullmatch(topics[0]) and len(topics) == 1 else None
    for target in targets:
        try:
            if not shared.put_receipt(db, target, exact):
                continue
            current = shared.snapshot(target)
            studies = list(shared.study_pins(db, target, exact, topics))
            limited |= len(studies) > 8
            for pin in (current, *studies[:8]):
                view = shared.definition_view(target, pin)
                if not view:
                    continue
                if view not in scanned:
                    scanned[view] = candidates(view, topics)
                ids, matched, partial = scanned[view]
                limited |= partial or len(ids) > 32
                for record in ids[:32]:
                    if record in seen or exact and record != exact or not shared.put_receipt(db, target, record):
                        continue
                    hit = candidate(target, view, record, (pin, view, current, shared.definition_view(target)),
                                    shared.notice_filter(db))
                    if hit and (not methods_only or hit["definition_type"] in METHOD_TYPES):
                        seen.add(record)
                        (matches if record in matched else available).append(hit)
                limited |= view.retry
        except DeliveryError:
            limited = True
    suggestions = method_suggestions(db, shared, targets, topics, matches,
                                     findings=() if exact else result["hits"])
    if not (available or matches or limited or suggestions):
        return
    if ID.fullmatch(topics[0]) and not (matches or suggestions):
        return
    science = {**suggestions, "limited": limited or suggestions.get("limited", False), "next_action": (
        "Plans and methods match a Protocol query or a direct citation. Other definitions are unranked. "
        "Inspect a candidate with inspect_research(view=study,head,record_id). "
        "Check applicability and notices. A match grants no permission.")}
    if matches:
        # Keep explicitly selected records in request order, including mixed receipts and profiles.
        rank = {topic: i for i, topic in enumerate(topics) if ID.fullmatch(topic)}
        ordered = [*matches, *result["hits"]]
        ordered.sort(key=lambda hit: (rank.get(hit["record_id"], len(topics)), hit["title"] != topics[0]))
        result["hits"] = ordered[:limit]
        available = [item for item in matches if item not in result["hits"]] + available
    if available and not ID.fullmatch(topics[0]):
        featured = {item["record_id"] for item in suggestions.get("methods", [])}
        available = [item for item in available if item["record_id"] not in featured]
    if available and not ID.fullmatch(topics[0]):
        count = max(12, limit)
        heads = {hit["head"] for hit in available[:count]}
        if len(heads) == 1:
            science["head"] = heads.pop()
        science["available_definitions"] = [
            {key: value for key, value in item.items()
             if key in ("record_id", "title", "definition_type", "review", "project")
             or key == "head" and "head" not in science}
            for item in available[:count]]
        science["limited"] |= len(available) > count
    result["science"] = science
