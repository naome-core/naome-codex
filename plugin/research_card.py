"""Presentation of confirmed research records and authorized search hits over MCP Apps."""

from benchmark import comparison_view
from card_resource import DETAILS_KEY
from claim_review import ReviewGraph, initial_readings, linked, resolve_reading, reuse_review, validate_replacement
from evidence import EVALUATION, ID, question_targets, reading_value, signed, text_field, workflow_value


def measurement_display(reading):
    # Keep exact integers when the widget decodes the JSON in JavaScript.
    if "positions" in reading:
        return {"positions": [str(value) for value in reading["positions"]], "unit": reading["unit"]}
    return {"quantity": reading["quantity"], "value": str(reading["value"]), "unit": reading["unit"]}


def research_text(fields):
    for key in ("summary", "statement", "reason", "note", "finding", "conclusion", "result", "detail",
                "objective", "question", "decision"):
        value = fields.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def card_details(fields, kind=None):
    """Keep authored evaluations separate from judgments and measurement checks."""
    details = {}
    if kind in ("derivation", "result"):
        evaluation = fields.get("evaluation")
        authored = workflow_value(evaluation, EVALUATION)
        if authored:
            details.update({key: value for key, value in authored.items() if key != "observed_outcome"})
        elif isinstance(evaluation, dict):
            # Preserve declared limits when the author supplied no recognized verdict.
            details.update({k: evaluation[k] for k in ("limits", "next_check") if text_field(evaluation.get(k))})
    elif kind in ("occurrence", "measurement", "observation"):
        details.update({k: fields[k] for k in ("limits", "next_check") if text_field(fields.get(k))})
    comparison = comparison_view(fields.get("benchmark"))
    if comparison:
        details["benchmark"] = {**comparison, "metrics": [
            {**metric, "values": list(map(str, metric["values"]))} for metric in comparison["metrics"]]}
    if kind == "derivation" and fields.get("rule") == "defined-study":
        details["comparison"] = {name: fields[name] for name in
                                 ("criterion_met", "tested", "registered", "observations", "use_range", "reassess_when")
                                 if name in fields}
    if fields.get("execution_status") == "failed":
        details["failed"] = True
    return details


def reading_context(graph, identifier, document, review):
    """Use only the review's selection and evidence visible in the same project or snapshot."""
    kind = document["kind"]
    check = {}
    original = current = None
    if kind == "claim":
        readings = initial_readings(document)
        assertion = document["fields"].get("assertion")
        if len(readings) == 1 and isinstance(assertion, dict):
            original = readings[0]
            if signed(assertion.get("difference_above")) and text_field(assertion.get("unit")):
                check.update(threshold=str(assertion["difference_above"]), unit=assertion["unit"])
            if review.get("state") in ("supported_by_reading", "refuted_by_reading"):
                current = review.get("reading")
    elif kind == "notice" and linked(document, "replacement-reading"):
        versions = linked(document, "source-version")
        if len(versions) == 1:
            original = versions[0]
    elif kind == "occurrence" and review.get("notices") and "unit" in document["fields"]:
        original = identifier

    if original and kind != "claim" and not (graph.snapshot and graph.snapshot.policy):
        # A notice alone has no standing. Apply the same complete-chain check as a claim.
        notices, limited = graph.notices(original)
        review = {"notices": sorted(notices), "limited_coverage": limited}
        if notices and not limited and (kind != "notice" or identifier in notices):
            current = resolve_reading(graph, original, notices, review)

    def reasons(identifiers):
        texts = []
        for ref in identifiers[-4:]:
            notice = graph.document(ref)
            if notice and notice["kind"] == "notice":
                reason = notice["fields"].get("reason") or research_text(notice["fields"])
                if isinstance(reason, str) and reason and reason not in texts:
                    texts.append(reason)
        return texts

    objections = review.get("disputed_by", [])
    notices = [ref for ref in review.get("notices", []) if ref not in objections]
    causes = reasons(notices)
    if causes:
        check["reasons"] = causes
    if objections or review.get("competing_replacements"):
        check.update(conflict=True, objections=reasons(objections))
        # Candidates explain the dispute. None of them becomes the current reading.
        candidates = {}
        for ref in notices[-4:]:
            notice = graph.document(ref)
            if not notice or notice["kind"] != "notice":
                continue
            sources, replacements = linked(notice, "source-version"), linked(notice, "replacement-reading")
            if len(sources) != 1 or len(replacements) != 1:
                continue
            old, new = graph.document(sources[0]), graph.document(replacements[0])
            if not old or not new:
                continue
            try:
                validate_replacement(old, new)
            except ValueError:
                continue
            candidates[sources[0]] = measurement_display(reading_value(old))
            candidates[replacements[0]] = measurement_display(reading_value(new))
        if candidates:
            check["alternatives"] = list(candidates.values())
            check["readings"] = list(candidates)
    if current and not review.get("limited_coverage"):
        try:
            reading = measurement_display(reading_value(graph.document(current)))
            if original != current:
                check["previous"] = measurement_display(reading_value(graph.document(original)))
            check["current"] = reading
        except (KeyError, TypeError, ValueError):
            # An inaccessible reading must never appear as an accepted replacement.
            pass
    return {"reading_check": check} if check else {}


def has_revision(graph, identifier, question):
    """A later version must explicitly revise this result under the same question."""
    if graph.historical:
        if not graph.document(question):
            return False
        rows = graph.snapshot.question_records(question)["records"]
        return any(row["kind"] == "derivation" and question_targets(row) == {question}
                   and identifier in linked(row, "previous-version") for row in rows)
    return graph.db.execute("""
        SELECT 1 FROM journal_link revision
        JOIN journal_link context ON context.owner=revision.owner AND context.role='question' AND context.target=?
        JOIN entry e ON e.record=revision.owner JOIN binding b ON b.session=e.session
        WHERE revision.role='previous-version' AND revision.target=? AND b.project=? AND b.lab=?
          AND e.event NOT GLOB 'protocol:*' AND json_extract(e.document,'$.kind')='derivation'
          AND json_type(e.document,'$.fields.evaluation')='object' LIMIT 1
        """, (question, identifier, graph.binding["project"], graph.binding["lab"])).fetchone() is not None


def record_context(graph, identifier, document, review):
    fields, kind = document["fields"], document["kind"]
    details = card_details(fields, kind)
    details.update(reading_context(graph, identifier, document, review))
    summary = research_text(fields)
    if summary and kind != "assessment":
        details["summary"] = summary
    if (kind, fields.get("category")) in (("occurrence", "limitation"), ("claim", "hypothesis")):
        details["category"] = fields["category"]
    if kind == "derivation" and "outcome" in details:
        questions = question_targets(document)
        if len(questions) == 1 and has_revision(graph, identifier, next(iter(questions))):
            details["superseded"] = True
        previous = linked(document, "previous-version")
        prior = graph.document(previous[0]) if len(previous) == 1 else None
        if (prior and prior["kind"] == kind and len(questions) == 1 and question_targets(prior) == questions
                and prior["scope"] == document["scope"]):
            details["previous_summary"] = research_text(prior["fields"])
    if kind == "notice" and "reading_check" not in details:
        targets = linked(document, "target") + linked(document, "source-version")
        target = graph.document(targets[0]) if len(targets) == 1 else None
        if target and target["scope"] == document["scope"] and target["kind"] != "assessment":
            details["affected_summary"] = research_text(target["fields"])
    return details


def reviewed_content(bridge, db, binding, identifier, document, snapshot=None, *, historical=False, cards=None):
    """Collect presentation data only on display requests, before the enclosing authorization recheck."""
    status = reuse_review(bridge, db, binding, identifier, document, snapshot, historical=historical)
    if cards is not None:
        graph = ReviewGraph(bridge, db, binding, snapshot, historical)
        details = record_context(graph, identifier, document, status.get("review", {}))
        if document["kind"] == "occurrence":
            try:
                details["measurement_display"] = measurement_display(reading_value(document))
            except ValueError:
                pass
        cards[identifier] = details
    return status


def card_data(receipt, category, title, fields, details):
    record_id = receipt["local_record"]
    if not isinstance(record_id, str) or not ID.fullmatch(record_id):
        return {}
    summary = fields["summary"]
    details = {**card_details(fields, receipt.get("kind", category)), **details}
    if "measurement" in details:
        details = {**details, "measurement_display": measurement_display(details["measurement"])}
    return {
        "structuredContent": {"record_id": record_id, "title": title, "category": category,
                              "project": receipt["project"], "lab": receipt["lab"], "summary": summary_preview(summary)},
        "_meta": {DETAILS_KEY: {"record_id": record_id, "summary": summary, "sources": fields["sources"],
                               **details}},
    }


def recent_card_data(receipts, cards=None):
    records = []
    details = {}
    for receipt in receipts:
        record = receipt.copy()
        summary = record.pop("summary")
        projection = cards[record["record_id"]] if cards is not None else card_details(record, record.get("category"))
        detail = {"sources": record.pop("sources"), "linked_records": record.pop("linked_records"), **projection}
        detail.pop("category", None)
        record.pop("evaluation", None)
        for key in ("inputs", "measurement", "coverage", "review", "assessment_history"):
            if key in record:
                detail[key] = record.pop(key)
        if "measurement" in detail:
            detail["measurement_display"] = measurement_display(detail["measurement"])
        if isinstance(summary, str) and summary.strip():
            record["preview"] = summary_preview(summary)
            detail["summary"] = summary
        if any(detail.values()):
            details[record["record_id"]] = detail
        records.append(record)
    return records, details


def summary_preview(summary, limit=160):
    return summary if len(summary) <= limit else summary[:limit - 1].rstrip() + "…"
