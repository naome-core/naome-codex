"""Small model-facing responses. Full records and widget payloads stay available."""

from benchmark import comparison_view
from bridge import digest
from evidence import ID, reading_value
from research_card import summary_preview


def select(data, *keys):
    return {key: data[key] for key in keys if key in data}


def review_required(status):
    return status.get("review", {}).get("state") in {"needs_review", "incomplete", "refuted_by_reading"}


def assessment_summary(row):
    item = select(row, "record_id", "assessment_status", "report_unavailable", "reported_standing", "open_checks",
                  "reassessed_from", "visible_reassessments", "reassessment_omitted")
    typed = [name for name in ("judgment", "synthesis", "interpretations") if name in row]
    if typed:
        item["typed_outputs"] = typed
    return item


def assessment_history(record):
    if "assessment" in record:
        return {"assessment": assessment_summary(record["assessment"])}
    history = record.get("assessment_history")
    if not history:
        return {}
    rows = [assessment_summary(row) for row in history["records"]]
    return {"assessment_history": {**history, "records": rows}}


def finding_view(kind, fields, inputs=()):
    comparison = comparison_view(fields.get("benchmark"))
    if comparison:
        artifact = fields.get("artifact")
        descriptor = artifact.get("descriptor") if isinstance(artifact, dict) else None
        source = (isinstance(descriptor, str) and ID.fullmatch(descriptor)
                  and any(edge.get("role") == "payload" and edge.get("target") == descriptor for edge in inputs))
        return {"benchmark": comparison, **({"source_record": descriptor} if source else {})}
    if kind not in {"result", "derivation"}:
        return {}
    summary, evaluation = fields.get("summary"), fields.get("evaluation")
    result = {}
    if isinstance(summary, str) and summary:
        result["summary"] = summary_preview(summary, 760)
        if len(summary) > 760:
            result["finding_truncated"] = True
    limits = evaluation.get("limits") if isinstance(evaluation, dict) else None
    if isinstance(limits, str) and limits:
        result["limits"] = summary_preview(limits, 400)
    return result


def recent_view(receipt):
    records = []
    for record in receipt["records"]:
        row = select(record, "record_id", "category", "title", "measurement", "coverage", "review")
        row.update(assessment_history(record))
        finding = finding_view(record["category"], record, record.get("inputs", ()))
        if review_required(record):
            row["inspect_before_reuse"] = True
            # The original measured series is evidence, distinct from its interpretation.
            row.update(select(finding, "benchmark", "source_record"))
            records.append(row)
            continue
        if finding:
            row.update(finding)
        elif record.get("summary"):
            row["summary"] = summary_preview(record["summary"])
        records.append(row)
    return {**receipt, "records": records}


def search_view(report):
    result = select(report, "project", "lab", "head", "scope", "policy", "source", "mode", "coverage", "after",
                    "pending_snapshots")
    if report["coverage"] != "complete":
        result.update(select(report, "limited_coverage"))
    result["hits"] = []
    for index, hit in enumerate(report["hits"]):
        preview = select(hit, "record_id", "kind", "subject", "exact_id", "review")
        preview.update(assessment_history(hit))
        finding = hit.get("finding_view")
        if review_required(hit):
            preview["inspect_before_reuse"] = True
            preview.update(select(finding or {}, "benchmark", "source_record"))
            result["hits"].append(preview)
            continue
        if finding:
            preview.update({("snippet" if key == "summary" else key): value for key, value in finding.items()})
        else:
            preview.update(select(hit, "snippet"))
        if index == 0 and "benchmark" in preview and "source_record" in preview and "review" not in preview:
            preview["read_hint"] = ("For the original report only, cite record_id and source_record. "
                                    "Check the current assessment before reusing a conclusion.")
        result["hits"].append(preview)
    return result


def seen(pages, binding, *content):
    """Remember fingerprints only, after the current read and all visibility checks."""
    if pages is None:
        return False
    key = digest([binding["codex_session"], binding["turn"], binding["project"], binding["lab"], *content])
    if key in pages:
        return True
    pages.append(key)
    return False


def related_view(report, pages, binding, arguments):
    """Keep live links. Omit only a previously listed set of equivalent, unflagged peers."""
    peers = report.get("shared_sources", [])
    if (len(peers) < 3 or report.get("review") or report.get("shared_source_warnings")
            or report.get("shared_sources_limited") or report.get("shared_source_scan_limited")):
        return report
    source = peers[0]["source"]
    if not all(p["source"] == source and p["same_extent"] and p["project"] == report["project"]
               and p["lab"] == report["lab"] and "review" not in p for p in peers):
        return report
    occurrences = sorted([source, *(p["record_id"] for p in peers)])
    repeated = seen(pages, binding, "same_extent", report["project"], report["lab"], report.get("head"),
                    report.get("project_only"), occurrences)
    if repeated and not arguments.get("expand"):
        del report["shared_sources"]
        report["repeated_source_set"] = True
        report["source_occurrence"] = source
        report["next_action"] = "Same source set. Links reflect this view. Use expand=true to resend peers."
    else:
        report["next_action"] = ("The visible copies were checked for notices. Check distinct evidence and gaps. "
                                 "Reopening each copy repeats this scan.")
    return report


def topic_view(report, pages, binding, arguments):
    """Shorten an already verified page without suppressing a change of standing."""
    if not report["hits"]:
        return report
    repeated = seen(pages, binding, "topic", arguments.get("detail", "compact"), report)
    if arguments.get("expand"):
        return report
    if repeated and not ID.fullmatch(arguments["topic"].strip()):
        report["repeated"] = True
        # Compaction must preserve the turn's recording instructions and coverage warnings.
        report["next_action"] = ("Same matches and evidence this turn. Use expand=true to resend. "
                                 + report["next_action"])
        for index, hit in enumerate(report["hits"]):
            if not hit.keys() & {"review", "inspect_before_reuse", "inspect_related_source", "reading_checks",
                                 "assessment", "assessment_history", "cited_assessments", "shared_source_scan_limited"}:
                report["hits"][index] = select(hit, "project", "lab", "record_id", "title", "category", "kind",
                                               "stage", "outcome", "evaluation_by", "shared_source_count",
                                               "shared_source_warnings")
    # Several occurrences can each link to every other occurrence. Factor the
    # peer rows once, preserving order, the exact source ID and extent equality.
    # Peer review puts warnings first. Always keep that prefix inline.
    groups = []
    table = {}
    for hit in report["hits"]:
        warnings = hit.get("shared_source_warnings", 0)
        peers = hit.get("shared_sources", [])[warnings:]
        if not peers or len({p["source"] for p in peers}) != 1 or any("review" in p for p in peers):
            continue
        rows = []
        for peer in peers:
            key = (peer["record_id"], peer["project"], peer["lab"], peer["same_extent"])
            rows.append(table.setdefault(key, len(table)))
        groups.append((hit, peers[0]["source"], rows))
    if sum(len(rows) for _, _, rows in groups) > len(table):
        report["shared_source_table"] = [
            {"record_id": record, "project": project, "lab": lab, "same_extent": same}
            for record, project, lab, same in table
        ]
        for hit, source, rows in groups:
            hit["shared_source_links"] = {"source": source, "rows": rows}
            del hit["shared_sources"][-len(rows):]
            if not hit["shared_sources"]:
                del hit["shared_sources"]
    return report


def question_card_view(report):
    result = select(report, "record_id", "view", "project", "lab", "source", "scope", "head",
                    "limited_coverage", "coverage_reasons")
    result["title"] = report["records"][0]["title"]
    return result


def record_view(record):
    fields = record["fields"]
    result = select(record, "record_id", "project", "lab", "source", "head", "scope", "title", "kind",
                    "limited_coverage", "measurement", "coverage", "review", "archive_state", "cited_assessments")
    result.update(assessment_history(record))
    finding = finding_view(record["kind"], fields, record.get("inputs", ()))
    result.update(finding)
    result.update(select(fields, "category", "statement", "execution_status", "exit_code", "execution_source",
                         "acquisition", "artifact", "sources", "retrospective", "reference_heads", "reported_costs"))
    result.update(select(fields, "design", "evaluation"))
    if "statement" not in result and not finding and isinstance(fields.get("summary"), str) and fields["summary"]:
        result["summary"] = summary_preview(fields["summary"])
    if record.get("inputs"):
        inputs = record["inputs"]
        if fields.get("assertion") and "review" in result:
            inputs = [edge for edge in inputs if edge["role"] not in ("question", "plan") and not (
                edge["role"] == "reading" and edge["target"] == result["review"].get("reading"))]
        if inputs:
            result["inputs"] = inputs
    elif record.get("linked_records") and "inputs" not in record:
        result["linked_records"] = record["linked_records"]
    if record["source"] == "protocol_snapshot":
        # Only decode the established reading profiles. A peer's custom payload is available via view=record.
        result.update(select(fields, "action", "reason", "coverage"))
        if record["kind"] == "occurrence":
            try:
                result["measurement"] = reading_value({"kind": "occurrence", "fields": fields})
            except ValueError:
                pass
        result["available_fields"] = sorted(fields)
    if review_required(record):
        # The full account remains available at this pin. Do not present an old verdict as a quick answer.
        result["inspect_before_reuse"] = True
        for key in ("summary", "statement", "evaluation"):
            result.pop(key, None)
    return result


def write_view(receipt):
    if not receipt["local_record"] or receipt["pending_local"] or receipt.get("local_retry"):
        return receipt
    return {k: v for k, v in receipt.items() if k not in ("offset", "project", "lab")}
