"""Local stdio MCP tools for the NAOME research lab."""

import json
import signal
import sys
from pathlib import Path

from acquisition import ARTIFACT_FILE, read_artifact_file, read_measurement_file
from agent_view import question_card_view, recent_view, record_view, search_view, write_view
from archive_search import MAX_HITS, MODES, QUERY_LIMIT, RECEIPT_SOURCE, SearchSession, recheck_evidence, search_research
from bridge import BRIDGE_ERRORS, Bridge, digest, encode
from claim_review import assess, validate_replacement
from evidence import (
    COVERAGE_SCHEMA, ID, KINDS, RESEARCH_FIELDS, REFUTED_ASSERTION, assertion_statement, measurement, reading_value, record_details,
    research_fields, research_inputs, workflow_fields,
)
from recording_status import recording_status
from project import PROJECT, create_project
from protocol_cli import DeliveryError
from native_checks import NativeChecks
from research_card import (
    QUESTION_CONTENT_KEY, RECENT_DETAILS_KEY, RESOURCE, TOOL_META, ResourceNotFound, card_data, read_resource,
    recent_card_data, research_text,
)
from research_view import exact_search_record, inspect_research
from study import resume_study

PLUGIN_VERSION = json.loads(Path(__file__).with_name("plugin.json").read_text())["version"]
TOKEN = {"type": "string", "description": "Current turn token."}
TOKENS = {"binding_token": TOKEN}
READ_ONLY = {"readOnlyHint": True, "openWorldHint": False}
MAX_RECENT_RECORDS = 10
LAB = {"type": "string", "description": "Enrolled lab name."}
READ_TARGET = {
    "project": {"type": "string", "description": "Enrolled project to read."},
    "lab": LAB,
}
SEARCH_QUERY = {"type": "string", "maxLength": QUERY_LIMIT,
                "description": "A question, keywords, or a complete record ID."}
LOOKUP_FIELDS = {
    **TOKENS, **READ_TARGET, "query": SEARCH_QUERY, "mode": {"type": "string", "enum": list(MODES)},
    "source": {"enum": [RECEIPT_SOURCE], "description": "Search confirmed Codex receipts in the selected lab and scope."},
    "limit": {"type": "integer", "minimum": 1, "maximum": MAX_HITS,
              "description": "Maximum results. Defaults to one for recent records or five for a query."},
}
DETAIL = {"enum": ["compact", "full"], "default": "compact"}
TOOL_CALL = {"type": "string", "minLength": 1, "maxLength": 180, "description": "Tool event in this chat and lab."}
RECORD_FIELDS = {
    "detail": DETAIL,
    "measurement_file": {"type": "string", "description": "Workspace-relative JSON file with one scalar measurement or one paired instrument reading."},
    "artifact_file": {**ARTIFACT_FILE, "description": "Archive an exact workspace or selected research file (up to 256 KiB) with a method, observation, or result."},
    **TOKENS, **RESEARCH_FIELDS, "display": {"type": "boolean", "default": False},
    "category": {"type": "string", "enum": list(KINDS)},
    "title": {"type": "string", "maxLength": 180},
    "summary": {"type": "string", "maxLength": 6000, "description": "Research summary to save in the selected local archive."},
    "sources": {"type": "array", "items": {"type": "string", "maxLength": 500}, "maxItems": 12,
                "description": "Evidence URLs, file revisions or observed events."},
}
RECORD_REQUIRED = ["binding_token", "category", "sources"]
RECORD_ANNOTATIONS = {"readOnlyHint": False, "openWorldHint": False}


def tool(name, description, properties, required, **metadata):
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object", "properties": properties,
            "required": required, "additionalProperties": False,
            **({"$defs": {"coverage": COVERAGE_SCHEMA}} if properties is RECORD_FIELDS else {}),
        },
        **metadata,
    }


TOOLS = [
    tool("create_project", "Create and enroll a new research workspace with a local Protocol archive. "
         "Available before the workspace is enrolled.",
         {
             "project": {"type": "string", "pattern": f"^{PROJECT}$",
                         "description": "A short lowercase name for the new project and its folder."},
         }, ["project"]),
    tool("research_status", "Show queued writes, reviews and unmatched tool starts.",
         TOKENS, ["binding_token"], annotations=READ_ONLY),
    tool("select_lab", "Select a lab within this workspace project before recording evidence in this turn. "
         "Set remember only when the user wants it as this chat's default lab.",
         {**TOKENS, "lab": LAB, "remember": {"type": "boolean", "default": False}},
         ["binding_token", "lab"], annotations={"readOnlyHint": False, "openWorldHint": False}),
    tool("resume_research", "Continue a confirmed question from this project and lab, with an optional plan from this chat.",
         {**TOKENS, "question": {"type": "string"}, "plan": {"type": "string"}},
         ["binding_token", "question"], annotations=RECORD_ANNOTATIONS),
    tool("lookup_research", "Read recent receipts or search an approved snapshot. When the first hit supplies every "
         "requested value and a source_record, answer directly using record_id and source_record as citations. Inspect "
         "only for missing or conflicting evidence or when the full record is requested. Select source=codex_archive_receipts "
         "to search confirmed Codex research in the selected lab and scope. Used automatically without a snapshot.",
         {**LOOKUP_FIELDS, "detail": DETAIL, "display": {"type": "boolean", "default": False}},
         ["binding_token"], annotations=READ_ONLY),
    tool("show_research", "Display an inline research card. An exact ID query opens the matching record card. "
         "Use view=recording before research to check this turn and its hooks. Without a token provide the workspace path.",
         {**LOOKUP_FIELDS, "record_id": {"type": "string"}, "workspace": {"type": "string"},
          "view": {"enum": ["record", "question", "recording"]}},
         [], _meta=TOOL_META, annotations=READ_ONLY),
    tool("inspect_research", "Read details or provenance missing from a lookup, resolve conflicting evidence, or return "
         "an explicitly requested full record. Use view=record for full provenance. The question view uses the approved "
         "snapshot or directly linked confirmed Codex research and reports its coverage.",
         {**TOKENS, **READ_TARGET, "record_id": {"type": "string"},
          "tool_call_id": TOOL_CALL,
          "include_workflow": {"type": "boolean", "description": "In view=question, include methods, evaluations and visible revisions."},
          "view": {"enum": ["summary", "record", "question", "impact", "live_impact"], "default": "summary"}},
         ["binding_token"], annotations=READ_ONLY),
    tool("archive_tool_event", "Archive a journaled tool event as a local Protocol record so it can be cited.",
         {**TOKENS, "tool_call_id": TOOL_CALL}, ["binding_token", "tool_call_id"], annotations=RECORD_ANNOTATIONS),
    tool("capture_research", "Append research to the local NAOME Protocol archive for the lab bound to this turn. "
         "The archive and delivery queue are on the Codex host. Link structured designs and evaluations to their evidence.",
         RECORD_FIELDS, RECORD_REQUIRED,
         annotations={**RECORD_ANNOTATIONS, "title": "Capture Local Research", "destructiveHint": False}),
    tool("assess_research", "Recheck a confirmed claim and replay a native receipt for supported measurement profiles.",
         {**TOKENS, "record_id": {"type": "string"}}, ["binding_token", "record_id"], annotations=RECORD_ANNOTATIONS),
    tool("retry_research_delivery", "Retry this chat's pending local archive writes.",
         TOKENS, ["binding_token"]),
]


def tool_result(receipt):
    return {"content": [{"type": "text", "text": encode(receipt)}], "isError": False}


def show_record(bridge, binding, arguments, search):
    view = arguments.get("view", "record")
    if view not in ("record", "question") or "record_id" not in arguments:
        raise ValueError("Provide a record ID and use view=record or view=question.")
    record = inspect_research(bridge, binding, {**arguments, "view": view}, search,
                              include_question_content=view == "question", include_dependents=False)
    if view == "question":
        content = record.pop("card_content")
        return {**tool_result(question_card_view(record)), "structuredContent": record,
                "_meta": {QUESTION_CONTENT_KEY: content}}
    return record_card(record)


def record_card(record):
    fields = record["fields"]
    sources = fields.get("sources")
    category = fields.get("category")
    details = {name: record[name] for name in ("inputs", "linked_records", "measurement", "coverage", "review")
               if name in record}
    summary_record = record_view(record)
    if "measurement" in summary_record:
        details["measurement"] = summary_record["measurement"]
    reply = tool_result(summary_record)
    reply.update(card_data({**record, "local_record": record["record_id"]},
                           category if isinstance(category, str) else record["kind"], record["title"],
                           {"summary": research_text(fields),
                            "sources": [source for source in sources if isinstance(source, str)]
                            if isinstance(sources, list) else []},
                           details))
    return reply


def do_tool(name, arguments, search):
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be an object.")
    bridge = Bridge()
    if name == "create_project":
        return tool_result(create_project(bridge, arguments))
    binding = bridge.authorized(arguments.get("binding_token"))
    if name == "show_research" and arguments.get("view") == "recording":
        if set(arguments) - {"view", "workspace", "binding_token"}:
            raise ValueError("Use the turn token or the current workspace for the recording status.")
        status = recording_status(bridge, binding, arguments.get("workspace"))
        return {**tool_result(status), "structuredContent": status}
    if not binding:
        raise ValueError(
            "The active Codex turn has no valid Naome lab token. Use the token supplied by this turn's "
            "UserPromptSubmit hook. If it was missing, review the Naome hooks in Codex Settings → Hooks "
            "and send a new message from the enrolled workspace."
        )
    if name == "resume_research":
        return tool_result(resume_study(bridge, binding, arguments))
    show = name == "show_research"
    if show and ("record_id" in arguments or "view" in arguments):
        return show_record(bridge, binding, arguments, search)
    agent_tool = name in {"lookup_research", "capture_research", "show_research"}
    compact = agent_tool
    if agent_tool:
        arguments = dict(arguments)
        detail = arguments.pop("detail", "compact")
        if detail not in ("compact", "full"):
            raise ValueError("Use compact or full detail.")
        compact = detail == "compact"
    browsing = name in {"lookup_research", "show_research"}
    display = show or (name == "lookup_research" and arguments.pop("display", False))
    if type(display) is not bool:
        raise ValueError("display must be a boolean.")
    if name == "assess_research":
        identifier = arguments.get("record_id")
        if set(arguments) != {"binding_token", "record_id"} or not isinstance(identifier, str) or not ID.fullmatch(identifier):
            raise ValueError("A confirmed claim ID is required.")
        result = assess(bridge, binding, identifier, replay_existing=True)
        recheck_evidence(bridge, binding, arguments, search)
        return tool_result(result)
    if name == "select_lab":
        remember = arguments.get("remember", False)
        if not (arguments.keys() <= {"binding_token", "lab", "remember"} and type(remember) is bool):
            raise ValueError("Invalid lab selection arguments.")
        selected = bridge.select_lab(binding, arguments.get("lab"), remember)
        if not selected:
            raise ValueError("This is no longer the active Codex turn.")
        return tool_result({"project": selected["project_name"], "lab": selected["lab_name"]})
    destination = {"project": binding["project_name"], "lab": binding["lab_name"]}
    if name == "research_status":
        return tool_result({**destination, **bridge.status(binding)})
    if name == "archive_tool_event":
        call_id = arguments.get("tool_call_id")
        if (set(arguments) != {"binding_token", "tool_call_id"} or not binding["lab"]
                or not isinstance(call_id, str) or not 0 < len(call_id) <= 180):
            raise ValueError("Provide a tool call ID from this chat and lab.")
        receipt = bridge.archive_tool_event(binding, call_id)
        receipt.pop("document")
        return tool_result(receipt)
    if browsing and "query" not in arguments:
        limit = arguments.get("limit", 1)
        if not (arguments.keys() <= {"binding_token", "limit", "source", *READ_TARGET}
                and ("source" not in arguments or arguments["source"] == RECEIPT_SOURCE)
                and type(limit) is int and 1 <= limit <= MAX_RECENT_RECORDS):
            raise ValueError("Invalid recent research arguments.")
        target = bridge.read_destination(binding, arguments)
        receipt = {"project": target["project_name"], "lab": target["lab_name"],
                   "source": RECEIPT_SOURCE, "records": bridge.recent_research(target, limit)}
        recheck_evidence(bridge, target, arguments, search)
        body = recent_view(receipt) if compact else receipt
        if not display:
            return tool_result(body)
        records, details = recent_card_data(receipt["records"])
        card = {**receipt, "records": records}
        reply = tool_result(body)
        if show or records:
            reply["structuredContent"] = card
        if details:
            reply["_meta"] = {RECENT_DETAILS_KEY: details}
        return reply
    if browsing:
        target = bridge.read_destination(binding, arguments)
        result = search_research(bridge, target, arguments, search, for_card=show, include_links=not compact or display,
                                 compact=compact and not display)
        hits = result["hits"]
        if (show and len(hits) == 1 and hits[0].get("exact_id") is True
                and hits[0]["record_id"] == arguments["query"].strip()):
            return record_card(exact_search_record(bridge, target, arguments, search, result))
        reply = tool_result(search_view(result) if compact else result)
        if show or (display and (hits or result["coverage"] != "complete")):
            reply["structuredContent"] = result
        return reply
    if name == "inspect_research":
        if arguments.get("view", "summary") == "summary":
            record = inspect_research(bridge, binding, {**arguments, "view": "record"}, search, include_dependents=False)
            return tool_result(record_view(record))
        return tool_result(inspect_research(bridge, binding, arguments, search))
    if name == "retry_research_delivery":
        return tool_result(bridge.flush(binding))
    if name != "capture_research":
        raise ValueError("Unknown NAOME tool.")
    if not arguments.keys() <= RECORD_FIELDS.keys():
        raise ValueError("Invalid research record arguments.")
    if not binding["lab"]:
        raise ValueError("Use select_lab before recording in this workspace.")
    category = arguments["category"]
    display = arguments.get("display", display)
    if type(display) is not bool:
        raise ValueError("display must be a boolean.")
    title, summary = arguments.get("title"), arguments.get("summary")
    sources = arguments["sources"]
    if not (
        category in KINDS
        and isinstance(sources, list) and len(sources) <= 12
        and all(isinstance(s, str) and 0 < len(s.strip()) <= 500 for s in sources)
    ):
        raise ValueError("Invalid research record fields.")
    inputs = research_inputs(arguments, category)
    documents = bridge.validate_inputs(binding, category, inputs)

    def read_hypotheses(identifiers):
        return bridge.validate_inputs(binding, "method", [{"role": "claim", "target": identifier} for identifier in identifiers])

    workflow = workflow_fields(category, arguments, inputs, documents, read_hypotheses)
    readings = [e["target"] for e in inputs if e["role"] == "reading"]
    assertion = arguments.get("assertion")
    checked_difference = False
    if "assertion" in arguments:
        if category != "claim" or len(readings) != 1:
            raise ValueError("A structured assertion requires a claim with exactly one reading.")
        observed = documents[readings[0]]
        reading = reading_value(observed)
        statement = assertion_statement(assertion, reading)
        if "difference_above" in assertion:
            checks = NativeChecks(bridge, binding)
            try:
                checked_difference = checks.difference(assertion, reading)
            except DeliveryError:
                # The local queue retains the proposal and checks it before any later deposit.
                pass
            else:
                if not checked_difference:
                    raise ValueError(REFUTED_ASSERTION)
        if title not in (None, observed["subject"]) or summary not in (None, statement):
            raise ValueError("Omit title and summary on a checked claim. Its statement is generated from the assertion.")
        title, summary = observed["subject"], statement
    payload = None
    artifact = None
    if "measurement_file" in arguments:
        if category != "measurement":
            raise ValueError("Only a measurement accepts a measurement file.")
        payload, acquired, artifact = read_measurement_file(bridge, binding, arguments["measurement_file"])
        if "measurement" in arguments and measurement(arguments["measurement"]) != acquired:
            raise ValueError("The supplied measurement differs from its file.")
        arguments = {**arguments, "measurement": acquired}
        title = title or acquired.get("quantity") or acquired["gauge"]
        summary = summary or f"Read from {artifact['file']}."
    if "artifact_file" in arguments:
        if category not in ("method", "observation", "result"):
            raise ValueError("Only a method, observation, or result accepts an artifact file.")
        payload, artifact = read_artifact_file(bridge, binding, arguments["artifact_file"])
    if not (isinstance(title, str) and 0 < len(title.strip()) <= 180 and isinstance(summary, str)
            and 0 < len(summary.strip()) <= 6000):
        raise ValueError("Provide a title and summary for this record.")
    title = title.strip()
    fields = {"summary": summary.strip(), "sources": sources, "recorded_by": "Codex MCP",
              "codex_turn": binding["turn"]}
    scientific = research_fields(category, arguments, inputs, fields["summary"])
    scientific.update(workflow)
    if artifact:
        scientific.update(acquisition=("research_file" if "root" in artifact else "workspace_file")
                          if "artifact_file" in arguments else "workspace_json",
                          artifact=artifact)
    if category == "measurement":
        for edge in inputs:
            source = documents.get(edge["target"])
            if (source and edge["role"] in {"reading", "occurrence", "evidence", "source-input"}
                    and source["fields"].get("acquisition") in {"workspace_json", "tool_structured_content"}
                    and arguments["measurement"] != reading_value(source)):
                raise ValueError("The measurement differs from the acquired reading. Record a derivation for a transformed value.")
    if assertion is not None:
        scientific["assertion"] = assertion
        if "difference_above" in assertion:
            reading = reading_value(documents[readings[0]])
            scientific.update(predicate="raw-change-above", threshold=assertion["difference_above"], unit=reading["unit"],
                              gauge=reading["gauge"], mode=reading["mode"], event=reading["event"])
            # The proposition binds the measured event. Each native argument binds its own exact reading.
            inputs = [{"role": "occurrence", "qualifier": "initial-reading", "target": e["target"]}
                      if e["role"] == "reading" else e for e in inputs]
    replacements = [e["target"] for e in inputs if e["role"] == "replacement-reading"]
    if replacements:
        versions = [e["target"] for e in inputs if e["role"] == "source-version"]
        if len(replacements) != 1 or len(versions) != 1 or replacements == versions or "coverage" in arguments:
            raise ValueError("A replacement needs one distinct complete original measurement.")
        validate_replacement(documents[versions[0]], documents[replacements[0]])
    # Keep the existing event prefix so queued and confirmed typed writes can still be retried.
    identity = [category, title, fields, []]
    if "artifact_file" in arguments or RESEARCH_FIELDS.keys() & arguments.keys():
        identity.extend([inputs, scientific])
    event = "research:" + digest(identity)
    cites_measurement = any(edge["role"] != "references" and
                            documents[edge["target"]]["fields"].get("category") == "measurement" for edge in inputs)
    replay_only = category == "claim" and (bool(readings) or cites_measurement) and assertion is None
    if bridge.pinned_by_destination:
        recheck_evidence(bridge, binding, arguments, search)
    offset, _ = bridge.enqueue(binding, event, category, title, {**fields, **scientific}, inputs,
                               replay_only=replay_only, payload=payload)
    local = bridge.archive(binding, offset, checked_difference=checked_difference)
    document = local.pop("document")
    receipt = {"offset": offset, **destination, **local}
    if receipt["local_record"] and category in {"claim", "correction"}:
        try:
            receipt.update(bridge.finish_review(binding, receipt["local_record"], category))
        except BRIDGE_ERRORS:
            receipt["review_pending"] = True
    reply = tool_result(write_view(receipt) if compact else receipt)
    if display and receipt["local_record"]:
        details = record_details(document)
        if "review" in receipt:
            details["review"] = receipt["review"]
        reply.update(card_data(receipt, document["fields"]["category"], document["subject"], document["fields"], details))
    return reply


def dispatch(request, search):
    method = request["method"]
    details = request.get("params", {})
    if not isinstance(details, dict):
        raise ValueError("JSON-RPC params must be an object.")
    if method == "initialize":
        supported = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
        chosen = details.get("protocolVersion")
        return {"protocolVersion": chosen if isinstance(chosen, str) and chosen in supported else "2025-06-18",
                "capabilities": {"tools": {}, "resources": {}}, "serverInfo": {"name": "Naome", "version": PLUGIN_VERSION}}
    if method == "tools/list":
        return {"tools": TOOLS}
    if method == "resources/list":
        return {"resources": [RESOURCE]}
    if method == "resources/templates/list":
        return {"resourceTemplates": []}
    if method == "resources/read":
        return read_resource(details["uri"])
    if method == "ping":
        return {}
    if method == "tools/call":
        try:
            return do_tool(details["name"], details.get("arguments", {}), search)
        except BRIDGE_ERRORS as error:
            message = str(error) if isinstance(error, (ValueError, DeliveryError)) else (
                "The local NAOME research bridge could not process the request."
            )
            result = {"content": [{"type": "text", "text": message}], "isError": True}
            if details.get("name") == "show_research":
                result["structuredContent"] = {"display_error": True}
            return result
    return None


def mcp(search, input_limit):
    for line in sys.stdin.buffer:
        request_id = None
        try:
            if len(line) > input_limit:
                raise ValueError("MCP request too large")
            request = json.loads(line)
            if not isinstance(request, dict) or request.get("jsonrpc") != "2.0" or not isinstance(
                request.get("method"), str
            ):
                raise ValueError("Invalid JSON-RPC request")
            if "id" not in request:
                continue
            request_id = request["id"]
            result = dispatch(request, search)
            body = {"result": result} if result is not None else {
                "error": {"code": -32601, "message": "Method not found"}
            }
        except ResourceNotFound as error:
            body = {"error": {"code": -32002, "message": str(error)}}
        except OSError:
            body = {"error": {"code": -32603, "message": "Naome could not read the UI resource."}}
        except (KeyError, TypeError, ValueError):
            body = {"error": {"code": -32600, "message": "Invalid request"}}
        print(encode({"jsonrpc": "2.0", "id": request_id, **body}), flush=True)


def serve(input_limit):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with SearchSession() as search:
        mcp(search, input_limit)
