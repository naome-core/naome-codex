#!/usr/bin/env python3
"""Codex hook handler and local stdio MCP tools for the NAOME research lab."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

from acquisition import read_measurement_file
from agent_view import question_card_view, recent_view, record_view, search_view, write_view
from study import begin_tool, resume_study
from archive_search import MAX_HITS, MODES, QUERY_LIMIT, RECEIPT_SOURCE, SearchSession, recheck_evidence, search_research
from bridge import Bridge, digest, encode
from claim_review import assess, validate_replacement
from evidence import execution_status, measurement, checked_statement, reading_value, COVERAGE_SCHEMA, ID, KINDS, RESEARCH_FIELDS, record_details, research_fields, research_inputs
from project import PROJECT, create_project
from protocol_cli import DeliveryError
from research_view import exact_search_record, inspect_research
from research_card import (
    QUESTION_CONTENT_KEY, RECENT_DETAILS_KEY, RESOURCE, TOOL_META, ResourceNotFound, card_data, read_resource,
    recent_card_data, research_text,
)

ERRORS = (DeliveryError, OSError, ValueError, KeyError, TypeError, sqlite3.Error, subprocess.TimeoutExpired)
PLUGIN_VERSION = json.loads(Path(__file__).with_name("plugin.json").read_text())["version"]
INPUT_LIMIT = 8 * 1024 * 1024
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
RECORD_FIELDS = {
    "detail": DETAIL,
    "measurement_file": {"type": "string", "description": "Read a measurement JSON file relative to this turn's working directory."},
    **TOKENS, **RESEARCH_FIELDS, "display": {"type": "boolean", "default": False},
    "category": {"type": "string", "enum": list(KINDS)},
    "title": {"type": "string", "maxLength": 180},
    "summary": {"type": "string", "maxLength": 6000},
    "sources": {"type": "array", "items": {"type": "string", "maxLength": 500}, "maxItems": 12,
                "description": "Evidence URLs, file revisions or observed events."},
    "linked_records": {"type": "array", "items": {"type": "string"}, "maxItems": 12},
    "delivery": {"type": "string", "enum": ["local"], "default": "local"},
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
    tool("lookup_research", "Read recent receipts or search an approved snapshot. Select source=codex_archive_receipts "
         "to search confirmed Codex research in the selected lab and scope. Used automatically without a snapshot.",
         {**LOOKUP_FIELDS, "detail": DETAIL, "display": {"type": "boolean", "default": False}},
         ["binding_token"], annotations=READ_ONLY),
    tool("show_research", "Display an inline research card. An exact ID query opens the matching record card. "
         "Browse recent receipts, search with query, or pass record_id and optionally view=question.",
         {**LOOKUP_FIELDS, "record_id": {"type": "string"}, "view": {"enum": ["record", "question"]}},
         ["binding_token"], _meta=TOOL_META, annotations=READ_ONLY),
    tool("inspect_research", "Read a summary or use view=record for provenance. The question view uses the approved "
         "snapshot or directly linked confirmed Codex research and reports its coverage.",
         {**TOKENS, **READ_TARGET, "record_id": {"type": "string"},
          "tool_call_id": {"type": "string", "description": "Tool event in this chat and lab."},
          "view": {"enum": ["summary", "record", "question", "impact", "live_impact"], "default": "summary"}},
         ["binding_token"], annotations=READ_ONLY),
    tool("capture_research", "Record research quietly. File measurements and checked claims generate their own text.",
         RECORD_FIELDS, RECORD_REQUIRED, annotations=RECORD_ANNOTATIONS),
    tool("assess_research", "Recheck a confirmed claim and replay a native receipt for supported measurement profiles.",
         {**TOKENS, "record_id": {"type": "string"}}, ["binding_token", "record_id"], annotations=RECORD_ANNOTATIONS),
    tool("retry_research_delivery", "Retry this chat's pending local archive writes.",
         TOKENS, ["binding_token"]),
]


def tool_result(receipt, *, card=False):
    result = {"content": [{"type": "text", "text": encode(receipt)}], "isError": False}
    if card:
        result["structuredContent"] = receipt
    return result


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
    display = name != "capture_research"
    if name in {"lookup_research", "show_research"}:
        if not show:
            display = arguments.pop("display", False)
            if type(display) is not bool:
                raise ValueError("display must be a boolean.")
        name = "search_research" if "query" in arguments else "list_recent_research"
    elif name == "capture_research":
        name = "record_research"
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
    if name == "list_recent_research":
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
        reply = tool_result(body if agent_tool else card)
        if show or records:
            reply["structuredContent"] = card
        if details:
            reply["_meta"] = {RECENT_DETAILS_KEY: details}
        return reply
    if name == "search_research":
        target = bridge.read_destination(binding, arguments)
        result = search_research(bridge, target, arguments, search, for_card=show, include_links=not compact or display)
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
    if name != "record_research":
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
    sources, supplied = arguments["sources"], arguments.get("linked_records", [])
    if not (
        category in KINDS
        and isinstance(sources, list) and len(sources) <= 12
        and all(isinstance(s, str) and 0 < len(s.strip()) <= 500 for s in sources)
        and isinstance(supplied, list) and len(supplied) <= 12
        and all(isinstance(s, str) and ID.fullmatch(s) for s in supplied)
    ):
        raise ValueError("Invalid research record fields.")
    if arguments.get("delivery", "local") != "local":
        raise ValueError("Naome Codex stores research records locally. Omit delivery or use local.")
    references = sorted(set(supplied))
    inputs = research_inputs(arguments, category, references)
    documents = bridge.validate_inputs(binding, category, inputs)
    readings = [e["target"] for e in inputs if e["role"] == "reading"]
    assertion = arguments.get("assertion")
    if "assertion" in arguments:
        if category != "claim" or len(readings) != 1:
            raise ValueError("A structured assertion requires a claim with exactly one reading.")
        observed = documents[readings[0]]
        statement = checked_statement(assertion, reading_value(observed))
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
    if not (isinstance(title, str) and 0 < len(title.strip()) <= 180 and isinstance(summary, str)
            and 0 < len(summary.strip()) <= 6000):
        raise ValueError("Provide a title and summary for this record.")
    title = title.strip()
    fields = {"summary": summary.strip(), "sources": sources, "recorded_by": "Codex MCP",
              "codex_turn": binding["turn"]}
    scientific = research_fields(category, arguments, inputs, fields["summary"])
    if artifact:
        scientific.update(acquisition="workspace_json", artifact=artifact)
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
    identity = [category, title, fields, references]
    if RESEARCH_FIELDS.keys() & arguments.keys():
        identity.extend([inputs, scientific])
    event = "research:" + digest(identity)
    cites_measurement = any(doc["fields"].get("category") == "measurement" for doc in documents.values())
    replay_only = category == "claim" and (bool(readings) or cites_measurement) and assertion is None
    if bridge.pinned_by_destination:
        recheck_evidence(bridge, binding, arguments, search)
    offset = bridge.enqueue(binding, event, category, title, {**fields, **scientific}, inputs, replay_only=replay_only, payload=payload)
    local = bridge.archive(binding, offset)
    document = local.pop("document")
    receipt = {"offset": offset, **destination, **local}
    if receipt["local_record"] and category in {"claim", "correction"}:
        try:
            receipt.update(bridge.finish_review(binding, receipt["local_record"], category))
        except ERRORS:
            receipt["review_pending"] = True
    reply = tool_result(write_view(receipt) if compact else receipt)
    if display and receipt["local_record"]:
        details = record_details(document)
        if "review" in receipt:
            details["review"] = receipt["review"]
        reply.update(card_data(receipt, document["fields"]["category"], document["subject"], document["fields"], details))
    return reply


def context_output(binding, progress, projects):
    lab = binding["lab_name"]
    selection = f"Selected lab {lab}." if lab else "No lab is selected for recording."
    context = (
        f"Naome project {binding['project_name']}. {selection} Labs by project {encode(projects)}. "
        f"Use binding_token {binding['token']} only in this turn's Naome tools. "
        "For authorized R&D, follow naome-lab-research. Capture evidence quietly within recording permissions and "
        "continue without retrying denied writes. Routine hooks record automatically. "
        "Use lookup_research for analysis and show_research for requested cards."
    )
    if progress["chat_pending_local"]:
        context += (f" Selected lab pending: {progress['pending_local']}. "
                    f"Across this chat: {progress['chat_pending_local']} pending local writes.")
    if progress.get("chat_pending_reviews"):
        context += f" Pending claim reviews: {progress['chat_pending_reviews']}."
    if progress.get("local_retry"):
        context += " " + progress["local_retry"]
    return prompt_context(context)


def prompt_context(context):
    return {"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": context}}


def hook(payload):
    event = payload.get("hook_event_name")
    session = payload.get("session_id")
    turn = payload.get("turn_id")
    if not all(isinstance(value, str) and 0 < len(value) <= 160 for value in (session, turn)):
        return {}
    if event in {"PreToolUse", "PostToolUse"}:
        name, call_id = payload.get("tool_name"), payload.get("tool_use_id")
        if (not isinstance(name, str) or not name or len(name) > 180
                or not isinstance(call_id, str) or not call_id or len(call_id) > 180):
            return {}
        if name.startswith("mcp__naome__"):
            return {}
    bridge = Bridge()
    cwd = payload.get("cwd")
    if event == "UserPromptSubmit":
        project = bridge.project_at(cwd)
        if not project:
            bridge.leave_project(session, turn)
            return {}
        try:
            binding, issue = bridge.begin_turn(project, session, turn, cwd)
        except ValueError as error:
            return prompt_context(str(error))
        if not binding:
            return prompt_context(f"{issue} Do not reuse a previous token.")
        progress = bridge.flush(binding)
        return context_output(binding, progress, bridge.project_catalog())
    binding = bridge.turn_binding(cwd, session, turn)
    if not binding:
        return {}
    if event == "PreToolUse":
        begin_tool(bridge, binding, call_id, name)
        return {}
    if event == "PostToolUse":
        response = payload.get("tool_response")
        fields = {"codex_turn": turn, "tool_call_id": call_id, "tool_name": name,
                  "tool_input_sha256": digest(payload.get("tool_input")),
                  "tool_response_sha256": digest(response), "recorded_by": "Codex PostToolUse"}
        if isinstance(response, dict):
            if type(response.get("exit_code")) is int:
                fields["exit_code"] = response["exit_code"]
            if type(response.get("isError")) is bool:
                fields["isError"] = response["isError"]
        fields["execution_status"] = execution_status(fields)
        reading = None
        structured = response.get("structuredContent") if isinstance(response, dict) else None
        if isinstance(structured, dict) and fields["execution_status"] != "failed":
            try:
                reading = measurement(structured.get("measurement", structured))
            except ValueError:
                pass  # Other tool schemas remain ordinary hash-only observations.
        key = f"tool:{turn}:{call_id}"
        offset = bridge.enqueue(binding, key, "observation", "Observed Codex tool completion", fields,
                                tool_reading=reading)
        local = bridge.archive(binding, offset)
        receipt = local["local_record"]
        document = local["document"]
        saved = document["fields"]
        if (receipt and fields["execution_status"] != "failed" and saved.get("context_basis") != "unobserved_start"
                and not document["inputs"]):
            return {}
        context = f"NAOME {saved['category']} {receipt}." if receipt else f"NAOME event {key} is in the pending local queue."
        return {"hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": context,
        }}
    elif event in {"Stop", "Interrupt"}:
        offset = bridge.enqueue(binding, f"{event}:{turn}", "observation", "Observed Codex turn event",
                                {"codex_turn": turn, "hook_event": event, "recorded_by": "Codex hook"})
        if event == "Interrupt":
            bridge.archive(binding, offset, budget=0.8)
        else:
            progress = bridge.flush(binding)
            messages = []
            if progress["chat_pending_local"] or progress.get("local_retry") or progress.get("chat_pending_reviews"):
                messages.append("NAOME still has local records queued.")
            if progress.get("unmatched_tool_starts"):
                messages.append(f"NAOME has {progress['unmatched_tool_starts']} tool start(s) without a recorded completion.")
            if messages:
                return {"systemMessage": " ".join(messages)}
    return {}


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
        except ERRORS as error:
            message = str(error) if isinstance(error, (ValueError, DeliveryError)) else (
                "The local NAOME research bridge could not process the request."
            )
            result = {"content": [{"type": "text", "text": message}], "isError": True}
            if details.get("name") == "show_research":
                result["structuredContent"] = {"display_error": True}
            return result
    return None


def mcp(search):
    for line in sys.stdin.buffer:
        request_id = None
        try:
            if len(line) > INPUT_LIMIT:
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


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    os.umask(0o077)
    if len(sys.argv) != 2 or sys.argv[1] not in {"mcp", "hook"}:
        sys.exit("Usage: entry.py [mcp|hook]")
    if sys.argv[1] == "mcp":
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        with SearchSession() as search:
            mcp(search)
    else:
        try:
            data = sys.stdin.buffer.read(INPUT_LIMIT + 1)
            if len(data) > INPUT_LIMIT:
                raise ValueError("Hook input exceeds the recorder limit.")
            print(encode(hook(json.loads(data))))
        except ERRORS as error:
            print(encode({"systemMessage": f"NAOME recorder could not process this event ({type(error).__name__})."}))
