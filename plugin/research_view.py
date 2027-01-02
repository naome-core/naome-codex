"""Read acknowledged work in progress and scoped native research reports."""


import wire_json
from archive_search import RECEIPT_SOURCE, recheck_evidence, recheck_read
from claim_review import ReviewGraph, documents_at, live_impact, reuse_review, review
from evidence import (
    DESIGN, EVALUATION, ID, contrast_hypotheses,
    plan_contrast, question_targets, reading_value, record_details, workflow_value,
)
from journal import CONFIRMED_RESEARCH
from pinned_evidence import PinnedEvidence
from protocol_capture import archive_access
from question_view import LIMIT, question_view, scoped_data, scoped_text
from protocol_cli import DeliveryError
from protocol_tools import Protocol, enabled, identifier as checked_id, label, options, validate
from routing import SharedLab, project_only
from study import resume_study
from research_card import measurement_display, record_context, research_text, reviewed_content, summary_preview

CARD_TEXT_LIMIT = 8
WORKFLOW_READ_LIMIT = 16
WORKFLOW_TEXT_LIMIT = 12_000
WORKFLOW_FIELDS = {"plan": ("design", DESIGN), "derivation": ("evaluation", EVALUATION)}
CARD_TEXT_KINDS = ("question", "claim", "derivation", "notice", "decision", "closure", "occurrence", "plan")
RECEIPT_DESTINATION = (" CROSS JOIN binding b ON b.session=e.session "
                       "WHERE b.project=? AND b.lab=? AND e.record IS NOT NULL AND e.event NOT GLOB 'protocol:*'")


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
        citing = wire_json.loads(row["document"])
        dependents.append({"record_id": row["record"], "kind": citing["kind"], "title": citing["subject"],
                           "roles": sorted({edge["role"] for edge in citing["inputs"] if edge["target"] == identifier})})
    return {"dependents": dependents, "limited_coverage": len(incoming) > LIMIT}


def receipt_view(bridge, target, identifier, *, include_dependents=True, cards=None):
    args = (target["project"], target["lab"])
    with bridge.open() as db:
        db.execute("BEGIN")
        row = db.execute("SELECT e.document,e.captured_at FROM entry e" + RECEIPT_DESTINATION + " AND e.record=? LIMIT 1",
                         (*args, identifier)).fetchone()
        if row is None:
            return None
        related = receipt_dependents(db, target, identifier, include_details=include_dependents)
        document = wire_json.loads(row["document"])
        snapshot = bridge.pinned_evidence(target)
        status = reviewed_content(bridge, db, target, identifier, document, snapshot, cards=cards)
    return {"source": RECEIPT_SOURCE, "kind": document["kind"], "title": document["subject"],
            "fields": document["fields"], **status, **record_details(document), **related,
            "captured_at": row["captured_at"].replace(" ", "T") + "Z"}


def displayed_measurement(document, read_unit=None):
    """Preserve the recorded value and notation without calculating or converting it."""
    if document["kind"] != "occurrence":
        return None
    try:
        return reading_value(document)
    except ValueError:
        pass
    value = document["fields"].get("value")
    units = [e["target"] for e in document["inputs"] if e["role"] == "unit"]
    if not (read_unit and len(units) == 1 and isinstance(value, list) and len(value) == 2
            and all(type(n) is int for n in value) and value[1] > 0):
        return None
    unit = read_unit(units[0])
    definition = unit["fields"].get("definition") if unit and unit["kind"] == "profile" else None
    if isinstance(definition, dict) and definition.get("type") == "unit" and isinstance(definition.get("symbol"), str):
        return {"quantity": document["subject"], "unit": definition["symbol"],
                "value": str(value[0]) if value[1] == 1 else f"{value[0]}/{value[1]}"}
    return None


def unit_reader(pinned):
    # Only an explicitly authorized archive-wide request may read the other scope.
    return PinnedEvidence(pinned.bridge, pinned.lab,
                          (pinned.head, "science-definition/1", pinned.executable)).document


def snapshot_record(pinned, identifier, *, archive_access=False, cards=None):
    document = pinned.document(identifier) if pinned else None
    if not document:
        return None
    links = document["inputs"]
    visible = [edge for edge in links[:LIMIT] if pinned.document(edge["target"])]
    with pinned.bridge.open() as db:
        status = reviewed_content(pinned.bridge, db, {"project": pinned.scope, "lab": pinned.lab},
                                  identifier, document, pinned, historical=True, cards=cards)
    reading = displayed_measurement(document, unit_reader(pinned) if archive_access else None)
    return {"source": "protocol_snapshot", "head": pinned.head, "scope": pinned.scope, **status,
            "kind": document["kind"], "title": document["subject"], "fields": document["fields"],
            **({"measurement": reading} if reading else {}),
            "inputs": visible, "linked_records": list(dict.fromkeys(edge["target"] for edge in visible)),
            "limited_coverage": len(visible) != len(links)}


def exact_search_record(bridge, target, arguments, report):
    identifier = report["hits"][0]["record_id"]
    snapshot = bridge.configured_snapshot(target)
    if report.get("source") == RECEIPT_SOURCE:
        data = receipt_view(bridge, target, identifier, include_dependents=False)
    else:
        pinned = (PinnedEvidence(bridge, target["lab"], (report["head"], report["scope"], snapshot[2]), report.get("policy"))
                  if "head" in arguments else bridge.pinned_evidence(target))
        data = snapshot_record(pinned, identifier, archive_access="head" in arguments)
    if data is None:
        raise DeliveryError("The record could no longer be read in the selected search source.")
    for key in ("review", "assessment_history"):
        if key in report["hits"][0]:
            data[key] = report["hits"][0][key]
    if "head" in arguments and not bridge.configuration_current():
        raise DeliveryError("Archive permissions changed during lookup.")
    selected = recheck_read(target, arguments, snapshot)
    return {"project": selected["project_name"], "lab": selected["lab_name"], "record_id": identifier,
            "view": "record", "scope": report["scope"], **data}


def scoped_contrast(document, visible, read_document):
    contrast = plan_contrast(document)
    if (contrast and contrast["predictions"].keys() <= visible
            and contrast_hypotheses(contrast["predictions"], question_targets(document), read_document)):
        return contrast
    return None


def workflow_evidence(document, visible, read_unit):
    fields = document["fields"]
    keys = ("acquisition", "execution_status", "exit_code", "tool_name", "execution_source",
            "action_type", "costs", "criterion_met", "reassess_when", "use_range", "benchmark")
    evidence = {key: fields[key] for key in keys if key in fields}
    reading = displayed_measurement(document, read_unit)
    if reading:
        evidence["measurement"] = reading
    return scoped_data(evidence, visible)


def add_workflow(report, root, read_document, read_unit=None):
    records = report["records"]
    indexed = {row["record_id"]: row for row in records}
    visible = indexed.keys()
    candidates = {ref: row for ref, row in indexed.items() if row["kind"] in WORKFLOW_FIELDS
                  and any(edge["role"] == "question" and edge["target"] == root for edge in row["inputs"])}
    predecessors = {}
    for identifier, row in candidates.items():
        for edge in row["inputs"]:
            previous = candidates.get(edge["target"])
            if edge["role"] == "previous-version" and previous and previous["kind"] == row["kind"]:
                predecessors.setdefault(edge["target"], []).append(identifier)
    preferred = sorted(candidates, key=lambda identifier: (identifier in predecessors,
                                                           candidates[identifier]["kind"] == "plan"))
    ordered = {}
    for identifier in preferred:
        ordered[identifier] = None
        # A current evaluation needs the exact plan that set its criterion, even if the plan was later revised.
        for edge in candidates[identifier]["inputs"]:
            if edge["role"] == "plan" and edge["target"] in candidates:
                ordered[edge["target"]] = None
    for row in records:
        if row["kind"] == "occurrence":
            ordered.setdefault(row["record_id"], None)
    text_remaining = WORKFLOW_TEXT_LIMIT
    incomplete = len(ordered) > WORKFLOW_READ_LIMIT
    contrast_incomplete = False
    for identifier in list(ordered)[:WORKFLOW_READ_LIMIT]:
        row = indexed[identifier]
        document = read_document(identifier)
        if not document or document["kind"] != row["kind"]:
            incomplete = True
            continue
        evidence = workflow_evidence(document, visible, read_unit)
        if evidence:
            size = len(wire_json.dumps(evidence, ensure_ascii=False))
            if size <= text_remaining:
                text_remaining -= size
                row.update(evidence)
            else:
                incomplete = True
        if identifier not in candidates or question_targets(document) != {root}:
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
    if incomplete:
        report["limited_coverage"] = True
        report["coverage_reasons"].append("workflow_details_incomplete")
    if contrast_incomplete:
        report["limited_coverage"] = True
        report["coverage_reasons"].append("contrast_check_incomplete")


def workflow_reader(db, target, pinned, visible):
    # The native graph already established which exact IDs are readable at this head and scope.
    receipts = documents_at(db, target, visible)
    return lambda ref: receipts[ref] if ref in receipts and receipts[ref]["scope"] == pinned.scope else pinned.document(ref)


def question_card_content(rows, graph, read_unit=None):
    earlier = {edge["target"] for row in rows if row["kind"] == "derivation"
               for edge in row["inputs"] if edge["role"] == "previous-version"}
    candidates = [row for row in rows if row["kind"] in CARD_TEXT_KINDS]
    candidates.sort(key=lambda row: (row["record_id"] in earlier, CARD_TEXT_KINDS.index(row["kind"])))
    content = {}
    for row in candidates[:CARD_TEXT_LIMIT]:
        identifier = row["record_id"]
        document = graph.document(identifier)
        if document is None:
            continue
        status = row.get("review")
        if status is None and graph.historical and row["kind"] in ("claim", "derivation", "occurrence"):
            status = reuse_review(graph.bridge, graph.db, graph.binding, identifier, document,
                                  graph.snapshot, historical=True).get("review")
        display = record_context(graph, identifier, document, status or {})
        if status and "review" not in row:
            display["review"] = status
        reading = displayed_measurement(document, read_unit)
        if reading:
            display["measurement"] = measurement_display(reading)
        if display:
            content[identifier] = display
    return content


def journal_question(bridge, target, root, scope, include_question_content, include_workflow):
    if scope != target["project"]:
        raise ValueError("No confirmed Codex question at this ID in the selected scope.")
    select = "SELECT e.record, e.document"
    destination = (target["project"], target["lab"])
    reasons = {"codex_receipts_only"}
    with bridge.open() as db:
        db.execute("BEGIN")
        question = db.execute(select + CONFIRMED_RESEARCH + " AND e.record=? LIMIT 1",
                              (*destination, root)).fetchone()
        document = wire_json.loads(question["document"]) if question else None
        if not document or document["kind"] != "question":
            raise ValueError("No confirmed Codex question at this ID in the selected scope.")
        # Walk the link and record indexes before filtering journal destinations.
        related = db.execute(
            select + ", MAX(e.rowid) AS latest FROM "
            "(SELECT owner AS record FROM journal_link WHERE target=? "
            "UNION SELECT target FROM journal_link WHERE owner=?) links "
            "CROSS JOIN entry e ON e.record=links.record CROSS JOIN binding b ON b.session=e.session "
            "WHERE b.project=? AND b.lab=? AND e.record IS NOT NULL AND "
            "(e.event GLOB 'research:*' OR json_extract(e.document,'$.fields.acquisition') "
            "IN ('tool_structured_content','codex_shell')) AND e.record<>? "
            "GROUP BY e.record ORDER BY latest DESC LIMIT ?",
            (root, root, *destination, root, LIMIT),
        ).fetchall()
        if len(related) == LIMIT:
            reasons.add("display_limit")
        documents = {root: document}
        documents.update((row["record"], wire_json.loads(row["document"])) for row in related[:LIMIT - 1])
        rows = []
        for identifier, doc in documents.items():
            inputs = [edge for edge in doc["inputs"] if edge["target"] in documents]
            if len(inputs) != len(doc["inputs"]):
                reasons.add("linked_records_omitted")
            row = {"record_id": identifier, "kind": doc["kind"], "title": doc["subject"],
                   "text": summary_preview(research_text(doc["fields"])), "inputs": inputs}
            row.update(reuse_review(bridge, db, target, identifier, doc))
            if row.get("review", {}).get("limited_coverage"):
                reasons.add("claim_review_incomplete")
            rows.append(row)
        report = {"source": RECEIPT_SOURCE, "scope": scope, "records": rows,
                  "limited_coverage": True, "coverage_reasons": sorted(reasons)}
        if include_workflow:
            add_workflow(report, root, documents.get)
        if include_question_content:
            graph = ReviewGraph(bridge, db, target, None)
            graph.documents.update(documents)
            report["card_content"] = question_card_content(rows, graph)
    return report


def native_question(bridge, binding, arguments, *, card=False):
    """Keep the original report for agents and project just the question's scope for a card."""
    with bridge.open() as db:
        protocol = Protocol(bridge, db, binding)
        options = dict(arguments)
        include_workflow = enabled(options, "include_workflow")
        options.pop("include_workflow", None)
        if card:
            options.setdefault("budget", 512)
        report = protocol.run("inspect_research", dict(options))
        if not (card or include_workflow):
            return report
        root, head = options["record_id"], options["head"]
        question = next((r for r in report["records"] if r["id"] == root and r["kind"] == "question"), None)
        if not question:
            raise DeliveryError("The question is unavailable in this inventory.")
        scope = question["scope"]
        pinned = PinnedEvidence(bridge, binding["lab"], (head, scope, protocol.lab["nao"] or bridge.nao), options.get("policy"))
        projected = question_view(report, root, head, scope)
        pinned.questions[root] = projected
        if include_workflow:
            add_workflow(projected, root, pinned.document, unit_reader(pinned))
        if card:
            graph = ReviewGraph(bridge, db, binding, pinned, historical=True)
            content = question_card_content(projected["records"], graph, unit_reader(pinned))
            result = {"project": binding["project_name"], "lab": binding["lab_name"], "view": "question",
                      "record_id": root, "source": "protocol_snapshot", "scope": scope, "head": head,
                      "card_content": content, **projected}
        else:
            # Keep the canonical links, branches and diagnostics even when enrichment
            # of Codex-created designs and evaluations is incomplete.
            result = {**report, "codex_workflow": projected}
        protocol.recheck()
        return result


def native_record(bridge, binding, arguments, *, cards=None):
    with bridge.open() as db:
        protocol = Protocol(bridge, db, binding)
        params = dict(arguments)
        local = project_only(params)
        params.pop("project_only", None)
        if local:
            shared = SharedLab(bridge, binding, head=checked_id(params["head"]), project_only=True)
            root = checked_id(params.get("record_id"))
            receipt = shared.receipt(db, root)
            if binding["project"] not in shared.targets or not (
                    (receipt and receipt["project"] == binding["project"]) or shared.put_receipt(db, binding, root)
                    or shared.study_assessment(db, root)):
                raise ValueError("This project has no receipt for the selected record at this inventory.")
        policy = checked_id(params.pop("policy")) if "policy" in params else None
        doc = protocol.run("inspect_research", {**params, "view": "record"})
        if local and doc["scope"] != binding["project"]:
            raise ValueError("Select a record in the active project scope. Inspect definitions using view=study.")
        root, head = doc["record_id"], doc["head"]
        pinned = PinnedEvidence(bridge, binding["lab"], (head, doc["scope"], protocol.lab["nao"] or bridge.nao), policy)
        pinned.documents[root] = doc
        record = snapshot_record(pinned, root, archive_access=True, cards=cards)
        protocol.recheck()
        return {"project": binding["project_name"], "lab": binding["lab_name"], "view": "record",
                "record_id": root, **record}


def resume_research(bridge, binding, arguments):
    validate(arguments, ("question",), ("head", "scope", "policy", "plan", "include_workflow"))
    records = {key: checked_id(arguments[key]) for key in ("question", "plan") if key in arguments}
    workflow = enabled(arguments, "include_workflow")
    result = dict(records)
    request = {"view": "question", "record_id": records["question"], "include_workflow": True}
    if not binding["lab"]:
        raise ValueError("Select an enrolled lab first.")
    bridge.require_lab(binding["lab"])
    if "head" in arguments:
        with bridge.open() as db:
            protocol = Protocol(bridge, db, binding)
            head = checked_id(arguments["head"])
            scope = label(arguments.get("scope", bridge.configured_snapshot(binding)[1]))
            result.update(head=head, scope=scope)
            documents = {}
            for ref in records.values():
                doc = protocol.run("inspect_research", {"view": "record", "head": head, "record_id": ref})
                if doc["scope"] != scope:
                    raise ValueError("Choose research within the selected scope.")
                documents[ref] = doc
        if workflow:
            request["head"] = head
            if "policy" in arguments:
                request["policy"] = arguments["policy"]
            result["workflow"] = native_question(bridge, binding, request)
        elif "policy" in arguments:
            raise ValueError("Use a policy with include_workflow at an explicit head.")
    else:
        if {"scope", "policy"} & arguments.keys():
            raise ValueError("Use an explicit scope or policy only at an explicit head.")
        links = [{"role": role, "target": ref} for role, ref in records.items()]
        try:
            with bridge.open() as db:
                documents = bridge.validate_inputs(db, binding, "observation", links)
        except ValueError as error:
            raise ValueError("Choose confirmed research from the selected project and lab.") from error
        if workflow:
            result["workflow"] = inspect_research(bridge, binding, request)
        recheck_evidence(bridge, binding, arguments)
    resume_study(bridge, binding, records["question"], records.get("plan"), documents)
    return result


def inspect_research(bridge, binding, arguments, *, cards=None, include_dependents=True):
    view = arguments.get("view", "record")
    if view == "record" and arguments.get("project_only") is True:
        raise ValueError("A project_only record or summary requires an authorized head. "
                         "For a finding without a head, keep project_only and use view=evidence.")
    include_workflow = arguments.get("include_workflow", False)
    if "include_workflow" in arguments and (view != "question" or type(include_workflow) is not bool):
        raise ValueError("Use a boolean include_workflow only with view=question.")
    root = arguments.get("record_id")
    extra = {"budget", "byte_limit"} if view == "impact" else set()
    if (arguments.keys() - {"project", "lab", "record_id", "view", "include_workflow"} - extra
            or view not in ("record", "question", "impact", "live_impact") or not isinstance(root, str) or not ID.fullmatch(root)):
        raise ValueError("Provide a record ID and a supported research view.")
    target = bridge.read_destination(binding, arguments)
    result = {"project": target["project_name"], "lab": target["lab_name"], "record_id": root, "view": view}
    bridge.require_lab(target["lab"])
    if view in ("record", "live_impact"):
        receipt = (receipt_view(bridge, target, root, include_dependents=include_dependents, cards=cards) if view == "record" else
                   {"source": RECEIPT_SOURCE, **live_impact(bridge, target, root)})
        if receipt is None:
            receipt = snapshot_record(bridge.pinned_evidence(target), root, cards=cards)
            if receipt is None:
                raise ValueError("No confirmed receipt or readable record in the approved snapshot and scope.")
        recheck_evidence(bridge, target, arguments)
        return {**result, **receipt}

    snapshot = bridge.configured_snapshot(target, required=view != "question")
    head, scope, executable = snapshot
    if head is None:
        data = journal_question(bridge, target, root, scope, cards is not None, include_workflow)
        recheck_read(target, arguments, snapshot)
        return {**result, **data}
    if view == "question":
        native = bridge.call(target["lab"], "question", root, "--head", head, "--budget", "512",
                             executable=executable, timeout=8)
        data = question_view(native, root, head, scope)
        pinned = bridge.pinned_evidence(target)
        pinned.questions[root] = data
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
                add_workflow(data, root, workflow_reader(db, target, pinned, visible))
            if cards is not None:
                graph = ReviewGraph(bridge, db, target, pinned, historical=True)
                result["card_content"] = question_card_content(data["records"], graph)
    else:
        pinned = bridge.pinned_evidence(target)

        def scoped_kind(identifier):
            document = pinned.document(identifier)
            return document["kind"] if document else None

        if scoped_kind(root) != "notice":
            raise ValueError("The approved snapshot has no readable notice at this ID in the selected scope.")
        controls = {"budget": 512, **arguments}
        flags = options(controls, ("budget", "byte_limit"))
        if controls["budget"] > 512:
            raise ValueError("Scoped impact reads allow at most 512 steps.")
        reports = []
        native = bridge.call(target["lab"], "impact", head, root, *flags, executable=executable,
                             timeout=8, reports=reports)
        # A scoped projection cannot disclose another scope's IDs, suffix cursor or read volume.
        data = {k: native[k] for k in ("budget", "byte_limit", "byte_limit_reached", "policy_applied")}
        data.update(request=arguments, advisory=True, limited_coverage=bool(native["frontier"] or native.get("unscanned")),
                    bytes_read=native["bytes_read"] if archive_access(bridge.configured_lab(target)) else None,
                    cli=[{k: reports[-1][k] for k in ("command", "status", "next_action", "effect")}])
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
    recheck_read(target, arguments, snapshot)
    return {**result, "source": "protocol_snapshot", "head": head, "scope": scope, **data}
