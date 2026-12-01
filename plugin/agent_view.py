"""Small model-facing responses. Full records and widget payloads stay available."""

from evidence import execution_status, reading_value
from research_card import summary_preview


def select(data, *keys):
    return {key: data[key] for key in keys if key in data}


def recent_view(receipt):
    records = []
    for record in receipt["records"]:
        row = select(record, "record_id", "category", "title", "measurement", "coverage", "review")
        if record.get("summary"):
            row["summary"] = summary_preview(record["summary"])
        records.append(row)
    return {**receipt, "records": records}


def search_view(report):
    result = select(report, "project", "lab", "head", "scope", "source", "mode", "coverage", "fallback_reason")
    if report["coverage"] != "complete":
        result.update(select(report, "index_complete", "semantic_index_complete", "limited_coverage",
                             "vector_budget_exhausted", "query_limited"))
    result["hits"] = [select(hit, "record_id", "kind", "subject", "snippet", "exact_id") for hit in report["hits"]]
    return result


def question_card_view(report):
    result = select(report, "record_id", "view", "project", "lab", "source", "scope", "head",
                    "limited_coverage", "coverage_reasons")
    result["title"] = report["records"][0]["title"]
    return result


def record_view(record):
    fields = record["fields"]
    result = select(record, "record_id", "project", "lab", "source", "head", "scope", "title", "kind",
                    "limited_coverage", "measurement", "coverage", "review")
    result.update(select(fields, "category", "statement", "execution_status", "exit_code", "isError",
                         "hook_event", "unmatched_tool_starts", "tool_name", "tool_call_id", "context_basis", "acquisition", "artifact", "sources"))
    result.update(select(fields, "design", "evaluation"))
    if "statement" not in result and fields.get("summary"):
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
    if "execution_status" not in result and fields.get("recorded_by") == "Codex PostToolUse":
        result["execution_status"] = execution_status(fields)
    return result


def write_view(receipt):
    if not receipt["local_record"] or receipt["pending_local"] or receipt.get("local_retry"):
        return receipt
    return {k: v for k, v in receipt.items() if k not in ("offset", "project", "lab")}
