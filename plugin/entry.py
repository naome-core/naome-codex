#!/usr/bin/python3
"""Codex hook handler and local stdio MCP tools for the NAOME research lab."""

import json
import os
import signal
import sqlite3
import subprocess
import sys
from pathlib import Path

from archive_search import MAX_HITS, MODES, QUERY_LIMIT, SearchSession, recheck_review, search_research
from bridge import Bridge, DeliveryError, digest, encode
from claim_review import assess, validate_replacement
from evidence import checked_statement, reading_value, COVERAGE_SCHEMA, ID, KINDS, RESEARCH_FIELDS, record_details, research_fields, research_inputs
from project import PROJECT, create_project
from research_view import inspect_research
from research_card import (
    RECENT_DETAILS_KEY, RESOURCE, TOOL_META, ResourceNotFound, card_data, read_resource, recent_card_data,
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
SEARCH_MODE = {"type": "string", "enum": list(MODES), "default": "auto"}
RECORD_FIELDS = {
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
    tool("research_status", "Show pending archive writes for the selected lab and across this chat.",
         TOKENS, ["binding_token"], annotations=READ_ONLY),
    tool("select_lab", "Select a lab within this workspace project before recording evidence in this turn. "
         "Set remember only when the user wants it as this chat's default lab.",
         {**TOKENS, "lab": LAB, "remember": {"type": "boolean", "default": False}},
         ["binding_token", "lab"], annotations={"readOnlyHint": False, "openWorldHint": False}),
    tool("list_recent_research", "Display confirmed research receipts across chats, newest first. Works without a snapshot.",
         {
             **TOKENS,
             **READ_TARGET,
             "limit": {"type": "integer", "minimum": 1, "maximum": MAX_RECENT_RECORDS, "default": 1,
                       "description": "Number of recent records."},
         }, ["binding_token"], _meta=TOOL_META, annotations=READ_ONLY),
    tool("search_research", "Display matches and coverage in an approved snapshot and scope. Exact IDs need no model.",
         {
             **TOKENS,
             **READ_TARGET,
             "query": SEARCH_QUERY,
             "limit": {"type": "integer", "minimum": 1, "maximum": MAX_HITS, "default": 5},
             "mode": SEARCH_MODE,
         }, ["binding_token", "query"], _meta=TOOL_META, annotations=READ_ONLY),
    tool("lookup_research", "Read recent receipts or query the approved snapshot during analysis.",
         {
             **TOKENS, **READ_TARGET, "query": SEARCH_QUERY, "mode": {"type": "string", "enum": list(MODES)},
             "limit": {"type": "integer", "minimum": 1, "maximum": MAX_HITS,
                       "description": "Maximum results. Defaults to one for recent records or five for snapshot search."},
         }, ["binding_token"], annotations=READ_ONLY),
    tool("inspect_research", "Inspect live records or live_impact. Question and impact views use the approved snapshot.",
         {**TOKENS, **READ_TARGET, "record_id": {"type": "string"},
          "tool_call_id": {"type": "string", "description": "Tool event in this chat and lab."},
          "view": {"enum": ["record", "question", "impact", "live_impact"], "default": "record"}},
         ["binding_token"], annotations=READ_ONLY),
    tool("capture_research", "Record research quietly. Set display for a card. Supply title and summary except for checked claims.",
         RECORD_FIELDS, RECORD_REQUIRED, _meta=TOOL_META, annotations=RECORD_ANNOTATIONS),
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
    background = name in {"lookup_research", "capture_research"}
    if name == "lookup_research":
        name = "search_research" if "query" in arguments else "list_recent_research"
    elif name == "capture_research":
        name = "record_research"
    if name == "assess_research":
        identifier = arguments.get("record_id")
        if set(arguments) != {"binding_token", "record_id"} or not isinstance(identifier, str) or not ID.fullmatch(identifier):
            raise ValueError("A confirmed claim ID is required.")
        result = assess(bridge, binding, identifier, replay_existing=True)
        recheck_review(bridge, binding, arguments, search)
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
        return tool_result({**destination, **bridge.status(binding, include_chat=True)})
    if name == "list_recent_research":
        limit = arguments.get("limit", 1)
        if not (arguments.keys() <= {"binding_token", "limit", *READ_TARGET}
                and type(limit) is int and 1 <= limit <= MAX_RECENT_RECORDS):
            raise ValueError("Invalid recent research arguments.")
        target = bridge.read_destination(binding, arguments)
        receipt = {"project": target["project_name"], "lab": target["lab_name"],
                   "source": "codex_archive_receipts", "records": bridge.recent_research(target, limit)}
        recheck_review(bridge, target, arguments, search)
        if background:
            return tool_result(receipt)
        records, details = recent_card_data(receipt["records"])
        reply = tool_result({**receipt, "records": records}, card=bool(records))
        if details:
            reply["_meta"] = {RECENT_DETAILS_KEY: details}
        return reply
    if name == "search_research":
        result = search_research(bridge, bridge.read_destination(binding, arguments), arguments, search)
        return tool_result(result, card=not background and (bool(result["hits"]) or result["coverage"] != "complete"))
    if name == "inspect_research":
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
    display = arguments.get("display", not background)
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
    if not (isinstance(title, str) and 0 < len(title.strip()) <= 180 and isinstance(summary, str)
            and 0 < len(summary.strip()) <= 6000):
        raise ValueError("Provide a title and summary for this record.")
    title = title.strip()
    fields = {"summary": summary.strip(), "sources": sources, "recorded_by": "Codex MCP",
              "codex_turn": binding["turn"]}
    scientific = research_fields(category, arguments, inputs, fields["summary"])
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
    if category == "claim" and (readings or cites_measurement) and assertion is None:
        # Preserve idempotent delivery for claims accepted by earlier plugin versions.
        with bridge.open() as db:
            previous = db.execute("SELECT 1 FROM entry WHERE session=? AND event=?", (binding["session"], event)).fetchone()
        if not previous:
            raise ValueError("A direct measurement claim needs an assertion. Use evidence from a derivation for an interpreted result.")
    offset, document = bridge.enqueue(binding, event, category, title, {**fields, **scientific}, inputs)
    local = bridge.archive(binding, offset)
    receipt = {"offset": offset, **destination, **bridge.status(binding, offset),
               **{key: value for key, value in local.items() if key == "local_retry"}}
    if receipt["local_record"] and category in {"claim", "correction"}:
        try:
            receipt.update(bridge.finish_review(binding, receipt["local_record"], category))
        except ERRORS:
            receipt["review_pending"] = True
    reply = tool_result(receipt)
    if display and receipt["local_record"]:
        details = record_details(document)
        if "review" in receipt:
            details["review"] = receipt["review"]
        reply.update(card_data(receipt, category, title, fields, details))
    return reply


def context_output(binding, progress, projects):
    lab = binding["lab_name"]
    selection = (f"Naome selected lab {lab} for this turn. " if lab else "No lab is selected for recording. ")
    selection += f"The workspace project is {binding['project_name']}. "
    context = (
        f"{selection}Enrolled projects and labs: {encode(projects)}. "
        f"Use binding_token {binding['token']} only in Naome tools this turn. "
        "For authorized R&D, follow naome-lab-research. Quietly capture question, method, measurements and "
        "evidence-linked claims as work progresses. Honor workspace recording permissions. On denial, continue "
        "without retrying the write. Routine work uses automatic hooks. Use lookup_research for analysis and "
        "display tools for requested cards."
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
    if event == "PostToolUse":
        name, call_id = payload.get("tool_name"), payload.get("tool_use_id")
        if (not isinstance(name, str) or not name or len(name) > 180
                or not isinstance(call_id, str) or not call_id or len(call_id) > 180):
            return {}
        if "naome" in name.lower() and "mcp" in name.lower():
            return {}
    bridge = Bridge()
    cwd = payload.get("cwd")
    if event == "UserPromptSubmit":
        project = bridge.project_at(cwd)
        if not project:
            bridge.leave_project(session, turn)
            return {}
        try:
            binding, issue = bridge.begin_turn(project, session, turn)
        except ValueError as error:
            return prompt_context(str(error))
        if not binding:
            return prompt_context(f"{issue} Do not reuse a previous token.")
        progress = bridge.flush(binding)
        return context_output(binding, progress, bridge.project_catalog())
    binding = bridge.turn_binding(cwd, session, turn)
    if not binding:
        return {}
    if event == "PostToolUse":
        response = payload.get("tool_response")
        fields = {"codex_turn": turn, "tool_call_id": call_id, "tool_name": name,
                  "tool_input_sha256": digest(payload.get("tool_input")),
                  "tool_response_sha256": digest(response), "recorded_by": "Codex PostToolUse"}
        if isinstance(response, dict):
            for key in ("exit_code", "isError"):
                if type(response.get(key)) in (bool, int):
                    fields[key] = response[key]
        key = f"tool:{turn}:{call_id}"
        offset, document = bridge.enqueue(binding, key, "observation", "Observed Codex tool completion", fields)
        local = bridge.archive(binding, offset)
        receipt = local["local_record"]
        known_status = "exit_code" in fields or "isError" in fields
        succeeded = known_status and not fields.get("isError") and fields.get("exit_code", 0) == 0
        if receipt and succeeded and not any(edge["role"] == "question" for edge in document["inputs"]):
            return {}
        context = f"NAOME observation {receipt}." if receipt else f"NAOME event {key} is in the pending local queue."
        return {"hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": context,
        }}
    elif event in {"Stop", "Interrupt"}:
        offset, _ = bridge.enqueue(binding, f"{event}:{turn}", "observation", "Observed Codex turn event",
                                {"codex_turn": turn, "hook_event": event, "recorded_by": "Codex hook"})
        if event == "Interrupt":
            bridge.archive(binding, offset, budget=0.8)
        else:
            progress = bridge.flush(binding)
            if progress["chat_pending_local"] or progress.get("local_retry") or progress.get("chat_pending_reviews"):
                return {"systemMessage": "NAOME still has local records queued."}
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
            return {"content": [{"type": "text", "text": message}], "isError": True}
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
