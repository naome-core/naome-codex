#!/usr/bin/env python3
"""Record Codex hook events and launch the local MCP server."""

import json
import os
import sys

from benchmark import benchmark_report
from bridge import BRIDGE_ERRORS, Bridge, digest, encode
from evidence import execution_status, measurement
from host_execution import command_outcome
from study import begin_tool

INPUT_LIMIT = 8 * 1024 * 1024


def context_output(binding, progress, projects):
    lab = binding["lab_name"]
    selection = f"Selected lab {lab}." if lab else "No lab is selected for recording."
    context = (
        f"Naome project {binding['project_name']}. {selection} Labs by project {encode(projects)}. "
        f"Use binding_token {binding['token']} only in this turn's Naome tools. "
        "For authorized R&D, follow naome-lab-research. Capture evidence quietly in the selected local archive "
        "within recording permissions and "
        "continue without retrying denied writes. Routine hooks record automatically. "
        "Use lookup_research for analysis and show_research for requested cards. At research start, show_research(view=recording) checks the lab and installed hooks."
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
    if event == "PostToolUse" and name == "Bash":
        original = bridge.shell_invocation(cwd, session, call_id)
        if original:
            binding, turn = original, original["turn"]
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
        if name == "Bash":
            if "exit_code" in fields:
                fields["execution_source"] = "codex_hook"
            else:
                fields.update(command_outcome(session, turn, call_id))
        reading = None
        structured = response.get("structuredContent") if isinstance(response, dict) else None
        if isinstance(structured, dict) and fields["execution_status"] != "failed":
            try:
                reading = measurement(structured.get("measurement", structured))
            except ValueError:
                pass  # Other tool schemas remain ordinary hash-only observations.
        key = f"tool:{turn}:{call_id}"
        report = (benchmark_report(bridge, binding, name, call_id, response)
                  if reading is None and fields["execution_status"] != "failed" else None)
        offset, document = bridge.enqueue(binding, key, "observation", "Observed Codex tool completion", fields,
                                          tool_reading=reading, benchmark_report=report)
        if document.get("journal_only"):
            if fields["execution_status"] == "failed":
                context = f"NAOME journal recorded failed tool call {call_id}."
            elif document["inputs"]:
                context = f"NAOME journal tool call {call_id}."
            else:
                return {}
        else:
            local = bridge.archive(binding, offset)
            receipt, archived = local["local_record"], local["document"]
            status = archived["fields"]
            if (receipt and fields["execution_status"] != "failed" and status.get("context_basis") != "unobserved_start"
                    and not archived["inputs"]):
                return {}
            context = (f"NAOME {status['category']} {receipt}." if receipt
                       else f"NAOME event {key} is in the pending local queue.")
        return {"hookSpecificOutput": {
            "hookEventName": event,
            "additionalContext": context,
        }}
    elif event in {"Stop", "Interrupt"}:
        bridge.enqueue(binding, f"{event}:{turn}", "observation", "Observed Codex turn event",
                       {"codex_turn": turn, "hook_event": event, "recorded_by": "Codex hook"})
        if event == "Stop":
            progress = bridge.flush(binding)
            messages = []
            if progress["chat_pending_local"] or progress.get("local_retry") or progress.get("chat_pending_reviews"):
                messages.append("NAOME still has local records queued.")
            if progress.get("unmatched_tool_starts"):
                messages.append(f"NAOME has {progress['unmatched_tool_starts']} tool start(s) without a recorded completion.")
            if messages:
                return {"systemMessage": " ".join(messages)}
    return {}


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    os.umask(0o077)
    if len(sys.argv) != 2 or sys.argv[1] not in {"mcp", "hook"}:
        sys.exit("Usage: entry.py [mcp|hook]")
    if sys.argv[1] == "mcp":
        from mcp_server import serve

        serve(INPUT_LIMIT)
    else:
        try:
            data = sys.stdin.buffer.read(INPUT_LIMIT + 1)
            if len(data) > INPUT_LIMIT:
                raise ValueError("Hook input exceeds the recorder limit.")
            print(encode(hook(json.loads(data))))
        except BRIDGE_ERRORS as error:
            print(encode({"systemMessage": f"NAOME recorder could not process this event ({type(error).__name__})."}))
