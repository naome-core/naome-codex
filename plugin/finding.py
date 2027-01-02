"""Record an agent's retrospective finding with a recoverable, linked evidence trail."""

import re
from collections import Counter
from functools import cache

import wire_json
from acquisition import ARTIFACT_FILE, MAX_SOURCES, acquisition_kind, finding_attachments, read_measurement_file
from bridge import BRIDGE_ERRORS, digest, encode
from claim_review import assessment_conflict, document_at, finish_review, linked, reuse_review
from evidence import (
    EVALUATION, ID, RECORD_ID, RECORD_TOKEN, TEXT, text_field, validate_assertion,
)
from definition_recall import method_suggestions
from journal import insert_entry, prior_entry
from pinned_evidence import PinnedEvidence
from protocol_capture import archive_access, check_configuration
from protocol_cli import DeliveryError
from research_card import summary_preview
from routing import SharedLab
from source_ranges import file_coverage
from study import check_route, parent_row, split_parents

MAX_REFERENCES = 12
MAX_SERIES = 8
COST_COUNTERS = ("attempts", "wall_ms", "tool_calls", "input_tokens", "cached_input_tokens",
                 "output_tokens", "reasoning_output_tokens", "total_tokens", "usd_micros")
SERIES_HEAD = {"type": "string", "pattern": "^1:1:[0-9a-f]{64}$"}
CITED_RECORD = re.compile(rf"(?<!\w){RECORD_TOKEN}(?!\w)")
FINDING_FIELDS = {
    "stage": {"enum": ["observation", "result"], "default": "result",
              "description": "Observation has no verdict."},
    "continue_from": {"type": "string", "pattern": RECORD_ID,
                      "description": "Local record ID. Reuse question and unchanged method."},
    "new_question": {"type": "boolean", "description": "Separate a new study despite identical question and method text."},
    "relation": {"enum": ["follow_up", "replication", "counterevidence", "correction"],
                 "description": "With continue_from and new evidence. Only correction issues a notice. Explain change."},
    "study_head": {"anyOf": [SERIES_HEAD, {"type": "array", "items": SERIES_HEAD, "minItems": 1,
                                            "maxItems": MAX_SERIES, "uniqueItems": True}],
                   "description": "One head or a list of up to 8 page or run heads. Links all observed receipts, "
                                  "rules and plans from this project. Excludes synthetic controls."},
    "aliases": {"type": "array", "maxItems": 6, "items": {**TEXT, "maxLength": 80},
                "description": "Synonyms or translations."},
    "title": {**TEXT, "maxLength": 180, "description": "Short, concrete headline for the reader."},
    "artifacts": {
        "type": "array", "maxItems": MAX_SOURCES,
        "items": {"anyOf": [TEXT, {**ARTIFACT_FILE, "required": ["file"],
                                   "properties": {**ARTIFACT_FILE["properties"], "split": {"const": True}}}]},
        "description": f"Up to {MAX_SOURCES} authorized files or parts, 256 KiB each, 2 MiB total. Use split=true for a whole "
                       "larger input, without selectors. Include contrary evidence. "
                       "For fixes include {file,revision:'HEAD'}, current file, test and its input files. Exclude secrets.",
    },
    "question": TEXT,
    "method": {**TEXT, "description": "Actual procedure and conditions."},
    "observation": {**TEXT, "description": "Results, units and failures. No raw tool output."},
    "sources": {"type": "array", "items": TEXT, "minItems": 1, "maxItems": 12,
                "description": "Citations only. Attach authorized files in artifacts. Full IDs link unless references is supplied."},
    "costs": {"type": "object", "required": ["scope", "source_index"], "additionalProperties": False,
              "properties": {"scope": {**TEXT, "maxLength": 120},
                             "source_index": {"type": "integer", "minimum": 1, "maximum": 12},
                             "not_applicable": {"type": "array", "items": {"enum": list(COST_COUNTERS)},
                                                "minItems": 1, "uniqueItems": True},
                             **{k: {"type": ["integer", "null"], "minimum": 0} for k in COST_COUNTERS}},
              "description": "Optional reported work per observation. Give the scope including retries and a "
                             "1-based citation in sources. Leave unknown counters null. List explicitly inapplicable "
                             "counters in not_applicable. Never estimate."},
    "summary": {**TEXT, "description": "State the answer directly. Put supporting facts in observation."},
    "change": EVALUATION["properties"]["change"],
    "limits": {**TEXT, "description": "Material scope, uncertainty or contrary evidence."},
    "next_check": TEXT,
    "outcome": {**EVALUATION["properties"]["outcome"], "default": "descriptive"},
    "references": {"type": "array", "maxItems": MAX_REFERENCES, "uniqueItems": True,
                   "items": {"anyOf": [{"type": "string", "pattern": RECORD_ID},
                             {"type": "object", "required": ["record_id", "relation"], "additionalProperties": False,
                              "properties": {"record_id": {"type": "string", "pattern": RECORD_ID},
                                             "relation": {**TEXT, "maxLength": 80}}}]},
                   "description": f"Up to {MAX_REFERENCES} distinct records used. Label method, calibration, counterevidence or replication."},
    "measurement_file": {**TEXT, "description": "Workspace JSON measurement with units."},
    "assessment": {"type": "string", "pattern": RECORD_ID,
                   "description": "One native receipt for the same proposition as outcome. Use references for other evidence."},
}
FINDING_REQUIRED = ["title"]


def reported_costs(costs, sources):
    """Keep author-reported usage with its observation, separate from Protocol proof costs."""
    if (not isinstance(costs, dict) or costs.keys() - FINDING_FIELDS["costs"]["properties"].keys()
            or not text_field(costs.get("scope")) or len(costs["scope"]) > 120
            or type(costs.get("source_index")) is not int or not 1 <= costs["source_index"] <= len(sources)):
        raise ValueError("Give the cost scope and a 1-based source_index from the observation's sources.")
    values = {k: costs.get(k) for k in COST_COUNTERS}
    known = {k: v for k, v in values.items() if v is not None}
    inapplicable = costs.get("not_applicable", [])
    if "not_applicable" in costs and (not isinstance(inapplicable, list) or not inapplicable
            or any(k not in COST_COUNTERS for k in inapplicable)
            or len(set(inapplicable)) != len(inapplicable) or known.keys() & set(inapplicable)):
        raise ValueError("List distinct cost counters that do not apply and have no numeric value.")
    if (not (values.keys() & costs.keys() or inapplicable)
            or any(type(v) is not int or not 0 <= v < 2**53 for v in known.values())):
        raise ValueError("Report a measured cost, an explicit unknown, or an inapplicable counter.")
    for subset, total in (("cached_input_tokens", "input_tokens"), ("reasoning_output_tokens", "output_tokens"),
                          ("input_tokens", "total_tokens"), ("output_tokens", "total_tokens")):
        if subset in known and total in known and known[subset] > known[total]:
            raise ValueError(f"{subset} cannot exceed {total}.")
    if ({"input_tokens", "output_tokens", "total_tokens"} <= known.keys()
            and known["input_tokens"] + known["output_tokens"] != known["total_tokens"]):
        raise ValueError("Total tokens include input and output once. Keep cached and reasoning counts separate.")
    return {"scope": costs["scope"].strip(), "source_index": costs["source_index"], **values,
            **({"not_applicable": sorted(inapplicable)} if inapplicable else {})}


def cost_coverage(costs):
    """Describe the observation's author-reported ledger without interpreting effort."""
    if not costs:
        return {"state": "not_reported"}
    reported = [k for k in COST_COUNTERS if costs.get(k) is not None]
    inapplicable = costs.get("not_applicable", [])
    coverage = {"source_index": costs["source_index"], "reported": reported,
                "unknown_count": len(COST_COUNTERS) - len(reported) - len(inapplicable)}
    if inapplicable:
        coverage["not_applicable"] = inapplicable
    return coverage


def finding_fields(args):
    if not set(FINDING_REQUIRED) <= args.keys() <= FINDING_FIELDS.keys():
        raise ValueError("Provide a title and supported finding fields.")
    stage = args.get("stage", "result")
    if stage not in ("observation", "result"):
        raise ValueError("Use stage observation or result.")
    if "relation" in args and "continue_from" not in args:
        raise ValueError("For the same question use continue_from with the prior result ID and omit question. "
                         "For a new question omit relation and label the link in references.")
    if "continue_from" in args:
        if not isinstance(args["continue_from"], str) or not ID.fullmatch(args["continue_from"]) or "question" in args:
            raise ValueError("Use a confirmed record ID and omit question on continuation.")
    elif not {"question", "method"} <= args.keys():
        raise ValueError("A new study requires a question and method.")
    if "new_question" in args and (type(args["new_question"]) is not bool or "continue_from" in args):
        raise ValueError("Use new_question only with a new question and method.")
    if stage == "result" and not {"summary", "limits"} <= args.keys():
        raise ValueError("A result needs a summary and limits. Save unfinished work with stage observation.")
    if stage == "observation" and {"summary", "outcome", "change"} & args.keys():
        raise ValueError("An observation has no verdict. Use stage result to draw a conclusion.")
    values = {}
    if args.get("new_question"):
        values["new_question"] = True
    if stage == "observation":
        values["stage"] = stage
    if "relation" in args:
        relation = args["relation"]
        if relation not in FINDING_FIELDS["relation"]["enum"] or stage != "result" or "observation" not in args:
            raise ValueError("Use a supported relation, a new observation and a result.")
        if relation == "correction" and "change" not in args:
            raise ValueError("Explain the correction in change.")
        values["relation"] = relation
    for key in args.keys() - {"stage", "sources", "references", "outcome", "artifacts", "aliases",
                              "continue_from", "new_question", "assessment", "relation", "study_head", "costs"}:
        limit = FINDING_FIELDS[key]["maxLength"]
        if not text_field(args[key]) or len(args[key]) > limit:
            raise ValueError(f"Provide a nonempty {key} of at most {limit} characters.")
        values[key] = args[key].strip()
    if "continue_from" in args:
        values["continue_from"] = args["continue_from"]
    if "study_head" in args:
        heads = args["study_head"]
        if not isinstance(heads, list):
            heads = [heads]
        if (stage != "result" or not 1 <= len(heads) <= MAX_SERIES
                or not all(isinstance(h, str) and re.fullmatch(SERIES_HEAD["pattern"], h) for h in heads)
                or len(set(heads)) != len(heads)):
            raise ValueError("Provide one complete study head or a list of up to eight distinct heads on a result.")
        values["study_head"] = heads[0] if len(heads) == 1 else heads
    aliases = args.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > 6 or not all(text_field(a) and len(a) <= 80 for a in aliases):
        raise ValueError("Use up to six short aliases.")
    if aliases:
        values["aliases"] = list(dict.fromkeys(a.strip() for a in aliases))
    if "observation" not in args:
        if (stage != "result" or "continue_from" not in args
                or {"method", "sources", "measurement_file", "costs"} & args.keys()):
            raise ValueError("Supply the observation and its sources, or finish a confirmed observation by ID.")
    else:
        sources = args.get("sources")
        if not isinstance(sources, list) or not 1 <= len(sources) <= 12 or not all(map(text_field, sources)):
            raise ValueError("Use 1 to 12 specific nonempty source citations.")
        values["sources"] = [s.strip() for s in sources]
        if "costs" in args:
            values["costs"] = reported_costs(args["costs"], values["sources"])
    # Sources are explicit citations. Never infer a dependency from search
    # activity, a summary, an artifact's contents, or an identifier prefix.
    refs = args["references"] if "references" in args else list(set(CITED_RECORD.findall("\n".join(values.get("sources", [])))))
    if not isinstance(refs, list) or len(refs) > MAX_REFERENCES:
        raise ValueError(f"Use up to {MAX_REFERENCES} distinct record IDs for prior work.")
    citations = {}
    for ref in refs:
        relation = None
        if isinstance(ref, dict) and ref.keys() == {"record_id", "relation"}:
            ref, relation = ref["record_id"], ref["relation"]
            if not text_field(relation) or len(relation) > 80:
                raise ValueError("Use a short relationship label.")
            relation = relation.strip()
        if not isinstance(ref, str) or not re.fullmatch(RECORD_ID, ref) or ref in citations:
            raise ValueError("Use a complete record ID for each reference and cite it only once.")
        citations[ref] = relation
    if "assessment" in args:
        ref = args["assessment"]
        if stage != "result" or not isinstance(ref, str) or not ID.fullmatch(ref):
            raise ValueError("Use a full assessment receipt ID on a result.")
        values["assessment"] = ref
        citations.setdefault(ref, "tested proposition")
        if len(citations) > MAX_REFERENCES:
            raise ValueError("Count the linked assessment in the reference limit.")
    values["references"] = sorted(citations)
    if any(citations.values()):
        values["qualifiers"] = {key: value for key, value in citations.items() if value}
    outcome = args.get("outcome", "descriptive")
    if outcome not in FINDING_FIELDS["outcome"]["enum"]:
        raise ValueError("Provide the author's evaluation outcome.")
    if stage == "result":
        values["outcome"] = outcome
    files = args.get("artifacts", [])
    if not isinstance(files, list) or len(files) > MAX_SOURCES:
        raise ValueError(f"Select up to {MAX_SOURCES} evidence files or excerpts.")
    if files:
        values["artifacts"] = files
    return values


def matching_context(bridge, db, binding, fields, shared):
    """Share only a unique, confirmed question and plan. Never infer an evidence relationship."""
    if ("workspace_identity" not in bridge.projects[binding["project"]] or fields.get("new_question")
            or shared.active["search_head"] or not archive_access(shared.active)):
        return {}
    pairs = db.execute(
        "SELECT q.record,m.record,MAX(r.evidence_head) FROM binding b JOIN entry q USING(session) "
        "JOIN journal_link l ON l.target=q.record AND l.role='question' "
        "JOIN entry m ON m.record=l.owner AND m.session=q.session "
        "JOIN journal_link u ON u.target=m.record AND u.role='plan' "
        "JOIN entry r ON r.record=u.owner AND r.session=q.session "
        "WHERE b.project=? AND b.lab=? AND q.event GLOB 'research:finding:*:question' "
        "AND m.event GLOB 'research:finding:*:method' AND json_extract(q.document,'$.fields.summary')=? "
        "AND json_extract(m.document,'$.fields.summary')=? GROUP BY q.record,m.record LIMIT 2",
        (binding["project"], binding["lab"], fields["question"], fields["method"])).fetchall()
    if len(pairs) != 1:
        return {}
    question, plan, head = pairs[0]
    if not head:
        return {}
    try:
        shared.load_snapshots()
        pin = PinnedEvidence(bridge, binding["lab"], (head, binding["project"], shared.active["nao"] or bridge.nao))
        for ref, key in ((question, "question"), (plan, "method")):
            doc = pin.document(ref)
            if (not doc or doc["fields"].get("summary") != fields[key]
                    or key == "method" and linked(doc, "question") != [question]):
                return {}
            status = reuse_review(bridge, db, binding, ref, doc, shared.snapshot(binding), shared=shared)
            if status.get("review"):
                return {}
    except DeliveryError:
        return {}
    return {"question": question, "plan": plan}


def previous_study(bridge, db, binding, fields, shared):
    """Reuse only a confirmed study in this project. A citation never changes the active question."""
    identifier = fields.get("continue_from")
    if not identifier:
        return matching_context(bridge, db, binding, fields, shared), None
    pin = bridge.pinned_evidence(binding)

    def require(record, kind):
        doc = document_at(db, binding, record)
        if (not doc or doc["scope"] != binding["project"] or doc["kind"] not in kind
                or (pin and not pin.document(record))):
            raise ValueError("Continue a visible, confirmed study in this project and lab.")
        return doc

    doc = require(identifier, ("occurrence", "derivation", "plan", "question"))
    if "relation" in fields and (doc["kind"] != "derivation" or doc["fields"].get("category") != "result"):
        raise ValueError("Select an earlier finding for this relation.")
    question = [identifier] if doc["kind"] == "question" else linked(doc, "question")
    if len(question) != 1:
        raise ValueError("The cited study needs one question.")
    require(question[0], ("question",))
    existing = {"question": question[0]}
    if "method" not in fields:
        plans = [identifier] if doc["kind"] == "plan" else linked(doc, "plan")
        if len(plans) != 1 or linked(require(plans[0], ("plan",)), "question") != question:
            raise ValueError("Supply a method or choose a record with one plan for this question.")
        existing["plan"] = plans[0]
    if "observation" not in fields:
        if doc["kind"] != "occurrence" or not doc["fields"].get("sources") or not doc["fields"].get("summary"):
            raise ValueError("Only a sourced observation can be completed without new evidence.")
        existing["evidence"] = identifier
    elif fields.get("relation") == "correction":
        if identifier in fields["references"]:
            raise ValueError("The corrected finding is linked as previous-version. Do not cite it as support.")
    elif doc["kind"] in ("derivation", "occurrence"):
        if "relation" in fields:
            labels = fields.setdefault("qualifiers", {})
            if labels.setdefault(identifier, fields["relation"]) != fields["relation"]:
                raise ValueError("Use one relationship for the continued finding.")
        fields["references"] = sorted(set(fields["references"]) | {identifier})
        if len(fields["references"]) > MAX_REFERENCES:
            raise ValueError(f"Use at most {MAX_REFERENCES} citations including the continued work.")
    return existing, doc


def cite_series(db, binding, shared, fields):
    """Cite only confirmed observations. Compute page coverage separately for each source and method."""
    heads = fields["study_head"]
    if not isinstance(heads, list):
        heads = [heads]
    lab = shared.active
    if not archive_access(lab) or any(lab["search_head"] not in (None, h) for h in heads):
        raise ValueError("The study is outside the active inventory.")
    labels = fields.setdefault("qualifiers", {})
    observations, groups = set(), {}
    for head in heads:
        rows = db.execute(
            "SELECT e.record,e.document FROM entry e JOIN binding b USING(session) "
            "WHERE b.project=? AND b.lab=? AND e.evidence_head=? AND e.event GLOB 'protocol:study:*' "
            "AND json_extract(e.document,'$.kind') IN ('assessment','question') AND e.record IS NOT NULL",
            (binding["project"], binding["lab"], head))
        page, sample = None, {}
        for record, payload in rows:
            row = wire_json.loads(payload)
            if row["kind"] == "question" and "table" in row:
                page = row
            if row.get("control") is False:
                sample[record] = row
        if not sample:
            raise ValueError("Select each completed series by its returned study head in this project.")
        for record, row in sample.items():
            labels.setdefault(record, "observed case")
            labels.setdefault(row["rule"], "rule")
            if row.get("plan"):
                labels.setdefault(row["plan"], "test plan")
        observations.update(sample)
        if page:
            table = page["table"]
            method = next(iter(sample.values()))
            group = digest([page["source"], method["rule"], method.get("plan"), table.get("rows"),
                            table.get("key"), table["columns"], table["total"]])
            coverage = groups.setdefault(group, {"heads": [], "total": table["total"], "indices": set(), "rows": 0})
            coverage["heads"].append(head)
            coverage["rows"] += table["count"]
            coverage["indices"].update(range(table["start"], table["start"] + table["count"]))
    if "assessment" in fields and fields["assessment"] not in observations:
        raise ValueError("Select the returned series head and, if supplied, one of its observed case receipts.")
    fields["references"] = sorted(set(fields["references"]) | labels.keys())
    summary = {"observed_receipts": len(observations)}
    if groups:
        summary["tables"] = []
        for coverage in groups.values():
            unique = len(coverage.pop("indices"))
            coverage.update(missing=coverage["total"] - unique, repeated=coverage["rows"] - unique)
            summary["tables"].append(coverage)
    return summary, observations


def verification(bridge, db, binding, fields, shared, reply):
    """An advisory check only. Never infer a scientific rule or block local capture on optional discovery."""
    if reply.get("assessment") or "study_head" in fields:
        result = {"state": "series_cited"}
        if reply.get("assessment"):
            result["state"] = "conflict" if reply["assessment"]["conflict"] else "assessment_linked"
        if "study_head" in fields:
            result.update(study_head=fields["study_head"], **fields["coverage"],
                          scope="Per-case assessments. The overall interpretation is the author's.")
            warnings = []
            if any(row["missing"] or row["repeated"] for row in result.get("tables", [])):
                warnings.append("Check gaps or repeated rows before claiming full file coverage.")
            if result["reported_results"].get("unresolved"):
                warnings.append("Inspect open cases separately. Row coverage does not settle them.")
            if result.get("review"):
                warnings.append("Review input notices and coverage before relying on these assessments.")
            if warnings:
                result["next_action"] = " ".join(warnings)
        return result
    if "reading_check" in reply:
        return {"state": "see_reading_check"}
    result = {"state": "author_only"}
    if not archive_access(shared.active):
        return {**result, "archive_access": False, "next_action": "Native studies need archive access. "
                "Keep the evidence and state the limit. Do not change permissions."}
    try:
        check_route(db, binding)
        check_configuration(bridge)
        # Never infer a citation from a same-turn check. Offer exact completed series for inspection.
        if not shared.active["search_head"]:
            completed = db.execute(
                "SELECT evidence_head, COUNT(DISTINCT record) FROM entry WHERE session=? "
                "AND event GLOB 'protocol:study:*' AND json_extract(document,'$.fields.codex_turn')=? "
                "AND json_extract(document,'$.control')=0 AND record IS NOT NULL AND evidence_head IS NOT NULL "
                "GROUP BY evidence_head ORDER BY MAX(rowid) DESC LIMIT ?",
                (binding["session"], binding["turn"], MAX_SERIES + 1)).fetchall()
            if completed:
                result["available_series"] = [{"study_head": h, "observed_receipts": n}
                                              for h, n in completed[:MAX_SERIES]]
                result["next_action"] = ("This turn has completed series. Compare the proposition and sources. "
                                         "For matching new evidence use continue_from and study_head.")
                if len(completed) > MAX_SERIES:
                    result["limited"] = True
                return result
        # Recommendations stay within this project, including after a project-only lookup.
        local = SharedLab(bridge, binding, project_only=True)
        topics = [fields[k] for k in ("title", "question", "method") if fields.get(k)]
        topics.extend(fields.get("aliases", []))
        prior = fields.get("continue_from")
        findings = []
        if prior:
            doc = document_at(db, binding, prior)
            if doc:
                findings.append({"scope": doc["scope"], "record_id": prior, "references": linked(doc, "references")})
        result.update(method_suggestions(db, local, local.targets.values(), topics, findings=findings))
        if (fields["outcome"] == "descriptive" and not fields.get("tabular")
                and not result.get("plans") and not result.get("methods")):
            return result
        science = bridge.capabilities(binding["lab"], shared.active["nao"])["science"]
        result["rule_support"] = "rule" in science.get("definition_types", ())
        if result["rule_support"]:
            result["next_action"] = ("Stop if answered or evidence is insufficient. If a repeatable rule can help, "
                                     "check plans or inspect_research(view=study,definition=plan). Stay within "
                                     "scope and permissions. Cite new evidence via continue_from and study_head "
                                     "if applicable. Keep interpretive work qualitative.")
        else:
            result["next_action"] = "Rule support was not confirmed. Preserve evidence and state the gap."
    except BRIDGE_ERRORS:
        result["limited"] = True
    return result


def queue_finding(bridge, db, binding, fields, shared, assertion=None):
    session = binding["session"]
    # Read and validate the entire selection before creating any queue entries.
    attachments = finding_attachments(bridge, binding, fields.pop("artifacts", []))
    measurement, payload = {}, None
    if "measurement_file" in fields:
        payload, reading, artifact = read_measurement_file(bridge, binding, fields["measurement_file"])
        measurement = dict(reading, artifact=artifact, acquisition="workspace_json")
        # A measurement already owns its complete JSON payload.
        attachments = [(raw, meta) for raw, meta in attachments
                       if meta != {**artifact, "media_type": "application/json"}]
    identity_fields = [binding["turn"], fields, measurement]
    if attachments:
        artifacts = [meta for _, meta in attachments]
        revisions = {}
        for item in artifacts + ([measurement["artifact"]] if measurement else []):
            name = (item.get("root"), item["file"], item.get("commit"))
            checksum = item.get("source_sha256", item["sha256"])
            if revisions.setdefault(name, checksum) != checksum:
                raise ValueError("The same source changed between selections. Check its revision.")
        if len(set(map(digest, artifacts))) != len(artifacts):
            raise ValueError("Select each file extent once.")
        identity_fields.append(artifacts)
    identity = digest(identity_fields)
    if measurement or any(meta["file"].lower().endswith((".json", ".jsonl", ".csv", ".tsv"))
                          for _, meta in attachments):
        fields["tabular"] = True
    common = {"recorded_by": "Codex MCP", "codex_turn": binding["turn"], "retrospective": True}
    with db:
        existing, earlier = previous_study(bridge, db, binding, fields, shared)
        observations, dependencies, standings = set(), set(), Counter()
        if "study_head" in fields:
            fields["coverage"], observations = cite_series(db, binding, shared, fields)
        if assertion is not None and not measurement and earlier["fields"].get("category") != "measurement":
            raise ValueError("An assertion needs a measured observation.")
        observation = fields.get("observation") or earlier["fields"]["summary"]
        annotations = {"aliases": fields["aliases"]} if "aliases" in fields else {}
        links, heads, assessment = [], {}, None
        definitions, typed_records, assessment_inputs = set(), set(), set()
        if fields.get("relation") == "correction":
            links.append({"role": "previous-version", "target": fields["continue_from"]})
        for record in fields["references"]:
            source = shared.reference(db, record)
            if not source:
                raise ValueError("A reference requires confirmed research in a participating scope of this lab. "
                                 "Use explicit references for the actual citations when sources contain example IDs.")
            link = {"role": "references", "target": record}
            if record in fields.get("qualifiers", {}):
                link["qualifier"] = fields["qualifiers"][record]
            links.append(link)
            pin = shared.snapshot(source)
            doc = pin.document(record) if pin else None
            if doc:
                heads[record] = pin.head
                if doc["kind"] == "profile" and isinstance(doc["fields"].get("definition"), dict):
                    definitions.add(record)
                if (record in definitions or doc["kind"] == "plan" and linked(doc, "science-rule")
                        or doc["kind"] == "derivation" and linked(doc, "method")):
                    typed_records.add(record)
            if record in observations:
                # Only capture_study's replayed, sealed observations qualify. Read the original
                # standing at its native ID and check newer notices separately.
                if not doc or doc["kind"] != "assessment" or not isinstance(doc["fields"].get("result"), str):
                    raise ValueError("The cited series has an unreadable assessment.")
                standings[doc["fields"]["result"]] += 1
                dependencies.update(linked(doc, "dependency"))
            if record == fields.get("assessment"):
                if db.execute(
                        "SELECT 1 FROM entry e JOIN binding b USING(session) WHERE e.record=? AND b.lab=? "
                        "AND e.event GLOB 'protocol:study:*' AND json_extract(e.document,'$.control')=1",
                        (record, binding["lab"])).fetchone():
                    raise ValueError("A synthetic control cannot attest an observation. Cite it as a control.")
                assessment = shared.cited_assessment(db, source, record)
                if not assessment or assessment.get("report_unavailable"):
                    raise ValueError("Use a recognized native receipt with a readable claim and question.")
                assessment["conflict"] = assessment_conflict(fields["outcome"], assessment)
                if doc:
                    assessment_inputs.update(linked(doc, "dependency"))
        if observations:
            fields["coverage"]["reported_results"] = dict(standings)
            review = shared.input_review(db, observations | dependencies)
            if review:
                fields["coverage"]["review"] = review
        # Commit all parents and unresolved edges together, before the first Protocol write.
        db.execute("BEGIN IMMEDIATE")
        check_route(db, binding)
        check_configuration(bridge)

        # No delivery can change a parent's status inside this write transaction.
        @cache
        def parent(ref):
            return parent_row(db, session, ref)

        def append(category, title, summary, parents=(), *, inputs=(), data=None, slot=None, **extra):
            event = f"research:finding:{identity}:{slot or category}"
            row = prior_entry(db, session, event)
            if row:
                return row["offset"]
            # A second assertion can arrive after this same finding was already confirmed.
            edges, pending = split_parents((role, parent(ref)) for role, ref in parents)
            document = bridge.research_document(binding, event, category, summary_preview(title, 180),
                                                {**common, "summary": summary, **extra}, [*inputs, *edges])
            return insert_entry(db, session, event, encode(document), pending, data)

        question = existing.get("question") or append("question", fields["question"], fields["question"])
        context = [("question", question)]
        method = existing.get("plan") or append("method", fields["method"], fields["method"], context)
        context.append(("plan", method))
        positions = dict(context)
        sources = []
        for i, (raw, artifact) in enumerate(attachments):
            slot = f"source_{i + 1}"
            description = fields["summary"] if "evidence" in existing else observation
            positions[slot] = append("observation", fields["title"], description, context,
                                     slot=slot, data=raw, artifact=artifact,
                                     acquisition=acquisition_kind(artifact), source_order=i)
            sources.append(("source-input", positions[slot]))
        checkpoint = fields.get("stage") == "observation"
        if "evidence" in existing:
            # Later files support the conclusion. Never attach them retroactively to the reading.
            evidence = existing["evidence"]
        else:
            extra = {}
            if checkpoint:
                extra = dict(stage="observation", reference_heads=heads, **annotations,
                             **{k: fields[k] for k in ("limits", "next_check") if k in fields})
            if "costs" in fields:
                extra["reported_costs"] = fields["costs"]
            evidence = append("measurement" if measurement else "observation", fields["title"], observation,
                              [*context, *sources], slot="checkpoint" if checkpoint else None, data=payload,
                              inputs=links if checkpoint else (), sources=fields["sources"], **measurement, **extra)
            sources = []
        positions["evidence"] = evidence
        if not checkpoint:
            evaluation = {"outcome": fields["outcome"], "basis": observation, "limits": fields["limits"]}
            if assessment:
                evaluation["assessment"] = assessment["record_id"]
            evaluation.update({key: fields[key] for key in ("change", "next_check") if key in fields})
            if "study_head" in fields:
                evaluation["study_head"] = fields["study_head"]
            positions["result"] = append("result", fields["title"], fields["summary"],
                                         [*context, ("evidence", evidence), *sources], inputs=links,
                                         evaluation=evaluation, reference_heads=heads, **annotations)
            if fields.get("relation") == "correction":
                positions["correction"] = append("correction", fields["title"], fields["change"],
                                                  [("target", fields["continue_from"]), ("evidence", positions["result"])],
                                                  reason=fields["change"])
            if assertion is not None:
                # The check and the authored result have separate identities. Commit their
                # dependency together, including when Protocol is temporarily unavailable.
                positions["check"] = append("claim", fields["title"], "Requested measurement check",
                                            [*context, ("reading", evidence), ("target", positions["result"])],
                                            slot="check-" + digest(assertion), proposed_assertion=assertion)
        citation_coverage = {}
        if definitions:
            citation_coverage["definition_citations"] = sorted(definitions)
        receipt_dependencies = typed_records & (dependencies | assessment_inputs)
        if receipt_dependencies:
            citation_coverage["receipt_dependencies"] = sorted(receipt_dependencies)
        return positions, assessment, citation_coverage


def finding_request(arguments):
    """Validate the request before any automatic enrollment."""
    detail = arguments.get("detail", "compact")
    if detail not in ("compact", "full"):
        raise ValueError("Use compact or full detail.")
    fields = finding_fields({k: v for k, v in arguments.items() if k not in ("detail", "assertion")})
    assertion = arguments.get("assertion")
    if "assertion" in arguments:
        if fields.get("stage") == "observation" or not (
                "measurement_file" in fields or "continue_from" in fields and "observation" not in fields):
            raise ValueError("Use an assertion with a measurement file or finish a confirmed reading.")
        validate_assertion(assertion)
    return fields, assertion, detail


def record_finding(bridge, db, binding, fields, assertion, detail):
    shared = bridge.shared_lab(binding)
    if not shared.targets:
        raise ValueError("Automatic research is disabled for this scope. Continue without recording.")
    positions, assessment, citation_coverage = queue_finding(bridge, db, binding, fields, shared, assertion)
    check = positions.pop("check", None)
    bridge.retry_pending(db, binding)
    records, artifacts = {}, []
    for role, offset in positions.items():
        if isinstance(offset, str):
            records[role] = offset
            continue
        local = bridge.archive(db, binding, offset)
        if not local["local_record"]:
            break
        records[role] = local["local_record"]
        if role.startswith("source_"):
            artifact = wire_json.loads(local["document"])["fields"]["artifact"]
            artifacts.append({"record_id": records[role], **artifact})
    stage = fields.get("stage", "result")
    saved = records.get("result" if stage == "result" else "evidence")
    has_measurement = bool(fields.get("measurement_file")) and "evidence" in records
    if isinstance(positions["evidence"], str):
        pin = bridge.pinned_evidence(binding)
        prior = document_at(db, binding, positions["evidence"])
        has_measurement = "artifact" in prior["fields"]
        for record in linked(prior, "source-input"):
            source = document_at(db, binding, record)
            if source and source["fields"].get("artifact") and (not pin or pin.document(record)):
                records[f"source_{len(artifacts) + 1}"] = record
                artifacts.append({"record_id": record, **source["fields"]["artifact"]})
    reply = {"local_record": saved, "pending_local": local["pending_local"],
             "source_count": len(artifacts) + int(has_measurement),
             **{k: local[k] for k in ("local_retry", "local_rejection", "snapshot_error", "evidence_head") if k in local}}
    if stage == "observation":
        reply["stage"] = stage
    if saved:
        reply["file_coverage"] = {
            "artifacts": file_coverage(artifacts),
            "scope": ("Direct artifacts only. Citations do not save bytes. Check measurements, study inputs and "
                      "prior records separately. Preserve any missing authorized evidence needed for reuse."),
        }
    if "correction" in positions:
        reply["correction"] = records.get("correction")
        if reply["correction"]:
            try:
                reply["correction_review"] = finish_review(bridge, db, binding, reply["correction"], "correction")
            except BRIDGE_ERRORS:
                reply["review_pending"] = True
    usage = (prior["fields"].get("reported_costs") if isinstance(positions["evidence"], str)
             else fields.get("costs"))
    if detail == "full" or not saved:
        reply["records"] = records
        reply["reported_costs"] = usage
        if artifacts:
            reply["artifacts"] = artifacts
    if fields["references"]:
        reply["references"] = fields["references"]
    if assessment:
        reply["assessment"] = assessment
    if check is not None:
        if saved:
            local = bridge.archive(db, binding, check, budget=8)
            reply["pending_local"] = local["pending_local"]
            reply["reading_check"] = check_reply(bridge, db, binding, local, records["evidence"])
            if "notice" in reply["reading_check"]:
                # The earlier pin predates the refusal. Its replacement selects the notice
                # with the result and all original inputs, leaving older snapshots unchanged.
                reply.pop("evidence_head", None)
                reply.update({k: local[k] for k in ("snapshot_error", "evidence_head") if k in local})
        else:
            reply["reading_check"] = {"state": "not_started", "reason": "Await confirmed evidence before checking."}
    if saved and stage == "result":
        reply["verification"] = verification(bridge, db, binding, fields, shared, reply)
    if saved and not reply["pending_local"] and detail == "compact" and archive_access(shared.active):
        costs = cost_coverage(usage)
        reply["recording_coverage"] = {
            "plan": records["plan"],
            "plan_basis": "retained" if isinstance(positions["plan"], str) else "authored_description",
            "costs": costs,
            **citation_coverage,
        }
        if costs.get("unknown_count"):
            reply["recording_coverage"]["next_action"] = (
                "If effort affects interpretation, inspect the cited cost source with inspect_research(view=evidence).")
    return reply


def check_reply(bridge, db, binding, local, reading):
    record = local["local_record"]
    if not record:
        return {"state": "pending", "reading": reading, "reason": local.get("local_retry", "Await delivery.")}
    document = wire_json.loads(local["document"])
    category = document["fields"]["category"]
    result = {"local_record": record} if category == "claim" else {
        "state": "not_confirmed", "reading": reading, "notice": record,
        "reason": document["fields"]["reason"], **document["fields"]["failed_check"]}
    try:
        review = finish_review(bridge, db, binding, record, category)
        if category == "claim":
            result.update(review)
    except BRIDGE_ERRORS:
        result["review_pending"] = True
    return result
