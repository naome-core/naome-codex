"""Local stdio MCP tools for the NAOME research lab."""

import receipt_snapshots
from acquisition import ARTIFACT_FILE, acquisition_kind, read_artifact_file, read_measurement_file
from agent_view import question_card_view, recent_view, record_view, related_view, search_view, select, topic_view, write_view
from archive_search import MAX_HITS, QUERY_LIMIT, RECEIPT_SOURCE, recheck_evidence, search_research
from benchmark import BENCHMARK_REPORT, benchmark_report
from bridge import BRIDGE_ERRORS, Bridge, digest, encode
from card_resource import QUESTION_CONTENT_KEY, RECENT_DETAILS_KEY, TOOL_META
from claim_review import assess, finish_review, validate_replacement
from codex_context import bind_request
from connections import related
from evidence import (
    COVERAGE_SCHEMA, ID, KINDS, RESEARCH_FIELDS, RefutedAssertion, assertion_statement, bind_assertion, measurement,
    reading_value, scalar_agrees,
    research_fields, research_inputs, workflow_fields,
)
from finding import FINDING_FIELDS, FINDING_REQUIRED, finding_request, record_finding
from finding_sources import MAX_FINDINGS, findings
from recall import recall, topic_request
from recording_status import recording_status
from project import PROJECT, create_project
from protocol_cli import DeliveryError, ProtocolError
from protocol_tools import (
    ASSESS_FIELDS, AT_POLICY, CAPTURE_FIELDS, CONTROLLER, FLAG, IDENTIFIER, INSPECT_FIELDS, INSPECT_VIEWS, NATIVE_CATEGORIES, Protocol, QUERY, REQUEST,
)
from exchange import EXCHANGE_FIELDS
from native_checks import NativeChecks
from research_card import card_data, recent_card_data, research_text
from research_privacy import check_research_input
from research_view import exact_search_record, inspect_research, native_question, native_record, resume_research

READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "openWorldHint": False}
MAX_RECENT_RECORDS = 10
LAB = {"type": "string", "description": "Enrolled lab name."}
READ_TARGET = {
    "project": {"type": "string", "description": "Enrolled project to read."},
    "lab": LAB,
}
SEARCH_QUERY = {"type": "string", "maxLength": QUERY_LIMIT,
                "description": "Snapshot subject, ID or receipt keywords."}
LOOKUP_FIELDS = {
    "kind": {"type": "string", "description": "Record kind."},
    "after": {"type": "string", "description": "Discovery cursor."},
    **READ_TARGET, **AT_POLICY, "query": SEARCH_QUERY,
    "scope": {"type": "string", "description": "Exact source scope in an explicitly selected inventory."},
    "source": {"enum": [RECEIPT_SOURCE], "description": "Confirmed local receipts."},
    "limit": {"type": "integer", "minimum": 1, "maximum": MAX_HITS,
              "description": f"1 to {MAX_HITS}. Default 1 recent or 5 matches."},
}
DETAIL = {"enum": ["compact", "full"], "default": "compact"}
RECORD_FIELDS = {
    "benchmark_report": BENCHMARK_REPORT,
    **CAPTURE_FIELDS,
    "detail": DETAIL,
    "input_head": {**IDENTIFIER, "description": "Snapshot for external inputs."},
    "measurement_file": {"type": "string", "description": "Workspace JSON scalar or paired reading."},
    "artifact_file": {**ARTIFACT_FILE, "description": "Inline attachment up to 256 KiB. Whole native files up to 16 MiB."},
    **RESEARCH_FIELDS, "display": {"type": "boolean", "default": False},
    "category": {"type": "string", "enum": [*KINDS, *NATIVE_CATEGORIES]},
    "title": {"type": "string", "maxLength": 180},
    "summary": {"type": "string", "maxLength": 6000},
    "sources": {"type": "array", "items": {"type": "string", "maxLength": 500}, "maxItems": 12,
                "description": "Evidence citations."},
}
RECORD_REQUIRED = ["category"]
APPEND_ANNOTATIONS = {**READ_ONLY, "readOnlyHint": False}
CHANGE_ANNOTATIONS = {**APPEND_ANNOTATIONS, "destructiveHint": True}
SETUP_WRITES = {"capture_research", "record_finding", "retry_research_delivery"}
SNAPSHOT_LIMITS = {
    "max_bytes": {"type": "integer", "minimum": 1, "default": receipt_snapshots.MAX_BYTES,
                  "description": "Logical byte budget per missing search snapshot on this retry only."},
    "max_steps": {"type": "integer", "minimum": 1, "default": receipt_snapshots.MAX_STEPS,
                  "description": "Work budget per missing search snapshot on this retry only."},
}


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
    tool("create_project", "Create a new workspace and private archive only on explicit request. "
         "Requires project creation approval in the local settings.",
         {
             "project": {"type": "string", "pattern": f"^{PROJECT}$",
                         "description": "A short lowercase name for the new project and its folder."},
         }, ["project"], annotations=APPEND_ANNOTATIONS),
    tool("research_status", "Check the lab and queue. For recording checks use view=recording and report readiness. "
         "Do not create a test entry unless explicitly requested.",
         {"view": {"enum": ["recording"]}}, [], annotations=READ_ONLY),
    tool("select_lab", "Select a lab within this workspace project before recording evidence in this turn. "
         "Set remember only when the user wants it as this chat's default lab.",
         {"lab": LAB, "remember": {"type": "boolean", "default": False}},
         ["lab"], annotations=CHANGE_ANNOTATIONS),
    tool("resume_research", "Continue a question and optional plan in this project and lab. "
         "Use include_workflow for details or head for transferred studies.",
         {**AT_POLICY, "scope": LOOKUP_FIELDS["scope"], "question": IDENTIFIER, "plan": IDENTIFIER,
          "include_workflow": FLAG},
         ["question"], annotations=CHANGE_ANNOTATIONS),
    tool("lookup_research", "Find prior work in approved local evidence. Use topic for keywords and query for one project. "
         "Lookup cannot enroll, record or retry delivery. Other projects require an explicitly shared lab.",
         {**LOOKUP_FIELDS, "topic": {"type": "string", "minLength": 1, "maxLength": QUERY_LIMIT,
                                     "description": "Distinctive keywords, a source revision, exact subject or ID."},
          "alternatives": {"type": "array", "maxItems": 3, "items": SEARCH_QUERY,
                           "description": "Up to 3 topic synonyms or translations."},
          "methods_only": {**FLAG, "description": "Restrict topic to plans, methods and research decisions, including open work."},
          "project_only": {**FLAG, "description": "Omit for earlier local work. Set true only when archived evidence is explicitly limited to this project."},
          "expand": {**FLAG, "description": "Resend repeated topic hits and inline all returned peer links."},
          "search": {"type": "object", "description": "Native SearchQuery, e.g. {\"filter\":{\"text\":{\"all\":\"sample rate\"}}}. "
                     "Use its limit, budget, byte_limit or since. Continue even empty pages with the same search, full head and after."},
          "at_head": {"type": "string", "description": "Head prefix, @ or @source."},
          "scan": {**FLAG, "description": "Bypass the optional index."},
          "require_index": {**FLAG, "description": "Native search only. Refuse an inventory fallback if the index is missing or invalid."},
          "detail": DETAIL, "display": {"type": "boolean", "default": False}},
         [], annotations=READ_ONLY),
    tool("show_research", "Open a card only on request. For a recording card pass just view=recording. Omit project and lab.",
         {**LOOKUP_FIELDS, "record_id": IDENTIFIER,
          "view": {"enum": ["record", "question", "recording"]}},
         [], _meta=TOOL_META, annotations=READ_ONLY),
    tool("inspect_research", "Use study with definition=methods for available options, checker for competing "
         "interpretations, plan for numbers, categories for labels, series for a run "
         "or pass head and record_id to inspect a plan or method. "
         "Use artifact with head and source occurrence or submitted blob ID to verify bytes. "
         "Use evidence for findings, source files and shared inputs. Use related for links, "
         "inventory for records, custody_inventory for records and blobs, custody_verify for selected proofs at head. "
         "Use record for provenance, question for studies, history for prefixes and revisit for a research decision. Discover capabilities and commands.",
         {**READ_TARGET, **INSPECT_FIELDS, "record_id": {"type": "string"},
          "against": {"type": "array", "items": IDENTIFIER, "maxItems": MAX_FINDINGS - 1, "uniqueItems": True,
                      "description": "In view=evidence put other finding IDs alongside record_id. No ranking."},
          "project_only": {**FLAG, "description": "Restrict evidence, related, study, artifact or a record at head to this project. Omit project and lab."},
          "expand": {**FLAG, "description": "Resend repeated peers in related."},
          "include_workflow": {"type": "boolean", "description": "In view=question, include methods, evaluations and visible revisions."},
          "view": {"enum": ["summary", "record", "question", "impact", "live_impact", "related", "evidence", *INSPECT_VIEWS], "default": "summary"}},
         [], annotations=READ_ONLY),
    tool("record_finding", "In an approved workspace, save title, question, method, observation, sources, artifacts, summary and limits. "
         "For rule-based work include study_head and check verification. Cite any native decision in references. "
         "Keep text fields within 500 characters. For stage=observation omit summary and verdict. "
         "Finish with title, continue_from=observation ID, summary and limits.",
         {**FINDING_FIELDS, "detail": DETAIL, "assertion": {**RESEARCH_FIELDS["assertion"],
          "description": "Check measurement_file or a continued reading, e.g. {difference_above:15, unit:'ticks'}."}},
         FINDING_REQUIRED,
         annotations={**APPEND_ANNOTATIONS, "title": "Record Local Finding"}),
    tool("capture_research", "Append to the active local NAOME Protocol archive. Cite sources for notes. "
         "Use study to save a plan before measuring, then run its rule on files and replay results. "
         "Requires an approved workspace. Use document for exact Protocol fields and links, file for a queued source up to 16 MiB. "
         "For larger files use direct=true and artifact_file.expected_sha256. "
         "Use custody or stream for pinned batches. Sign only with explicit authorization.",
         RECORD_FIELDS, RECORD_REQUIRED,
         annotations={**APPEND_ANNOTATIONS, "title": "Capture Local Research"}),
    tool("assess_research", "Use record_id for a Codex measurement. Assess an AssessmentQuery at head, "
         "batch via assess_session, replay receipts or reassess. Verify signatures using a trusted public key.",
         {**ASSESS_FIELDS}, [], annotations={**APPEND_ANNOTATIONS, "title": "Check Local Evidence"}),
    tool("propose_research", "Generate alternatives with an admitted generator and ProposalRequest. "
         "Supply question, generator, limit, budget and optional inputs. Use seal for selected plan readback.",
         {**QUERY, "seal": FLAG}, [*QUERY], annotations=APPEND_ANNOTATIONS),
    tool("investigate_research", "Record a native ResearchStep at a pinned head and policy. Choose or strategize, "
         "observe separately, check, revise, compute, adapt, consider, apply, reverse or assess a consequence. "
         "No execution. Use seal for a new full snapshot, then inspect_research view=revisit under your policy.",
         {**QUERY, "seal": FLAG, "budget": {"type": "integer", "minimum": 1}}, [*QUERY],
         annotations=APPEND_ANNOTATIONS),
    tool("compare_research", "Apply the sealed comparison and criterion to a signed ComparisonRequest. "
         "Select the rule explicitly. Named evidence alone cannot establish independent control.",
         {**QUERY, "controller_key": CONTROLLER,
          "rule": {"enum": ["defined-study", "evidence-comparison"],
                   "description": "Protected trial with controller or named evidence with witness. No fallback."},
          "seal": {**FLAG, "description": "Snapshot the full local inventory and read back the decision."}},
         [*QUERY, "controller_key", "rule"], annotations=APPEND_ANNOTATIONS),
    tool("review_research", "ReviewRequest for provenance, independence, exposure and corrections. Check each row.",
         {"request": REQUEST}, ["request"], annotations=READ_ONLY),
    tool("exchange_research", "Preview, extract or open a local .nao using private staging. Extraction and recovery write local files. "
         "For atomic merge or custody trace supply sources with file and independent "
         "expected_head. Recover a large source locally in one call with operation=recover, head, parts, "
         "expected_sha256 and file. Supply receipts for replay. Use project for explicitly authorized signed selections and show for verified bytes.",
         {**EXCHANGE_FIELDS}, ["operation"], annotations=CHANGE_ANNOTATIONS),
    tool("retry_research_delivery", "Set up an approved workspace or retry this chat's pending writes, reviews and search snapshots. "
         "Use findings_only for accepted findings, or project_pending for all pending records across chats in this project and lab.",
         {"findings_only": FLAG, "project_pending": FLAG, **SNAPSHOT_LIMITS}, [],
         annotations={**APPEND_ANNOTATIONS, "title": "Retry Local Delivery"}),
]


def tool_result(receipt):
    return {"content": [{"type": "text", "text": encode(receipt)}], "isError": False}


def available_tools():
    """Advertise optional downloads only for tools that can install a runtime."""
    try:
        bridge = Bridge(read_only=True)
        network = not bridge.bundled and bridge.allow_download and (
            bridge.use_private_runtime or any(lab["private_runtime"] for lab in bridge.managed_archives.values()))
    except BRIDGE_ERRORS:
        network = False
    return tool_catalog(network=network)


def tool_catalog(*, network):
    if not network:
        return TOOLS
    names = SETUP_WRITES | {"create_project"}
    return [{**tool, "annotations": {**tool["annotations"], "openWorldHint": True}}
            if tool["name"] in names else tool for tool in TOOLS]


def show_record(bridge, binding, arguments):
    view = arguments.get("view", "record")
    cards = {}
    if view not in ("record", "question") or "record_id" not in arguments:
        raise ValueError("Provide a record ID and use view=record or view=question.")
    if "head" in arguments:
        record = (native_question(bridge, binding, arguments, card=True) if view == "question" else
                  native_record(bridge, binding, arguments, cards=cards))
    else:
        record = inspect_research(bridge, binding, {**arguments, "view": view}, cards=cards, include_dependents=False)
    if view == "question":
        content = record.pop("card_content")
        return {**tool_result(question_card_view(record)), "structuredContent": record,
                "_meta": {QUESTION_CONTENT_KEY: content}}
    return record_card(record, cards)


def record_card(record, cards=None):
    fields = record["fields"]
    sources = fields.get("sources")
    category = fields.get("category")
    details = select(record, "inputs", "linked_records", "measurement", "coverage", "review", "assessment", "assessment_history")
    if cards:
        details.update(cards.get(record["record_id"], {}))
    summary_record = record_view(record)
    if "measurement" in summary_record:
        details["measurement"] = summary_record["measurement"]
    reply = tool_result(summary_record)
    reply.update(card_data({**record, "local_record": record["record_id"]},
                           category if isinstance(category, str) else record["kind"], record["title"],
                           {**fields, "summary": "" if record["kind"] == "assessment" else research_text(fields),
                            "sources": [source for source in sources if isinstance(source, str)]
                            if isinstance(sources, list) else []},
                           details))
    return reply


def requires_write(name, arguments):
    if name == "assess_research":
        return arguments.get("operation") not in (
            "replay", "compute", "verify_execution", "verify_disclosure", "verify_signature")
    return name in SETUP_WRITES | {"create_project", "select_lab", "resume_research", "propose_research",
                                   "investigate_research", "compare_research", "exchange_research"}


def do_tool(name, arguments, meta=None, pages=None):
    if not isinstance(arguments, dict):
        raise ValueError("Tool arguments must be an object.")
    if any(key in arguments for key in ("binding_token", "workspace", "_meta")):
        raise ValueError("Workspace and turn identity come from Codex.")
    check_research_input(arguments)
    context = meta.get("x-codex-turn-metadata") if isinstance(meta, dict) else None
    readonly = isinstance(context, dict) and context.get("sandbox_mode") == "read-only"
    write = requires_write(name, arguments)
    if readonly and write:
        raise ValueError("This Codex turn is read-only. Continue without recording.")
    bridge = Bridge(read_only=not write)
    if name == "create_project":
        return tool_result(create_project(bridge, arguments))
    finding = finding_request(arguments) if name == "record_finding" else None
    query = topic_request(arguments) if name == "lookup_research" and "topic" in arguments else None
    if name == "retry_research_delivery":
        findings_only = arguments.get("findings_only", False)
        project_pending = arguments.get("project_pending", False)
        limits = {k: v for k, v in arguments.items() if k not in ("findings_only", "project_pending")}
        if (type(findings_only) is not bool or type(project_pending) is not bool or findings_only and project_pending
                or limits.keys() - SNAPSHOT_LIMITS.keys()
                or any(type(v) is not int or v < 1 for v in limits.values())):
            raise ValueError("Choose one optional retry scope and positive integer max_bytes or max_steps.")
    setup = name in SETUP_WRITES and (name != "capture_research"
                                     or arguments.get("category") in (*KINDS, *NATIVE_CATEGORIES))
    bridge, binding, issue = bind_request(bridge, meta, write=write, setup=setup)
    if name in ("research_status", "show_research") and arguments.get("view") == "recording":
        status = recording_status(bridge, binding, issue)
        if readonly and status["recording"] in ("ready", "setup_approved", "manual_only"):
            status["recording"] = "read_only"
        for key in arguments.keys() - {"view"}:
            if (name != "show_research" or key not in {"project", "lab"}
                    or not status[key] or arguments[key] != status[key]):
                raise ValueError("Recording status uses the current workspace. Pass view=recording alone.")
        reply = tool_result(status)
        if name == "show_research":
            reply["structuredContent"] = status
        return reply
    if not binding:
        if issue in {"workspace_unenrolled", "setup_approved", "read_only", "paused"}:
            if name == "lookup_research" and "topic" in arguments:
                return tool_result({"automatic_research": False, "reason": issue, "coverage": "unavailable", "hits": []})
            if issue == "paused":
                raise ValueError("Recording is paused in the local research settings.")
            raise ValueError("This workspace has no available Naome project. Check recording status and local approval.")
        raise ValueError("Codex did not supply a unique workspace and active turn. Continue without recording.")
    if query is not None:
        report = recall(bridge, binding, arguments, request=query)
        if readonly or bridge.paused(binding["project"]):
            report.update(automatic_research=False, reason="read_only" if readonly else "paused",
                          next_action="Continue without recording.")
        return tool_result(topic_view(report, pages, binding, arguments))
    if finding:
        with bridge.open() as db:
            return tool_result(record_finding(bridge, db, binding, *finding))
    if name == "inspect_research":
        view = arguments.get("view", "summary")
        if view == "evidence":
            return tool_result(findings(bridge, binding, arguments))
        if view == "related":
            report = related(bridge, binding, arguments)
            return tool_result(related_view(report, pages, binding, arguments))
        if view == "summary":
            record = (native_record(bridge, binding, arguments) if "head" in arguments else
                      inspect_research(bridge, binding, {**arguments, "view": "record"}, include_dependents=False))
            return tool_result(record_view(record))
        if "head" in arguments:
            if view == "record" and "project_only" in arguments:
                return tool_result(native_record(bridge, binding, arguments))
            if view == "question":
                return tool_result(native_question(bridge, binding, arguments))
        elif view not in INSPECT_VIEWS:
            return tool_result(inspect_research(bridge, binding, arguments))
    if (name in {"inspect_research", "propose_research", "investigate_research", "compare_research", "review_research", "exchange_research"}
            or name == "lookup_research" and "search" in arguments
            or name == "capture_research" and arguments.get("category") in NATIVE_CATEGORIES
            or name == "assess_research" and "operation" in arguments):
        with bridge.open() as db:
            return tool_result(Protocol(bridge, db, binding).run(name, dict(arguments)))
    if name == "resume_research":
        return tool_result(resume_research(bridge, binding, arguments))
    if name == "assess_research":
        identifier = arguments.get("record_id")
        if set(arguments) != {"record_id"} or not isinstance(identifier, str) or not ID.fullmatch(identifier):
            raise ValueError("A confirmed claim ID is required.")
        with bridge.open() as db:
            result = assess(bridge, db, binding, identifier, replay_existing=True)
        recheck_evidence(bridge, binding, arguments)
        return tool_result(result)
    if name == "select_lab":
        remember = arguments.get("remember", False)
        if not (arguments.keys() <= {"lab", "remember"} and type(remember) is bool):
            raise ValueError("Invalid lab selection arguments.")
        selected = bridge.select_lab(binding, arguments.get("lab"), remember)
        if not selected:
            raise ValueError("This is no longer the active Codex turn.")
        return tool_result({"project": selected["project_name"], "lab": selected["lab_name"]})
    if name == "research_status":
        if arguments:
            raise ValueError("Omit arguments for queue status or use view=recording for readiness.")
        with bridge.open() as db:
            return tool_result({"project": binding["project_name"], "lab": binding["lab_name"], **bridge.status(db, binding)})
    if name == "retry_research_delivery":
        if (findings_only or project_pending) and not binding["lab"]:
            raise ValueError("Select the lab for the pending project records.")
        with bridge.open() as db:
            if findings_only or project_pending:
                progress = bridge.retry_pending(db, binding, include_turn=True, findings_only=findings_only,
                                                snapshot_limits=limits, allow_manual=project_pending)
                snapshots = receipt_snapshots.pending(bridge, db, binding, findings_only=findings_only)
                if snapshots:
                    progress["pending_snapshots"] = snapshots
                progress["pending_findings"] = bridge.pending_findings(db, binding)
                if project_pending:
                    progress["pending_records"] = bridge.pending_records(db, binding)
            else:
                progress = bridge.flush(db, binding, snapshot_limits=limits)
            if bridge.setup_issue:
                progress.setdefault("local_retry", bridge.setup_issue)
            return tool_result(progress)
    if name not in {"lookup_research", "capture_research", "show_research"}:
        raise ValueError("Unknown NAOME tool.")
    return research_response(bridge, binding, name, arguments.copy())


def research_response(bridge, binding, name, arguments):
    """Choose response detail and optional card data only for operations that support both."""
    show = name == "show_research"
    if show and ("record_id" in arguments or "view" in arguments):
        return show_record(bridge, binding, arguments)
    detail = arguments.pop("detail", "compact")
    if detail not in ("compact", "full"):
        raise ValueError("Use compact or full detail.")
    compact = detail == "compact"
    display = show or arguments.pop("display", False)
    if type(display) is not bool:
        raise ValueError("display must be a boolean.")
    cards = {} if display else None
    if name == "capture_research":
        with bridge.open() as db:
            receipt = capture_record(bridge, db, binding, arguments)
        body = write_view(receipt) if compact else receipt
        reply = tool_result(body)
        if display and receipt["local_record"]:
            try:
                shown = show_record(bridge, binding, {"record_id": receipt["local_record"]})
            except BRIDGE_ERRORS:
                # A failed display read cannot undo a confirmed write.
                return tool_result({**body, "card_unavailable": True})
            reply.update({key: shown[key] for key in ("structuredContent", "_meta")})
        return reply

    if not {"query", "kind", "after", "head"} & arguments.keys():
        limit = arguments.get("limit", 1)
        if not (arguments.keys() <= {"limit", "source", *READ_TARGET}
                and ("source" not in arguments or arguments["source"] == RECEIPT_SOURCE)
                and type(limit) is int and 1 <= limit <= MAX_RECENT_RECORDS):
            raise ValueError("Invalid recent research arguments.")
        target = bridge.read_destination(binding, arguments)
        receipt = {"project": target["project_name"], "lab": target["lab_name"],
                   "source": RECEIPT_SOURCE, "records": bridge.recent_research(target, limit, cards=cards)}
        recheck_evidence(bridge, target, arguments)
        body = recent_view(receipt) if compact else receipt
        reply = tool_result(body)
        if not display:
            return reply
        records, details = recent_card_data(receipt["records"], cards)
        if show or records:
            reply["structuredContent"] = {**receipt, "records": records}
        if details:
            reply["_meta"] = {RECENT_DETAILS_KEY: details}
        return reply

    target = bridge.read_destination(binding, arguments)
    result = search_research(bridge, target, arguments, include_links=not compact or display,
                             compact=compact and not display, cards=cards)
    hits = result["hits"]
    if (show and len(hits) == 1 and hits[0].get("exact_id") is True
            and hits[0]["record_id"] == arguments.get("query", "").strip()):
        return record_card(exact_search_record(bridge, target, arguments, result), cards)
    reply = tool_result(search_view(result) if compact else result)
    if show or (display and (hits or result["coverage"] != "complete")):
        reply["structuredContent"] = result
        if cards:
            reply["_meta"] = {RECENT_DETAILS_KEY: cards}
    return reply


def capture_record(bridge, db, binding, arguments):
    if not arguments.keys() <= RECORD_FIELDS.keys() - (CAPTURE_FIELDS.keys() - {"artifact_file"}):
        raise ValueError("Invalid research record arguments.")
    if not binding["lab"]:
        raise ValueError("Use select_lab before recording in this workspace.")
    category = arguments["category"]
    destination = {"project": binding["project_name"], "lab": binding["lab_name"]}
    title, summary = arguments.get("title"), arguments.get("summary")
    sources = arguments.get("sources", [])
    if not (
        category in KINDS
        and isinstance(sources, list) and len(sources) <= 12
        and all(isinstance(s, str) and 0 < len(s.strip()) <= 500 for s in sources)
    ):
        raise ValueError("Invalid research record fields.")
    inputs = research_inputs(arguments, category)
    external = None
    if "input_head" in arguments:
        head = arguments["input_head"]
        if not inputs or not isinstance(head, str) or not ID.fullmatch(head):
            raise ValueError("An input head requires a snapshot ID and typed links.")
        protocol = Protocol(bridge, db, binding)

        def external(target):
            return protocol.run("inspect_research", {"view": "record", "head": head, "record_id": target})

    documents = bridge.validate_inputs(db, binding, category, inputs, external)

    def read_hypotheses(identifiers):
        return bridge.validate_inputs(db, binding, "method",
                                      [{"role": "claim", "target": ref} for ref in identifiers], external)

    workflow = workflow_fields(category, arguments, inputs, documents, read_hypotheses)
    readings = [e["target"] for e in inputs if e["role"] == "reading"]
    assertion = arguments.get("assertion")
    checked_difference = False
    if "assertion" in arguments:
        if category != "claim" or len(readings) != 1:
            raise ValueError("A structured assertion requires a claim with exactly one reading.")
        observed = documents[readings[0]]
        reading = reading_value(observed)
        statement = assertion_statement(assertion)
        if "difference_above" in assertion:
            checks = NativeChecks(bridge, binding)
            try:
                checked_difference = checks.difference(assertion, reading)
            except DeliveryError:
                # The local queue retains the proposal and checks it before any later deposit.
                pass
            else:
                if not checked_difference:
                    raise RefutedAssertion()
        elif not scalar_agrees(assertion, reading):
            raise RefutedAssertion()
        if title not in (None, observed["subject"]) or summary not in (None, statement):
            raise ValueError("Omit title and summary on a checked claim. Its statement is generated from the assertion.")
        title, summary = observed["subject"], statement
    payload = None
    artifact = None
    benchmark = None
    if "benchmark_report" in arguments:
        if category != "observation" or arguments.keys() - {"category", "benchmark_report", "display", "inputs"}:
            raise ValueError("Use an observation with only the selected benchmark report and optional inputs.")
        title, report, payload = benchmark_report(bridge, binding, arguments["benchmark_report"])
        summary, sources = report["summary"], report["sources"]
        artifact, benchmark = report["artifact"], report["benchmark"]
        arguments = {**arguments, "sources": sources}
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
        scientific.update(acquisition=acquisition_kind(artifact) if "artifact_file" in arguments else "workspace_json",
                          artifact=artifact)
    if benchmark:
        scientific.update(benchmark=benchmark, acquisition="benchmark_report")
    if category == "measurement":
        for edge in inputs:
            source = documents.get(edge["target"])
            if (source and edge["role"] in {"reading", "occurrence", "evidence", "source-input"}
                    and source["fields"].get("acquisition") in {"workspace_json", "tool_structured_content"}
                    and arguments["measurement"] != reading_value(source)):
                raise ValueError("The measurement differs from the acquired reading. Record a derivation for a transformed value.")
    if assertion is not None:
        bind_assertion(scientific, inputs, assertion, reading)
    replacements = [e["target"] for e in inputs if e["role"] == "replacement-reading"]
    if replacements:
        versions = [e["target"] for e in inputs if e["role"] == "source-version"]
        if len(replacements) != 1 or len(versions) != 1 or replacements == versions or "coverage" in arguments:
            raise ValueError("A replacement needs one distinct complete original measurement.")
        validate_replacement(documents[versions[0]], documents[replacements[0]])
    # Keep the existing event prefix so queued and confirmed typed writes can still be retried.
    identity = [category, title, fields, []]
    if artifact or RESEARCH_FIELDS.keys() & arguments.keys():
        identity.extend([inputs, scientific])
    event = "research:" + digest(identity)
    cites_measurement = any(edge["role"] != "references" and
                            documents[edge["target"]]["fields"].get("category") == "measurement" for edge in inputs)
    replay_only = category == "claim" and (bool(readings) or cites_measurement) and assertion is None
    if external:
        protocol.recheck()
    if bridge.pinned_by_destination:
        recheck_evidence(bridge, binding, arguments)
    offset = bridge.enqueue(db, binding, event, category, title, {**fields, **scientific}, inputs,
                            replay_only=replay_only, payload=payload)
    bridge.retry_pending(db, binding)
    local = bridge.archive(db, binding, offset, checked_difference=checked_difference)
    local.pop("document")
    receipt = {"offset": offset, **destination, **local}
    if receipt["local_record"] and category in {"claim", "correction"}:
        try:
            receipt.update(finish_review(bridge, db, binding, receipt["local_record"], category))
        except BRIDGE_ERRORS:
            receipt["review_pending"] = True
    return receipt


def dispatch(request, pages=None):
    if request["method"] == "tools/list":
        return {"tools": available_tools()}
    if request["method"] != "tools/call":
        return None
    details = request.get("params", {})
    try:
        return do_tool(details["name"], details.get("arguments", {}), details.get("_meta"), pages)
    except BRIDGE_ERRORS as error:
        message = str(error) if isinstance(error, (ValueError, DeliveryError)) else (
            "The local NAOME research bridge could not process the request."
        )
        result = {"content": [{"type": "text", "text": message}], "isError": True}
        if isinstance(error, ProtocolError):
            result["content"][0]["text"] = encode(error.failure)
        if details.get("name") == "show_research":
            result["structuredContent"] = {"display_error": True}
        return result
