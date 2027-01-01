"""Search a scoped native inventory or confirmed Codex research receipts."""

import time
from unicodedata import normalize

import receipt_snapshots
import wire_json
from agent_view import finding_view
from bridge import Bridge
from evidence import ID
from journal import CONFIRMED_RESEARCH
from pinned_evidence import PAGE_STEPS, SAMPLE_PAGES, PinnedEvidence
from protocol_capture import require_protocol
from protocol_cli import DeliveryError, label
from protocol_tools import identifier
from research_card import research_text, reviewed_content, summary_preview

RECEIPT_SOURCE = "codex_archive_receipts"
QUERY_LIMIT = 1200
MAX_HITS = 10
RECEIPT_FILTER_LIMIT = 32  # Leave room for topic variants and method clauses in one native query.


def topic_parts(topics):
    """Keep broad alternatives from filling a page before an explicitly requested ID."""
    records, terms = [], []
    for topic in topics:
        (records if ID.fullmatch(topic) else terms).append(topic)
    return records, terms


def topic_filter(topics):
    """Offer alternative spellings to Protocol. The archive owns tokenization and matching."""
    terms = []
    for query in dict.fromkeys(t for topic in topics for t in (topic, normalize("NFC", topic))):
        if ID.fullmatch(query):
            terms.append({"id": query})
        elif any(c.isalnum() for c in query):
            terms.append({"text": {"all": query}})
            if query.isalnum():
                terms.append({"text": {"prefix": query}})
        elif len(query.encode()) <= 256:
            terms.append({"subject": query})
    if not terms:
        raise ValueError("Use searchable words, an exact subject or a record ID.")
    return terms[0] if len(terms) == 1 else {"any": terms}


def first_matches(pin, page, title, limit, methods):
    """A full-text match in the metadata can fill a page before the requested title."""
    hits = page["hits"]
    if (not hits or not page.get("after") or len(title.encode()) > 256 or ID.fullmatch(title)
            or any(hit.get("subject") == title for hit in hits)):
        return hits
    try:
        preferred = pin.sample({"subject": title}, limit, methods=methods)["hits"]
    except DeliveryError:
        # A failed ordering hint must not discard a confirmed page or its continuation.
        return hits
    seen = {hit["id"] for hit in preferred}
    return preferred + [hit for hit in hits if hit["id"] not in seen]


def receipt_heads(db, project, lab, head, topics):
    """Choose inventories to ask Protocol. Only Protocol can confirm a match."""
    if len(topics) == 1 and ID.fullmatch(topics[0]):
        pin = db.execute("SELECT e.evidence_head" + CONFIRMED_RESEARCH + " AND e.record=? LIMIT 1",
                         (project, lab, topics[0])).fetchone()
        if not pin:
            return ()
        head = head or pin[0]
    if head:
        return (head,)
    # A finding's plan and other inputs may only exist under a selected root.
    # A title is an ordering hint, never a substitute for the archive predicate.
    return (row[0] for row in db.execute(
        "SELECT COALESCE(e.search_group,e.evidence_head)" + CONFIRMED_RESEARCH +
        " AND e.evidence_head IS NOT NULL GROUP BY 1 "
        "ORDER BY MAX(json_extract(e.document,'$.subject')=?) DESC, MAX(e.rowid) DESC",
        (project, lab, topics[0])))


def receipt_candidates(bridge, db, binding, topics, limit, diagnostics, *, methods=False):
    """Search pinned, scoped Protocol inventories. A local receipt can only narrow the returned IDs."""
    project, lab = binding["project"], binding["lab"]
    head, scope, executable = bridge.configured_snapshot(binding)
    if scope != project:
        return
    # Only use a relationship as a discovery key on visible Codex submissions.
    terms = [topic_filter(topics)]
    terms.extend({"link": {"direction": "out", "role": "references", "qualifier": topic}}
                 for topic in topics if not ID.fullmatch(topic) and len(topic.encode()) <= 80)
    predicate = terms[0] if len(terms) == 1 else {"any": terms}
    if head and "id" not in predicate:
        # A small submission set can share a large inventory with unrelated native records.
        # Never restrict discovery to a truncated list. Recheck every match below.
        rows = db.execute("SELECT e.record" + CONFIRMED_RESEARCH + " LIMIT ?",
                          (project, lab, RECEIPT_FILTER_LIMIT + 1)).fetchall()
        if not rows:
            return
        if len(rows) <= RECEIPT_FILTER_LIMIT:
            predicate = {"all": [predicate, {"any": [{"id": row[0]} for row in rows]}]}
    seen = set()
    for head in receipt_heads(db, project, lab, head, topics):
        pin = bridge.pinned_evidence(binding) or PinnedEvidence(bridge, lab, (head, scope, executable))
        pin.deadline = min(pin.deadline, diagnostics["deadline"])
        after = None
        ranked = False
        for _ in range(SAMPLE_PAGES):
            if time.monotonic() >= pin.deadline:
                diagnostics["native_incomplete"] = True
                return
            try:
                page = pin.search(predicate, max(limit, 48), after, methods=methods, budget=PAGE_STEPS)
                hits = page["hits"] if ranked else first_matches(pin, page, topics[0], limit, methods)
                ranked |= bool(hits)
            except DeliveryError:
                if diagnostics.get("require_search"):
                    raise
                diagnostics["native_incomplete"] = True
                break
            # A later clean page cannot undo an earlier visibility gap.
            if page["limited"] or page.get("stop") and not page.get("after"):
                diagnostics["native_incomplete"] = True
            refs = {hit["id"] for hit in hits} - seen
            if refs:
                seen.update(refs)
                for row in db.execute(
                        "SELECT e.record,json_extract(e.document,'$.kind') AS kind, "
                        "json_extract(e.document,'$.subject') AS subject,e.document,e.session,e.event,e.captured_at"
                        + CONFIRMED_RESEARCH +
                        " AND e.record IN (SELECT value FROM json_each(?)) "
                        "ORDER BY (subject=?) DESC, e.rowid DESC",
                        (project, lab, wire_json.dumps(sorted(refs)), topics[0])):
                    yield row
                    if len(topics) == 1 and row["record"] == topics[0]:
                        return
            if not page.get("after"):
                break
            after = page["after"]
        else:
            diagnostics["native_incomplete"] = True


def receipt_hits(bridge, binding, query, exact, limit, cards):
    with bridge.open() as db:
        diagnostics = {"deadline": time.monotonic() + 6, "require_search": True}
        matches = receipt_candidates(bridge, db, binding, [query], limit, diagnostics)
        hits = []
        best = None
        for row in matches:
            document = wire_json.loads(row["document"])
            if not hits:
                best = document
            hit = {"record_id": row["record"], "kind": row["kind"], "subject": row["subject"],
                   "snippet": summary_preview(document["fields"].get("summary") or ""), "exact_id": exact}
            hit.update(reviewed_content(bridge, db, binding, row["record"], document,
                                        bridge.pinned_evidence(binding), cards=cards))
            hits.append(hit)
            if len(hits) == limit:
                break
        return hits, best, receipt_snapshots.pending(bridge, db, binding)


def discover(bridge, binding, arguments, snapshot, query, exact, limit, include_links, compact, cards):
    head, scope, executable = snapshot
    if "head" in arguments:
        if {"lab", "project"} & arguments.keys():
            raise ValueError("An explicit head requires the active lab.")
        require_protocol(bridge, bridge.configured_lab(binding))
        head = identifier(arguments["head"])
        scope = label(arguments.get("scope", scope))
        policy = identifier(arguments["policy"]) if "policy" in arguments else None
        pinned = PinnedEvidence(bridge, binding["lab"], (head, scope, executable), policy)
    else:
        pinned = bridge.pinned_evidence(binding)
    report = read_inventory(bridge, binding, pinned, arguments, query, exact, limit, include_links, compact, cards=cards)
    selected = recheck_read(binding, arguments, snapshot)
    if "head" in arguments and not bridge.configuration_current():
        raise DeliveryError("Archive permissions changed during discovery.")
    return {"project": selected["project_name"], "lab": selected["lab_name"], **report}


def read_inventory(bridge, binding, pinned, arguments, query, exact, limit, include_links, compact, *, topic=False, cards=None):
    """Ask Protocol for one page in an already authorized snapshot and scope."""
    head, scope = pinned.head, pinned.scope
    if exact and {"kind", "after"} & arguments.keys():
        raise ValueError("An exact ID cannot be combined with a discovery filter or cursor.")
    if topic:
        predicate = topic_filter(query)
    elif exact:
        predicate = {"id": query}
    else:
        filters = {"subject": query} if query else {}
        if "kind" in arguments:
            filters["kind"] = label(arguments["kind"])
        predicate = {"all": [{key: value} for key, value in filters.items()]}
    methods = arguments.get("methods_only", False)
    page = (pinned.sample(predicate, limit, methods=methods) if topic
            else pinned.search(predicate, limit, arguments.get("after")))
    after = page.get("after")
    limited = bool(page["limited"] or page.get("stop") or arguments.get("after"))
    matches = first_matches(pinned, page, query[0], limit, methods) if topic else page["hits"]
    hits = []
    with bridge.open() as db:
        db.execute("BEGIN")
        for match in matches[:limit]:
            record = match["id"]
            doc = pinned.document(record)
            if doc is None:
                limited = True
                continue
            fields = doc["fields"]
            prose = research_text(fields)
            hit = {"record_id": record, "kind": doc["kind"], "subject": doc["subject"],
                   "exact_id": exact, "snippet": summary_preview(prose)}
            if include_links:
                hit["links"] = [{"role": edge["role"], "target": edge["target"]} for edge in doc["inputs"][:8]
                                if pinned.document(edge["target"])]
            hit.update(reviewed_content(bridge, db, binding, record, doc, pinned, historical=True, cards=cards))
            if compact and not hits:
                hit["finding_view"] = finding_view(doc["kind"], fields, doc["inputs"])
            hits.append(hit)
    limited |= bool(after)
    return {"scope": scope, "head": head,
            **({"policy": pinned.policy} if pinned.policy else {}),
            "mode": "exact_id" if exact else "subject" if query else "discover", "hits": hits,
            "coverage": "limited" if limited else "complete", "limited_coverage": limited, "after": after}


def search_research(bridge, binding, arguments, *, include_links=True, compact=False, cards=None):
    query, limit = arguments.get("query", ""), arguments.get("limit", 5)
    source = arguments.get("source")
    if not (arguments.keys() <= {"query", "head", "limit", "project", "lab", "source", "kind", "after", "scope", "policy"}
            and isinstance(query, str) and len(query.strip()) <= QUERY_LIMIT and "\0" not in query
            and (query.strip() or "query" not in arguments and {"kind", "head", "after"} & arguments.keys())
            and ("source" not in arguments or source == RECEIPT_SOURCE)
            and type(limit) is int and 1 <= limit <= MAX_HITS):
        raise ValueError("Invalid research search arguments.")
    snapshot = bridge.configured_snapshot(binding)
    head, scope, _ = snapshot
    if "head" not in arguments and {"policy", "scope"} & arguments.keys():
        raise ValueError("An explicit policy or scope requires an explicit head in the active lab.")
    bridge.require_lab(binding["lab"])
    query = query.strip()
    exact = ID.fullmatch(query) is not None
    if (head is None and "head" not in arguments) or source == RECEIPT_SOURCE:
        if {"kind", "after", "head"} & arguments.keys():
            raise ValueError("Structured discovery requires an approved Protocol snapshot.")
        # Journal receipts belong only to the project scope they were written under.
        hits, best, pending = (receipt_hits(bridge, binding, query, exact, limit, cards)
                               if scope == binding["project"] else ([], None, 0))
        if compact and best:
            hits[0]["finding_view"] = finding_view(best["kind"], best["fields"], best["inputs"])
        selected = recheck_read(binding, arguments, snapshot)
        return {"project": selected["project_name"], "lab": selected["lab_name"], "scope": scope,
                "source": RECEIPT_SOURCE, "mode": "protocol_search", "hits": hits,
                **({"pending_snapshots": pending} if pending else {}),
                "coverage": "limited", "limited_coverage": True}

    return discover(bridge, binding, arguments, snapshot, query, exact, limit, include_links, compact, cards)


JOURNAL_ONLY = object()


def recheck_evidence(bridge, binding, arguments):
    key = (binding["project"], binding["lab"])
    if key not in bridge.pinned_by_destination:
        return recheck_read(binding, arguments)
    pinned = bridge.pinned_by_destination[key]
    expected = (pinned.head, pinned.scope, pinned.executable) if pinned else JOURNAL_ONLY
    return recheck_read(binding, arguments, expected)


def recheck_read(binding, arguments, snapshot=None):
    context = binding.get("read_context")
    current = Bridge(read_only=True)
    try:
        if context:
            project = current.project_at(binding["cwd"])
            authorized = (current.begin_read(project, binding["codex_session"], binding["turn"], binding["cwd"],
                                             context["started"]) if project == context["project"] else None)
            if authorized and authorized["read_context"] != context:
                authorized = None
        else:
            authorized = current.authorized(binding["token"])
        selected = current.read_destination(authorized, arguments) if authorized else None
    except ValueError:
        selected = None
    if not selected or (selected["project"], selected["lab"]) != (binding["project"], binding["lab"]):
        raise DeliveryError("Research search authorization changed while the query was running.")
    if snapshot is None or (snapshot is JOURNAL_ONLY and current.configured_lab(selected)["search_head"] is None):
        return selected
    try:
        current_snapshot = current.configured_snapshot(selected)
    except (DeliveryError, ValueError):
        current_snapshot = None
    if current_snapshot != snapshot:
        raise DeliveryError("The approved search snapshot, scope or executable changed while the query was running.")
    return selected
