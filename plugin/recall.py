"""Present confirmed Codex receipts from enrolled scopes in the selected local lab."""

import receipt_snapshots
import wire_json
from agent_view import assessment_history, review_required, select
from archive_search import (MAX_HITS, QUERY_LIMIT, RECEIPT_SOURCE, read_inventory, receipt_candidates,
                            topic_filter, topic_parts)
from claim_review import document_at, linked, reuse_review
from connections import completed_by, corrections, follow_ups, reading_checks, source_peers, source_records
from definition_recall import definition_matches
from evidence import ID, record_details
from journal import CONFIRMED_RESEARCH
from finding_sources import evidence_head
from pinned_evidence import PAGE_STEPS
from protocol_capture import archive_access, check_configuration
from protocol_cli import ArchiveUnavailable, DeliveryError
from research_card import summary_preview
from routing import SharedLab, project_only
from study import check_route


def source_view(artifact, full):
    if full:
        return artifact
    return select(artifact, "file", "root", "commit", "lines", "byte_range", "frame", "retained", "occurrence")


def read_candidate(bridge, db, shared, target, row, full=False):
    record = row["record"]
    document = wire_json.loads(row["document"])
    if document["scope"] != target["project"]:
        return None
    pin = bridge.pinned_evidence(target)
    if pin and pin.document(record) is None:
        return None
    status = reuse_review(bridge, db, target, record, document, shared.snapshot(target), shared=shared)
    fields = document["fields"]
    result = {"project": target["project_name"], "lab": target["lab_name"], "scope": target["project"],
              "source": RECEIPT_SOURCE, "record_id": record, "category": fields["category"], "title": document["subject"],
              "captured_at": row["captured_at"].replace(" ", "T") + "Z",
              **select(status, "review", "cited_assessments"), **assessment_history(status)}
    if pin:
        result["head"] = pin.head
    checkpoint = fields.get("stage") == "observation"
    finding = fields.get("retrospective") and (fields["category"] == "result" or checkpoint)
    if finding:
        result.update(follow_ups(db, shared, record))
        prior = linked(document, "previous-version")
        if prior:
            result["corrects"] = prior
    head = evidence_head(db, shared, target, record) if finding else None
    # Keep disputed statements out of the default summary. Their original
    # sources and notices remain available by ID for an explicit inspection.
    if review_required(status):
        result["inspect_before_reuse"] = True
        review = status["review"]
        result.update(corrections(db, shared, record, review.get("notices", [])))
        if head and review["state"] == "needs_review" and review.get("notices") and not review.get("limited_coverage"):
            # The original occurrence matters even when another copy has identical bytes.
            sources = [select(a, "record_id", "file") for a in source_records(db, shared, record, document)]
            if sources:
                result.update(evidence_head=head, review_sources=sources)
        return result
    if fields.get("summary"):
        result["summary"] = summary_preview(fields["summary"], 480)
    sources = fields.get("sources")
    if "evaluation" in fields:
        result.update(select(fields["evaluation"], "outcome", "change", "limits", "next_check", "study_head"))
        result["evaluation_by"] = "author"
    if fields["category"] == "measurement":
        result["measurement"] = record_details(document)["measurement"]
    for edge in document["inputs"]:
        if edge["role"] in ("question", "plan") and (full or fields["category"] == "method"
                                                    or not fields.get("retrospective")):
            result[edge["role"]] = edge["target"]
    if finding:
        plans = linked(document, "plan")
        if len(plans) == 1 and (not pin or pin.document(plans[0])):
            plan = document_at(db, target, plans[0])
            if (plan and plan["kind"] == "plan" and plan["scope"] == target["project"]
                    and isinstance(plan["fields"].get("summary"), str)):
                result["method"] = plan["fields"]["summary"]
        if checkpoint:
            result.update(select(fields, "stage", "limits", "next_check"))
            result.update(completed_by(db, shared, record))
        if full:
            result.update(select(fields, "aliases"))
        result["retrospective"] = True
        if head:
            result["evidence_head"] = head
        result["references"] = [ref for ref in linked(document, "references") if shared.reference(db, ref)]
        labels = {edge["target"]: edge["qualifier"] for edge in document["inputs"]
                  if edge["role"] == "references" and edge.get("qualifier") and edge["target"] in result["references"]}
        if labels:
            result["reference_labels"] = labels
        for identifier in ([record] if checkpoint else linked(document, "evidence")):
            observation = document_at(db, target, identifier)
            if observation and (not pin or pin.document(identifier)):
                if not checkpoint:
                    result["evidence"] = identifier
                    result["observation"] = observation["fields"]["summary"]
                    # Preserve the observation author's citations separately
                    # when a later session supplies only the conclusion.
                    citations = [select(edge, "target", "qualifier") for edge in observation["inputs"]
                                 if edge["role"] == "references" and shared.reference(db, edge["target"])]
                    if citations:
                        result["evidence_references"] = citations
                sources = observation["fields"].get("sources")
                if full:
                    result["reported_costs"] = observation["fields"].get("reported_costs")
                result.update(select(record_details(observation), "measurement"))
                if "measurement" in result:
                    result.update(reading_checks(db, shared, identifier))
                if "artifact" in observation["fields"]:
                    result["measurement_artifact"] = {
                        "record_id": identifier, **source_view(observation["fields"]["artifact"], full)}
                artifacts = []
                supplements = [] if checkpoint else linked(document, "source-input")
                for source in [*linked(observation, "source-input"), *supplements]:
                    item = document_at(db, target, source)
                    if not item or (pin and not pin.document(source)):
                        continue
                    artifact = item["fields"].get("artifact")
                    if artifact:
                        artifacts.append({"record_id": source, **artifact})
                if artifacts:
                    result["artifacts"] = [{"record_id": item["record_id"], **source_view(item, full),
                                            **({"attached_to": "result"} if item["record_id"] in supplements else {})}
                                           for item in artifacts]
                if "artifact" in observation["fields"]:
                    artifacts.append({"record_id": identifier, **observation["fields"]["artifact"]})
                result.update(source_peers(db, shared, artifacts, compact=not full))
    if sources:
        if full:
            result["sources"] = sources
        else:
            result["source_reference"] = sources[0]
            if len(sources) > 1:
                result["additional_source_count"] = len(sources) - 1
    return result


def topic_candidates(bridge, db, target, topics, limit, diagnostics, *, methods_only=False):
    """Keep the original match for method searches and exact IDs. Otherwise prefer the conclusion."""
    seen = set()
    for row in receipt_candidates(bridge, db, target, topics, limit, diagnostics, methods=methods_only):
        if (not methods_only and row["record"] not in topics and row["kind"] != "claim"
                and row["event"].startswith("research:finding:")):
            base = row["event"].rsplit(":", 1)[0]
            key = row["session"], base
            if key in seen:
                continue
            seen.add(key)
            row = db.execute("SELECT record,document,captured_at,json_extract(document,'$.subject') AS subject "
                             "FROM entry WHERE session=? AND event IN (?,?) "
                             "AND record IS NOT NULL", (row["session"], base + ":result", base + ":checkpoint")).fetchone()
        if row and row["record"] not in seen:
            seen.add(row["record"])
            yield target, row


def native_matches(bridge, db, shared, targets, topics, result, limit, methods_only):
    """Only records with an authorized snapshot and scope can supplement confirmed submissions."""
    seen = {hit["record_id"] for hit in result["hits"]}
    for target in targets:
        if len(result["hits"]) >= limit:
            break
        pin = shared.snapshot(target)
        if not pin:
            continue
        try:
            page = read_inventory(bridge, target, pin, {"methods_only": methods_only}, topics, False,
                                  limit, False, False, topic=True)
        except DeliveryError:
            result["native_incomplete"] = True
            continue
        if page["limited_coverage"]:
            result["native_incomplete"] = True
        # A native cursor resumes one scoped predicate. Never substitute it for
        # a receipt, a method search or a search in another project's inventory.
        if (page["after"] and not methods_only and target["project"] == shared.project
                and shared.active["search_head"] == pin.head and archive_access(shared.active)):
            # Resolve the current approved head again. Protocol rejects a cursor from a changed view.
            result["resume_search"] = {"project": target["project_name"], "lab": target["lab_name"],
                                       "search": {"filter": topic_filter(topics), "limit": limit, "budget": PAGE_STEPS},
                                       "after": page["after"]}
        for match in page["hits"]:
            record = match["record_id"]
            if record in seen or shared.receipt(db, record):
                continue
            seen.add(record)
            hit = {"source": "protocol_snapshot", "scope": pin.scope, "head": pin.head,
                   "project": target["project_name"], "lab": target["lab_name"], "title": match["subject"],
                   **select(match, "kind", "record_id", "review"), **assessment_history(match)}
            if review_required(match):
                hit["inspect_before_reuse"] = True
            elif match["snippet"]:
                hit["summary"] = match["snippet"]
            result["hits"].append(hit)
            if len(result["hits"]) == limit:
                return


def topic_matches(db, shared, targets, topics, limit, methods_only, detail, *, receipts_only):
    bridge = shared.bridge
    result = {"hits": []}
    diagnostics = {"deadline": shared.deadline}
    matches = []
    for target in targets:
        for index, item in enumerate(topic_candidates(bridge, db, target, topics, limit, diagnostics,
                                                       methods_only=methods_only)):
            if index >= 4 * limit:
                diagnostics["native_incomplete"] = True
                break
            matches.append(item)
    if diagnostics.get("native_incomplete"):
        result["native_incomplete"] = True
    matches.sort(key=lambda pair: (pair[1]["subject"] == topics[0], pair[1]["subject"] in topics,
                                   pair[1]["captured_at"]), reverse=True)
    for target, row in matches:
        hit = read_candidate(bridge, db, shared, target, row, detail == "full")
        if hit:
            result["hits"].append(hit)
            if len(result["hits"]) == limit:
                break
    if not receipts_only:
        receipts = result["hits"]
        result["hits"] = [hit for hit in receipts if hit["title"] in topics or hit["record_id"] in topics]
        native_matches(bridge, db, shared, targets, topics, result, limit, methods_only)
        result["hits"].extend(hit for hit in receipts if hit["title"] not in topics and hit["record_id"] not in topics)
        del result["hits"][limit:]
    return result


def topic_request(arguments):
    topic, limit = arguments["topic"], arguments.get("limit", 5)
    variants, detail = arguments.get("alternatives", []), arguments.get("detail", "compact")
    methods_only = arguments.get("methods_only", False)
    local = project_only(arguments)
    if (arguments.keys() - {"topic", "limit", "detail", "alternatives", "project", "lab", "source", "expand",
                            "project_only", "methods_only"}
            or type(methods_only) is not bool
            or type(arguments.get("expand", False)) is not bool
            or detail not in ("compact", "full") or arguments.get("source", RECEIPT_SOURCE) != RECEIPT_SOURCE
            or not isinstance(variants, list) or len(variants) > 3 or type(limit) is not int or not 1 <= limit <= MAX_HITS
            or not all(isinstance(s, str) and "\0" not in s and 1 <= len(s.strip()) <= QUERY_LIMIT
                       for s in [topic, *variants])):
        raise ValueError(f"Use topic, up to 3 alternatives, limit 1–{MAX_HITS}, detail, source and boolean expand. "
                         "For scope use project_only or project and lab. Omit native filters.")
    topics = list(dict.fromkeys(s.strip() for s in [topic, *variants]))
    return topics, limit, detail, methods_only, local


def recall(bridge, binding, arguments, *, request=None):
    topics, limit, detail, methods_only, local = request or topic_request(arguments)
    shared = SharedLab(bridge, binding, project_only=local)
    result = {"project": binding["project_name"], "lab": binding["lab_name"],
              "coverage": "limited", "automatic_research": bool(shared.targets), "hits": []}
    if not shared.targets:
        return result
    # A project filter narrows matches. A workspace restriction also excludes
    # external dependencies, making the corresponding reviews incomplete.
    targets = shared.targets.values()
    if local:
        result.update(project_only=True, search_project=binding["project_name"])
    elif "project" in arguments or "lab" in arguments:
        selected = bridge.read_destination(binding, arguments)
        if selected["lab"] != shared.directory or selected["project"] not in shared.targets:
            raise ValueError("Topic search requires a participating project in the active lab.")
        targets = [shared.targets[selected["project"]]]
        result["search_project"] = selected["project_name"]
    result["archive_access"] = archive_access(shared.active)
    result["next_action"] = ("Check originals and notices. Reuse relevant evidence. "
                             "Link records you used in references.")
    guidance = ("If a quick, low-risk check of available data can help answer the question within scope "
                "and existing permissions, do it now. Skip redundant work. Check independently when feasible. "
                "Report conflicting evidence and missing context. Leave unapproved work as a proposal. "
                "Stop when answered or out of evidence.")
    try:
        shared.load_snapshots()
    except ArchiveUnavailable as error:
        # A local receipt alone cannot establish current visibility or standing.
        check_configuration(bridge)
        with bridge.open() as db:
            check_route(db, binding)
            waiting = bridge.pending_findings(db, binding)
            snapshots = receipt_snapshots.pending(bridge, db, binding)
            if snapshots:
                result["pending_snapshots"] = snapshots
        return {**result, "coverage": "unavailable", "pending_findings": waiting,
                "local_retry": str(error),
                "next_action": f"Prior work could not be checked. Continue with local sources only. {guidance} "
                               "Use record_finding to queue new authorized findings and artifacts locally. "
                               "Report pending delivery. Respect explicit read-only or no-save requests."}
    with bridge.open() as db:
        waiting = bridge.pending_findings(db, binding)
        if waiting:
            result["pending_findings"] = waiting

        db.execute("BEGIN")
        snapshots = sum(receipt_snapshots.pending(bridge, db, target) for target in targets)
        if snapshots:
            result.update(pending_snapshots=snapshots, native_incomplete=True)
        records, terms = topic_parts(topics)
        groups = [([record], 1) for record in records]
        if terms:
            groups.append((terms, limit))
        selected, resume = {}, None
        for group, size in groups:
            if len(selected) >= limit:
                break
            batch = topic_matches(db, shared, targets, group, size, methods_only, detail,
                                  receipts_only="source" in arguments)
            if batch.get("native_incomplete"):
                result["native_incomplete"] = True
            if len(groups) == 1:
                resume = batch.get("resume_search")
            for hit in batch["hits"]:
                selected.setdefault(hit["record_id"], hit)
        result["hits"] = list(selected.values())[:limit]
        if "source" not in arguments:
            definition_matches(bridge, db, shared, targets, topics, result, limit, methods_only=methods_only)
        if any(hit.get("shared_source_count") for hit in result["hits"]):
            result["next_action"] = (
                "Peer warning counts cover the visible scan even when lists are shortened. "
                "Inspect notices. Read each distinct source extent once. Copies cannot fill evidence gaps. "
                + result["next_action"]
            )
        # Distinguish an empty authorized search set from a lexical miss.
        # No conclusion about other labs or unpublished inputs follows.
        searchable = "source" not in arguments and ("science" in result or
                                                   any(t["project"] in shared.snapshots for t in targets))
        if not result["hits"] and not searchable and not any(
                db.execute("SELECT 1" + CONFIRMED_RESEARCH + " LIMIT 1", (t["project"], t["lab"])).fetchone()
                for t in targets):
            result["empty_search_scope"] = True
            result["next_action"] = (
                "No confirmed receipts or searchable snapshots in scope. Check authorized local data."
            )
        elif not result["hits"]:
            result["next_action"] = "Stop repeating this lookup. Check local data and state gaps."
        if resume and len(result["hits"]) < limit:
            result.update(resume_search=resume, resume_head=shared.active["search_head"])
            result["next_action"] = (
                "For one more page in the active project, pass resume_search unchanged to lookup_research. "
                "Keep earlier gaps and skip duplicate IDs. Check originals and notices before reuse."
            )
        elif local and not result["hits"]:
            result["next_action"] = (
                "No project match. Keep project_only when restricted. Search other projects in the same local archive "
                "only if permitted. No other workspace files are read."
            )
        result["next_action"] += (f" {guidance} Use record_finding with sources and artifacts for new results "
                                  "unless read-only or no-save.")
        if methods_only:
            result["methods_only"] = True
            result["next_action"] += " Search covers plans, method records, decisions and relevant definitions."
        if "source" not in arguments and not ID.fullmatch(topics[0]):
            if archive_access(shared.active):
                result["next_action"] += (
                    " For rules see science and view=study. Test choices with investigate_research or revisit "
                    "decisions with view=revisit and policy. Separate plans, observations and independent "
                    "comparisons. Preserve qualitative evidence."
                )
            else:
                result["next_action"] += " Native studies are unavailable here. Skip study calls. Do not change permissions."
        if result.get("native_incomplete"):
            result["next_action"] += " The scoped search was incomplete. A miss cannot establish absence."
        if snapshots:
            result["next_action"] += (" Confirmed records await search snapshots. Inspect known findings with "
                                      "view=evidence in the same scope or retry delivery in the original project.")
    check_configuration(bridge)
    with bridge.open() as db:
        check_route(db, binding)
    return result
