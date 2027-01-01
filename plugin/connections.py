"""Inspect confirmed Codex links and identical source revisions within the reader's authorized lab."""

import json
from contextlib import contextmanager

from claim_review import linked, reuse_review
from evidence import ID
from journal import SOURCE_DIGEST
from protocol_capture import archive_access, check_configuration
from research_card import summary_preview
from routing import SharedLab, project_only
from study import check_route

# Check a wider set than the compact response can show. Report both bounds.
SOURCE_REVIEW_LIMIT = 64

MAX_LINKS = 32


def incoming(db, shared, record):
    """Show explicit corrections and counterevidence first, within participating projects."""
    return db.execute("""
        SELECT l.owner,l.role,l.qualifier FROM journal_link l CROSS JOIN entry e ON e.record=l.owner
        CROSS JOIN binding b USING(session)
        WHERE l.target=? AND l.role IN ('previous-version','references')
        AND e.event GLOB 'research:finding:*:result' AND b.lab=? AND b.project IN (SELECT value FROM json_each(?))
        ORDER BY (l.role='previous-version') DESC, (l.qualifier='counterevidence') DESC, e.rowid DESC LIMIT ?""",
        (record, shared.directory, json.dumps(list(shared.targets)), MAX_LINKS+1)).fetchall()


def review_at(db, shared, target, record, doc):
    return reuse_review(shared.bridge, db, target, record, doc, shared.snapshot(target),
                        historical=shared.head is not None, shared=shared)


def source_records(db, shared, record, doc):
    """Collect actual linked occurrences, never paths mentioned in text."""
    sources = linked(doc, "source-input")
    if doc["kind"] == "occurrence":
        sources.append(record)
    if doc["kind"] == "derivation":
        for observation in linked(doc, "evidence"):
            item = shared.visible(db, observation)
            if item and item[1]["kind"] == "occurrence":
                sources.extend([observation, *linked(item[1], "source-input")])
    for source in dict.fromkeys(sources):
        entry = shared.visible(db, source)
        if entry and "artifact" in entry[1]["fields"]:
            yield {"record_id": source, **entry[1]["fields"]["artifact"]}


def extent(artifact):
    return artifact.get("byte_range", [0, artifact["bytes"]])


def corrections(db, shared, record, notices):
    """Keep the original evidence pin and the later notice pin distinct."""
    updates = []
    for notice in notices[:5]:
        item = shared.visible(db, notice)
        if not item:
            continue
        target, doc = item
        old, new = linked(doc, "target"), linked(doc, "evidence")
        if (doc["kind"] != "notice" or len(old) != 1 or len(new) != 1 or
                not shared.visible(db, old[0]) or not shared.visible(db, new[0])):
            continue
        row = db.execute("SELECT e.evidence_head FROM entry e JOIN binding b USING(session) "
                         "WHERE e.record=? AND b.lab=? AND b.project=? AND e.event GLOB 'research:finding:*:correction'",
                         (notice, target["lab"], target["project"])).fetchone()
        if row is None:
            continue
        change = {"notice": notice, "original": old[0], "revision": new[0],
                  "applies_to": "original" if record == old[0] else "revision" if record == new[0] else "cited work",
                  "reason": summary_preview(doc["fields"]["reason"], 320)}
        lab = shared.bridge.configured_lab(target)
        if archive_access(shared.active) and archive_access(lab):
            head = shared.head or lab["search_head"] or row[0]
            if head:
                change["notice_head"] = head
        updates.append(change)
    return {"corrections": updates} if updates else {}


def follow_ups(db, shared, record):
    """Show direct revisions and cited work, including contrary findings, within the reader's inventory."""
    rows = incoming(db, shared, record)
    updates = []
    for owner, role, qualifier in rows[:MAX_LINKS]:
        item = shared.visible(db, owner)
        if not item:
            continue
        target, doc = item
        if doc["kind"] != "derivation" or doc["fields"].get("category") != "result":
            continue
        updates.append({"record_id": owner, "title": doc["subject"], "project": target["project_name"],
                        "relation": "correction" if role == "previous-version" else qualifier or "cites",
                        "inspect_before_reuse": True})
        if len(updates) == 5:
            break
    result = {"follow_ups": updates} if updates else {}
    if len(rows) > MAX_LINKS or len(updates) == 5:
        result["follow_ups_limited"] = True
    return result


def completed_by(db, shared, record):
    """Show confirmed continuations without recasting an observation as an authored verdict."""
    rows = db.execute("SELECT owner FROM journal_link WHERE target=? AND role='evidence' LIMIT 9",
                      (record,)).fetchall()
    results = []
    for row in rows[:8]:
        item = shared.visible(db, row[0])
        if item and item[1]["kind"] == "derivation":
            results.append(row[0])
    return {"completed_by": results} if results else {}


def reading_checks(db, shared, reading):
    """Keep the original author's conclusion separate from each checked proposition."""
    rows = db.execute("SELECT owner FROM journal_link WHERE target=? AND (role='reading' OR "
                      "(role='occurrence' AND qualifier='initial-reading')) LIMIT 5", (reading,)).fetchall()
    checks = []
    for row in rows[:4]:
        record = row[0]
        item = shared.visible(db, record)
        if not item:
            continue
        target, doc = item
        if doc["kind"] == "claim" and doc["fields"].get("assertion"):
            status = review_at(db, shared, target, record, doc)
            checks.append({"claim": record, "assertion": doc["fields"]["assertion"], **status})
    result = {"reading_checks": checks} if checks else {}
    if len(rows) > 4:
        result["reading_checks_limited"] = True
    return result


def source_peers(db, shared, artifacts, *, compact=False):
    """Report byte identity as a lead. Never create an edge or inherit a verdict from it."""
    if not artifacts:
        return {}
    by_hash = {}
    own = set()
    for artifact in artifacts:
        own.add(artifact["record_id"])
        by_hash.setdefault(artifact.get("source_sha256", artifact["sha256"]), []).append(artifact)
    rows = db.execute(
        f"SELECT e.record,{SOURCE_DIGEST} AS hash FROM entry e JOIN binding b USING(session) "
        f"WHERE e.record IS NOT NULL AND {SOURCE_DIGEST} IS NOT NULL "
        f"AND {SOURCE_DIGEST} IN (SELECT value FROM json_each(?)) "
        "AND b.lab=? AND b.project IN (SELECT value FROM json_each(?)) "
        "AND e.event GLOB 'research:*' AND e.record NOT IN (SELECT value FROM json_each(?)) "
        "ORDER BY e.rowid DESC LIMIT ?",
        (json.dumps(list(by_hash)), shared.directory, json.dumps(list(shared.targets)), json.dumps(sorted(own)),
         SOURCE_REVIEW_LIMIT + 1),
    ).fetchall()
    result = {}
    peers = []
    limit = 3 if compact else 12
    for row in rows[:SOURCE_REVIEW_LIMIT]:
        record = row["record"]
        item = shared.visible(db, record)
        if not item:
            continue
        target, doc = item
        other = doc["fields"]["artifact"]
        sources = by_hash[row["hash"]]
        match = next((a for a in sources if extent(a) == extent(other)), None)
        peer = {"project": target["project_name"], "lab": target["lab_name"], "record_id": record,
                "source": (match or sources[0])["record_id"], "same_extent": bool(match)}
        status = review_at(db, shared, target, record, doc)
        if status.get("review"):
            peer["review"] = status["review"]
            result["inspect_related_source"] = True
        peers.append(peer)
    if peers:
        # A newer copy must not displace a disputed original. Keep explicit
        # notices ahead of incomplete reviews, then preserve recency.
        peers.sort(key=lambda p: (not p.get("review", {}).get("notices"), "review" not in p))
        warnings = sum("review" in peer for peer in peers)
        # Avoid repeating the same list of IDs on every hit for a reused file.
        # Always include affected occurrences. The related view expands the rest.
        if warnings or not compact or len(peers) <= limit:
            result["shared_sources"] = peers[:limit]
        result["shared_source_count"] = len(peers)
        result["shared_source_basis"] = "same_source_bytes_only"
        result["shared_source_warnings"] = warnings
    if len(rows) > SOURCE_REVIEW_LIMIT:
        result["shared_source_scan_limited"] = True
    if len(peers) > limit or len(rows) > SOURCE_REVIEW_LIMIT:
        result["shared_sources_limited"] = True
    return result


@contextmanager
def connected_origin(bridge, binding, args):
    """Keep both graph views inside the same route, participation and history checks."""
    record = args.get("record_id")
    head = args.get("head")
    local = project_only(args)
    if (args.keys() - {"view", "project", "lab", "record_id", "head", "project_only", "expand"}
            or type(args.get("expand", False)) is not bool
            or ("head" in args and (not isinstance(head, str) or not ID.fullmatch(head) or not head.startswith("1:1:")))
            or not isinstance(record, str) or not ID.fullmatch(record)):
        raise ValueError("Use a record_id, optional head and boolean expand. Omit limit and after. "
                         "For scope use project_only or project and lab.")
    shared = SharedLab(bridge, binding, head=head, project_only=local)
    if not shared.targets:
        raise ValueError("The selected lab does not participate in automatic research.")
    shared.load_snapshots()
    with bridge.open() as db:
        db.execute("BEGIN")
        check_route(db, binding)
        origin = shared.visible(db, record)
        if not origin:
            raise ValueError("Choose a visible Codex receipt from this lab. "
                             "For authorized native records use view=explain with head and record_id.")
        target, doc = origin
        if "project" in args or "lab" in args:
            named = bridge.read_destination(binding, args)
            if (named["project"], named["lab"]) != (target["project"], target["lab"]):
                raise ValueError("The selected record belongs to a different project or lab.")
        result = {"record_id": record, "project": target["project_name"], "lab": target["lab_name"],
                  "coverage": "limited", "source": "codex_archive_receipts"}
        if local:
            result["project_only"] = True
        if head:
            result["head"] = head
            result["historical"] = True
        yield db, shared, target, doc, result
    check_configuration(bridge)
    with bridge.open() as db:
        check_route(db, binding)


def related(bridge, binding, args):
    with connected_origin(bridge, binding, args) as (db, shared, target, doc, result):
        record = result["record_id"]
        result["links"] = []
        result.update(review_at(db, shared, target, record, doc))
        result.update(follow_ups(db, shared, record))
        result.update(corrections(db, shared, record, result.get("review", {}).get("notices", [])))
        sources = list(source_records(db, shared, record, doc))
        result.update(source_peers(db, shared, sources))
        # Search incoming roles as well as direct inputs. A common question is
        # useful for comparing results even if they do not cite one another.
        edges = db.execute(
            "SELECT 'uses',role,target,qualifier FROM journal_link WHERE owner=? "
            "UNION ALL SELECT 'used_by',role,owner,qualifier FROM journal_link WHERE target=? "
            "UNION ALL SELECT 'same_question',l.role,l.owner,'' FROM journal_link l "
            "JOIN journal_link q ON q.target=l.target AND q.role=l.role "
            "WHERE q.owner=? AND l.role='question' AND l.owner!=? LIMIT 129",
            (record, record, record, record),
        ).fetchall()
        for direction, role, other, label in edges[:128]:
            if role == "payload":
                continue
            item = shared.visible(db, other)
            if not item:
                continue
            owner, document = item
            if direction == "same_question" and document["kind"] not in ("derivation", "plan", "claim", "assessment"):
                continue
            row = {"direction": direction, "role": role, "project": owner["project_name"], "lab": owner["lab_name"],
                   "record_id": other, "kind": document["kind"], "title": document["subject"]}
            if label:
                row["qualifier"] = label
            status = review_at(db, shared, owner, other, document)
            if status.get("review"):
                row["review"] = status["review"]
            elif "evaluation" in document["fields"]:
                row["author_outcome"] = document["fields"]["evaluation"]["outcome"]
            result["links"].append(row)
            if len(result["links"]) == 24:
                break
    return result
