"""Bind local names to Protocol IDs. All scientific semantics and verdicts belong to Protocol."""

import json
from graphlib import TopologicalSorter
from pathlib import Path

import wire_json
from acquisition import finding_artifact
from evidence import ID, METHOD_LINKS
from experiment_plan import FORMAT, bind_plan, expand_rule, named_inputs, plan_records, read_plan, run_template
from finding import MAX_REFERENCES
from journal import next_offset
from pinned_evidence import PinnedEvidence, notice_review
from protocol_capture import archive_access, enqueue_native, require_protocol
from protocol_cli import DeliveryError, ProtocolError
from protocol_tools import SESSION_LIMIT, identifier, label, number, object_value, sequence, validate
from routing import SharedLab, project_only
from study_inputs import table_cases

EXAMPLE = Path(__file__).parent / "skills/naome-lab-research/references/study.json"
MAX_NODES = 48
CONTROL_SOURCE = "control_source"
RECEIPT_GUIDE = "For an assessment use inspect_research(view='record') with its head and record_id."


def operations(protocol):
    """Keep the call signatures in sync with the installed specification."""
    spec = protocol.inspect("specification", {"definition": "Op"})
    signatures = set()
    for row in spec["schema"].get("oneOf", []):
        fields = row.get("properties", {})
        name = fields.get("op", {}).get("const")
        if name:
            args = [v for v in row.get("required", []) if v != "op"]
            if "test" not in args:
                signatures.add(f"{name}({','.join(args)})")
    return sorted(signatures)


def study_checks(protocol, pin, record):
    """Expose historical results from the same submission, without assigning validity to any definition."""
    rows = protocol.db.execute(
        "SELECT DISTINCT r.record FROM entry r JOIN binding b USING(session) "
        "JOIN entry p ON p.session=r.session AND p.evidence_head=r.evidence_head "
        "WHERE b.project=? AND b.lab=? AND r.evidence_head=? AND p.record=? "
        "AND p.event GLOB 'protocol:study:*' AND r.event GLOB 'protocol:study:*' "
        "AND json_extract(r.document,'$.kind')='assessment' LIMIT ?",
        (pin.scope, pin.lab, pin.head, record, SESSION_LIMIT)).fetchall()
    return [report for row in rows if (report := pin.cited_assessment(row[0]))]


def plan_example(protocol, *, categories=False):
    """A complete two-call plan. No outcomes, definitions or permissions are written by this view."""
    if not archive_access(protocol.lab):
        return {"archive_access": False, "step_fields": [],
                "next_action": ("Native plans and assessments are unavailable here. Skip study calls. "
                                "Check the data locally and use record_finding with method, sources, artifacts "
                                "and limits. Do not change permissions.")}
    if categories:
        return {
            "archive_access": True,
            "example": json.loads(EXAMPLE.with_name("categories.json").read_text(encoding="utf-8")),
            "how": ("Adapt the datatypes and evaluator cases to the actual labels. Link each call to its evaluator "
                    "by zero-based step index. requires keeps failed prerequisites open. The final Boolean decides "
                    "only when prerequisites hold. Declare actual outcome access. Save before reading outcomes."),
            "run": ("Use the returned run after checking the policy. Supply the original files. For an output with "
                    "columns sample,signal,session use test.table={key:'sample'}. Table strings become constructors. "
                    "In manual cases and separate controls use arrays, e.g. {signal:['absent'],session:['pending']}. "
                    "Check open tasks and cite the observed series with study_head.")}
    plan = {"subject": "Pulse width over three ticks", "responsible": "Local timing group",
            "rule": {"unit": "ticks", "parameters": ["start", "end"],
                     "steps": [{"op": "greater", "left": 0, "right": 1}, {"op": "not", "input": 2},
                               {"op": "subtract", "left": 1, "right": 0}, {"op": "constant", "value": [3, 1]},
                               {"op": "greater", "left": 4, "right": 5}],
                     "requires": [3]},
            "plan": {"question": "Did the pulse exceed three ticks on a nondecreasing clock?",
                     "predicate": "long-pulse", "budget": 4096,
                     "design": {"approach": "Compare elapsed time to the supplied threshold.",
                                "scope": "One pulse on a nondecreasing clock.",
                                "criterion": "End minus start strictly exceeds three ticks.",
                                "outcome_access": "unknown"}}}
    return {
        "archive_access": True,
        "step_fields": operations(protocol),
        "example": {"category": "study", "study": plan},
        "how": ("Adapt the rule before measuring. Read the protocol first and defer opening outcomes if possible. "
                "In optional plan.design use outcome_access unseen, seen, unknown or not_applicable. "
                "One unit for inputs and ordinary constants. Parameters supply input "
                "steps 0,1,... in order. Append native steps. Use reduced fractions for constant values. "
                "Use requires for validity. The final step decides. Add study.files for the script or protocol. "
                "For categorical labels use view=study,definition=categories for a complete typed plan. "
                "For mixed units use definitions and plan.inputs as in the series example. Link prior plans with "
                "plan.revises or plan.compares and evidence with plan.motivated_by, using full IDs. "
                "Planning grants no authority."),
        "ratios": ("Set scale on multiply and divide to unit or scalar for the result. For 60% of input 0, "
                   "with two parameters, append {op:'constant',value:[3,5],scale:'scalar'} then "
                   "{op:'multiply',left:0,right:2,scale:'unit'}. Require positive denominators and valid counts."),
        "run": ("Use the returned run as study in another capture_research(category=study). Check policy before "
                "running. Name authorized files, e.g. {raw:'output.csv',producer:'measure.py'}. No script is executed. "
                "Use test.table={} for matching columns or supply key, columns mapping each parameter to a column, "
                "rows for a named JSON array, start (zero based) and count. CSV, TSV, JSON, JSONL. "
                "Opt into fractions=true only if slash-separated unit cells like 25/3 are exact ratios. "
                "Alternatively replace table with cases. Use separate controls. Up to eight cases including controls."),
        "table": {"key": "sample", "columns": {"start": "lo", "end": "hi"}},
        "controls": {"backwards": {"start": [4, 1], "end": [1, 1]}},
        "finish": ("Check coverage, open_tasks, notices and matches. Pass study_head to record_finding. "
                   "For multiple pages or runs pass a list of their heads in study_head. "
                   "Add assessment only for one observed receipt testing the same proposition. "
                   "The plan records what was declared. Its timing relative to the data must be checked separately.")}


def method_options(protocol, *, checker):
    """Describe available native operations without opening outcomes or granting authority."""
    guide = {
        "archive_access": archive_access(protocol.lab),
        "authored": ("Use record_finding with method, limits, next_check and named references for free-form "
                     "and qualitative work. A structured decision is optional. Reconsider earlier choices as "
                     "evidence or criteria change."),
    }
    if not guide["archive_access"]:
        return {**guide, "unavailable": "This lab does not authorize native studies. Keep the existing settings."}
    runtime = protocol.runtime
    science = runtime["science"]
    available = science.get("checker", {}).get("admission") == "admit-checker"
    if checker:
        if not available:
            return {**guide, "unavailable": "This Protocol cannot admit custom checkers. Use its supported methods."}
        return {**guide, "example": json.loads(EXAMPLE.with_name("checker.json").read_text(encoding="utf-8")),
                "how": ("Synthetic example with three marks in tally.txt. Adapt the witness, file, origin, methods "
                        "and optional policy choices before use. The primary reading and paired interpretation "
                        "can disagree. The checker returns a typed contribution without a separate vote. "
                        "Inspect judgment, interpretations and open_tasks. A matching replay cannot decide "
                        "which convention applies. Only authorize the definitions and checkers you have reviewed.")}
    guide.update(
        protocol=runtime["version"], definition_types=science.get("definition_types", []),
        checker=("See view=study,definition=checker for a contribution with competing interpretations."
                 if available else "Custom checker admission unavailable."),
        generate=("propose_research needs an admitted generator, policy, head and ProposalRequest. "
                  "Supply question, generator, limit, budget and optional named inputs. Check the generation "
                  "and costs before choosing or rejecting a plan. Never grant execution implicitly."
                  if science.get("generate", {}).get("command") == "propose" else "Native generator unavailable."),
        investigate=("Use investigate_research with head, policy and a ResearchStep. The steps are alternatives. "
                     "Choose or strategize, observe separately, check, revise, adapt, compute or test a consequence. "
                     "Consider, apply and reverse have distinct evidence requirements. Revisit at a new head. "
                     "Inspect open states and notices. ResearchTrace conveys neither execution nor standing."),
        compare={"rules": science.get("comparison_rules", []),
                 "use": ("compare_research takes rule, head, policy, controller_key and a request with plan, "
                         "sealed_head, observation and signature. A defined-study needs a protected design and "
                         "trusted controller. An evidence-comparison needs a trusted witness and named inputs. "
                         "It does not establish a controlled trial. Never substitute one rule for the other.")},
        review=("review_research checks a ReviewRequest. Inspect each row, including rejection. "
                "Use horizon, policy and cases with receipt. Add actual commitment.cutoff, bindings, concealed_roles, "
                "origin, inputs, group and independent_roles as warranted. Omitting commitment supplies no cutoff."),
        schemas="Inspect each installed request schema via inspect_research(view=specification,definition=...).")
    return guide


def inspect_study(protocol, args):
    local = project_only(args)
    args.pop("project_only", None)
    if "head" not in args and "record_id" not in args:
        validate(args, optional=("definition",))
        if args.get("definition") in ("methods", "checker"):
            return method_options(protocol, checker=args["definition"] == "checker")
        if args.get("definition") in ("plan", "categories"):
            return plan_example(protocol, categories=args["definition"] == "categories")
        example = json.loads(EXAMPLE.read_text(encoding="utf-8"))
        if args.get("definition", "series") == "series":
            study = example["study"]
            for name in ("assess", "compute", "records"):
                del study[name]
            study.update(subject="Pulse timing", test=json.loads(EXAMPLE.with_name("series.json").read_text()))
        elif args["definition"] != "records":
            raise ValueError("Use definition plan, categories, series (default), records, methods or checker.")
        return {
            "archive_access": archive_access(protocol.lab),
            "step_fields": operations(protocol) if archive_access(protocol.lab) else [],
            "how": ("Adapt this capture_research call. Link [role, name or ID, optional qualifier]. "
                    "Use reduced [numerator,positive denominator] or a constructor like ['stable'] per input. "
                    "For structures pass field objects. Only test.cases come from test.source. Put any invented "
                    "checks in test.controls so they get a separate source. Omit controls when unnecessary. "
                    "Adapt requires to your prerequisites. Here step 5 checks that the clock did not go backwards. "
                    "A reversed interval stays open. "
                    "For reuse inspect this view with head and record_id, then supply use instead of definitions. "
                    "For explicit records use definition=records. In compute use a name or "
                    "{record_id:'value',unit:'unit_name'} with a defined unit."),
            "limits": ("This seals only the study and its inputs. Omit policy and checks to save "
                       "definitions only. For checks supply an existing policy ID or an authorized receiver and "
                       "explicit definitions for this evaluation. Use policy.permissions only for explicitly selected "
                       "arguments, checkers, judgment, synthesis and interpretations. No signing or machine grants. "
                       "Assessment verifies the encoded proposition, not the transcription or the method's validity. "
                       "Check complete, matches, coverage, notices and open tasks. In record_finding use assessment "
                       "for the same proposition, references for multiple claims."),
            "categories": ("Use view=study,definition=categories for a complete plan with datatype constructors, "
                           "Boolean evaluators, call steps and requires for unavailable observations."),
            "example": example,
        }
    if "record_id" in args and "head" not in args:
        raise ValueError("Supply the plan or definition ID with the head from its science candidate or study result. "
                         "For a finding use view=method.")
    validate(args, ("record_id", "head"))
    runtime = require_protocol(protocol.bridge, protocol.lab)
    scope = runtime["science"]["scope"]
    head, requested = identifier(args["head"]), identifier(args["record_id"])
    if protocol.lab["search_head"] not in (None, head):
        raise ValueError("Select the approved study inventory.")
    shared = SharedLab(protocol.bridge, protocol.binding, head=head, project_only=local)
    db = protocol.db
    saved = read_plan(db, shared, requested)
    root = saved["use"][saved["plan"]["rule"]] if saved else requested
    if local and (not shared.targets or not shared.put_receipt(db, protocol.binding, root)):
        raise ValueError("This project has no receipt for the selected definition. " + RECEIPT_GUIDE)
    view = PinnedEvidence(protocol.bridge, protocol.directory, (head, scope, protocol.lab["nao"]))
    # A rule may have no constants and therefore no links to the units used by its plan.
    # Inspect the complete declared inventory, including units and typed inputs.
    aliases = {record: name for name, record in saved["use"].items()} if saved else {}
    pending, seen, definitions, use = [*aliases, root], set(), {}, {}
    while pending and len(seen) < MAX_NODES:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        if local and not shared.put_receipt(db, protocol.binding, current):
            view.retry = True
            continue
        doc = view.document(current)
        if not doc or doc["kind"] != "profile" or not isinstance(doc["fields"].get("definition"), dict):
            if current == root:
                raise ValueError("Select a readable plan or scientific definition at this head. " + RECEIPT_GUIDE)
            if current in aliases:
                view.retry = True
            continue
        name = aliases.get(current)
        if not name:
            i = len(use)
            while f"d{i}" in use or f"d{i}" in aliases.values():
                i += 1
            name = f"d{i}"
        use[name] = current
        definitions[name] = {"title": doc["subject"], "fields": doc["fields"], "inputs": doc["inputs"]}
        pending.extend(e["target"] for e in doc["inputs"] if e["target"].startswith("1:0:"))
    if saved:
        seen.update([requested, *saved["files"].values(), *saved.get("lineage", {}).values()])
    pins = [pin for target, pin in shared.input_pins(db, seen)]
    if not pins:
        pins = [PinnedEvidence(protocol.bridge, protocol.directory,
                               (head, protocol.binding["project"], protocol.lab["nao"]))]
    for pin in pins:
        pin.deadline = view.deadline
    review = notice_review([view, *pins], seen, visible=shared.notice_filter(db)) or {}
    checks = [row for pin in pins for row in study_checks(protocol, pin, root)]
    limited = bool(pending or view.retry or any(p.retry for p in pins) or review.get("limited_coverage")
                   or saved and saved.get("lineage_limited"))
    names = {ref: name for name, ref in use.items()}
    for spec in definitions.values():
        spec["inputs"] = [[e["role"], names.get(e["target"], e["target"])] +
                          ([e["qualifier"]] if e.get("qualifier") else []) for e in spec["inputs"]]
    result = {"head": head, "use": use, "definitions": definitions, "limited": limited or len(checks) > SESSION_LIMIT,
            "target_scope": protocol.binding["project"], "notices": review.get("notices", []),
            "same_study_assessments": checks[:SESSION_LIMIT], "advisory": True,
            "how": ("Linked definitions are expanded here. Check the domain against target_scope. "
                    "For authorized reuse pass use unchanged and "
                    "bind test.inputs by parameter as ['unit',name] or ['type',name] even for datatypes. "
                    "Check which prerequisites the rule enforces. Titles alone cannot restrict inputs. "
                    "Review the original evidence before adopting a method in a different domain.")}
    if saved:
        # A revision can reuse exact bindings. Never copy claims about access to
        # outcomes, authority, or which observations belong to the new design.
        revision = {"subject": saved["subject"], "use": saved["use"],
                    "plan": {**saved["plan"], "revises": requested}}
        result.update(saved, revision=revision,
                      how="Check the plan, sources, notices and definitions. To revise, adapt revision as study. "
                      "Update the question, rule, files and plan.design including actual outcome access. "
                      "To apply, adapt run.files and the authorized policy. Use table.key for the row label, "
                      "columns for parameter-to-column names, rows for a JSON array, start and count to page. "
                      "Use table.fractions=true only for exact unit ratios like 25/3. "
                      "Replace table with cases for explicit observations. Keep controls separate.")
        if use != saved["use"]:
            result["definition_ids"] = use
    return result


def series(study, files):
    """Translate the same explicit rule and named input links for each case. Never select or run a rule here."""
    validate(study, ("subject", "test", "policy"), ("responsible", "files", "use", "definitions"))
    test = object_value(study["test"])
    validate(test, ("question", "predicate", "rule", "inputs", "source", "budget"),
             ("controls", "cases", "table", "plan"))
    inputs = named_inputs(test["inputs"])
    if ("cases" in test) == ("table" in test):
        raise ValueError("Provide either cases or table for one source.")
    controls = object_value(test.get("controls", {}))
    # One question per series, then a claim, argument and one occurrence per input for each case.
    fixed = 1 + len(files) + bool(controls) + sum(len(object_value(study.get(k, {}))) for k in ("use", "definitions"))
    capacity = min(SESSION_LIMIT, (MAX_NODES - fixed) // (2 + len(inputs))) - len(controls)
    if capacity < 1:
        raise ValueError("The study has no room for an observation. Reduce the number of inputs or controls.")
    if "table" in test:
        cases, selection = table_cases(test, files, capacity)
    else:
        cases, selection = object_value(test["cases"]), None
    if not cases or len(cases) > capacity:
        raise ValueError(f"Supply one to {capacity} observations for this study and its controls.")
    if controls and (cases.keys() & controls.keys() or test["source"] == CONTROL_SOURCE):
        raise ValueError("Keep observations and synthetic controls distinct. Reserve control_source for controls.")
    title = label(test["question"])
    context = [["source-input", key, key] for key in files if key != test["source"]]
    if "plan" in test:
        context.append(["plan", "plan"])
    fields = {"title": title}
    if selection:
        fields["table"] = selection
    records = {"question": {"kind": "question", "fields": fields, "inputs": context}}
    checks = []
    for i, (name, sample) in enumerate({**cases, **controls}.items()):
        if object_value(sample).keys() != inputs.keys():
            raise ValueError("Provide the same named inputs for each case. Exclude missing data explicitly.")
        source = CONTROL_SOURCE if name in controls else test["source"]
        prefix = "synthetic control / " if name in controls else ""
        subject = f"{label(study['subject'])} / {prefix}{label(name)}"
        claim, argument = f"claim{i}", f"argument{i}"
        rule = ["science-rule", test["rule"]]
        records[claim] = {"kind": "claim", "subject": subject, "fields": {"predicate": label(test["predicate"])},
                          "inputs": [["question", "question"], rule]}
        links = [["claim", claim], rule]
        for j, (role, spec) in enumerate(inputs.items()):
            key = f"reading{i}_{j}"
            value = sample[role]
            records[key] = {"kind": "occurrence", "subject": subject,
                            "fields": value if isinstance(value, dict) else {"value": value},
                            "inputs": [spec, ["source-input", source]]}
            links.append(["input", key, label(role)])
        records[argument] = {"kind": "argument", "subject": subject,
                             "fields": {"method": "defined-rule"}, "inputs": links}
        checks.append({"target": claim, "arguments": [argument], "budget": test["budget"]})
    request = {**{k: v for k, v in study.items() if k != "test"}, "records": records, "assess": checks}
    return request, [*cases, *controls], controls


def policy_request(policy, resolve):
    """Resolve local names only for explicit scientific choices. Never infer any grants."""
    validate(policy, ("receiver", "definitions"), ("permissions",))
    definitions = [resolve(v) for v in sequence(policy["definitions"])]
    roles = object_value(policy.get("permissions", {}))
    validate(roles, optional=("arguments", "checkers", "judgment", "synthesis", "interpretations"))
    permissions = {k: resolve(roles[k]) for k in ("judgment", "synthesis") if k in roles}
    for k in ("checkers", "arguments"):
        if k in roles:
            permissions[k] = [resolve(v) for v in sequence(roles[k])]
    if "interpretations" in roles:
        readings = []
        for pair in sequence(roles["interpretations"]):
            if len(sequence(pair)) != 2:
                raise ValueError("Name each interpretation with [name, definition].")
            readings.append([label(pair[0]), resolve(pair[1])])
        permissions["interpretations"] = readings
    if not set(permissions.get("checkers", [])) <= set(definitions):
        raise ValueError("List each permitted checker in both definitions and permissions.checkers.")
    return {"receiver": label(policy["receiver"]), "definitions": definitions, "permissions": permissions}


def assessment_request(query, resolve):
    validate(object_value(query), ("target", "arguments", "budget"),
             ("byte_limit", "previous_receipts", "required_notices", "current_at"))
    result = {**query, "target": resolve(query["target"])}
    for field in ("arguments", "previous_receipts", "required_notices"):
        if field in query:
            result[field] = [resolve(v) for v in sequence(query[field])]
    for field in ("budget", "byte_limit", "current_at"):
        if field in query:
            number(query[field])
    return result


def study_nodes(study, *, controls=False):
    """Validate the entire reference graph before the first write. JSON member order is immaterial."""
    validate(study, ("subject",), ("responsible", "files", "use", "definitions", "records", "policy",
                                   "compute", "assess"))
    subject = label(study["subject"])
    names = [name for key in ("files", "use", "definitions", "records")
             for name in object_value(study.get(key, {}))]
    if controls:
        names.append(CONTROL_SOURCE)
    if (len(names) != len(set(names)) or len(names) > MAX_NODES
            or any(not label(n) or len(n) > 120 or ID.fullmatch(n) for n in names)):
        raise ValueError(f"Use up to {MAX_NODES} distinct local names, separate from full IDs.")
    for ref in study.get("use", {}).values():
        identifier(ref)
    if study.get("definitions"):
        label(study.get("responsible"))

    def reference(ref):
        if not isinstance(ref, str) or ref not in names and not ID.fullmatch(ref):
            raise ValueError(f"Unknown study input {str(ref)[:120]}. Supply its name or full ID.")
        return ref

    graph = TopologicalSorter()
    nodes = {}
    for key in ("definitions", "records"):
        for name, spec in study.get(key, {}).items():
            object_value(spec)
            if key == "definitions":
                validate(spec, ("title", "definition"), ("version", "domain", "inputs"))
                label(spec["title"])
                label(object_value(spec["definition"]).get("type"))
                for field in ("version", "domain"):
                    if field in spec:
                        label(spec[field])
            else:
                validate(spec, ("kind", "fields"), ("subject", "inputs"))
                label(spec["kind"])
                label(spec.get("subject", subject))
                object_value(spec["fields"])
            nodes[name] = spec
            graph.add(name)
            for edge in sequence(spec.get("inputs", [])):
                if len(sequence(edge)) not in (2, 3) or len(edge) == 3 and not isinstance(edge[2], str):
                    raise ValueError("Use [role, target] or [role, target, qualifier] for each input.")
                label(edge[0])
                graph.add(name, reference(edge[1]))
    checks, values = (sequence(study.get(k, [])) for k in ("assess", "compute"))
    if not nodes and not (checks or values) or len(checks) + len(values) > SESSION_LIMIT:
        raise ValueError(f"Submit a definition, record or check. Use up to {SESSION_LIMIT} checks per study.")
    if checks or values or "policy" in study:
        policy = study.get("policy")
        if isinstance(policy, dict):
            policy_request(policy, reference)
        elif not policy:
            raise ValueError("Checks need an existing policy ID or an authorized receiver and explicit definitions.")
        else:
            identifier(policy)
    computations = []
    for item in values:
        if isinstance(item, dict):
            validate(item, ("record_id", "unit"))
            computations.append({key: reference(item[key]) for key in ("record_id", "unit")})
        else:
            computations.append({"record_id": reference(item)})
    for query in checks:
        assessment_request(query, reference)
    return [(name, nodes[name]) for name in graph.static_order() if name in nodes], computations


def study_receipts(protocol, head, records):
    """Keep pointers to the selected inventory. The archive owns all scientific content."""
    binding, db = protocol.binding, protocol.db
    with db:
        db.execute("BEGIN IMMEDIATE")
        protocol.recheck()
        session = binding["session"]
        offset = next_offset(db, session)
        for i, (record, identity) in enumerate(records.items()):
            event = f"protocol:study:{head}:{record}"
            envelope = {"fields": {"operation": "study", "codex_turn": binding["turn"]},
                        **identity, "inputs": [], "journal_only": True}
            db.execute("INSERT OR IGNORE INTO entry(session,offset,event,document,record,evidence_head) "
                       "VALUES(?,?,?,?,?,?)", (session, offset + i, event, wire_json.dumps(envelope), record, head))


def capture_study(protocol, study, *, full=False):
    """Run explicit, bounded native operations. On interruption preserve each confirmed ID."""
    bridge, binding = protocol.bridge, protocol.binding
    label(study.get("subject"))
    if "rule" in study:
        study = expand_rule(study)
    planning = "plan" in study
    if planning:
        study = plan_records(protocol, study)
    cases, controls = [], {}
    files = {name: finding_artifact(bridge, binding, spec)
             for name, spec in object_value(study.get("files", {})).items()}
    if "test" in study and "plan" in object_value(study["test"]):
        study = bind_plan(protocol, study)
    test = study.get("test")
    if "test" in study:
        study, cases, controls = series(study, files)
    nodes, computations = study_nodes(study, controls=bool(controls))
    science = protocol.runtime["science"]
    policy = study.get("policy")
    if (isinstance(policy, dict) and policy.get("permissions", {}).get("checkers")
            and science.get("checker", {}).get("admission") != "admit-checker"):
        raise DeliveryError("This Protocol cannot admit custom checkers. Preserve the evidence without that grant.")
    types = science.get("definition_types")
    if types:
        for name, spec in study.get("definitions", {}).items():
            if spec["definition"]["type"] not in types:
                raise ValueError(f"{name} needs a definition type supported by this Protocol. Choose from {types}. "
                                 "Use document for opaque records.")
    ids = dict(study.get("use", {}))
    result = {"complete": False, "inventory": "selected", "ids": ids, "files": {}, "assessments": [], "computations": []}
    scope = science["scope"]
    project = binding["project"]

    def deposit(operation, payload):
        receipt = enqueue_native(protocol, operation, payload)
        if not receipt["local_record"]:
            result["pending_local"] = receipt["pending_local"]
            raise DeliveryError(receipt.get("local_retry") or "Await delivery before continuing the study.")
        return identifier(receipt["local_record"])

    def seal(roots):
        return identifier(protocol.capture("snapshot", {"source": "Local study", "roots": sorted(set(roots)),
                                                        "max_bytes": 8 * 1024 * 1024, "max_steps": 16384})["head"])

    def resolve(name):
        return ids[name] if name in ids else identifier(name)

    try:
        # Each submission and acknowledgement commits separately, without holding a lock across CLI calls.
        # Attach exact bytes, without adding host metadata to the native record identity.
        for name, (payload, artifact) in files.items():
            result["step"] = name
            ids[name] = deposit("blob", payload)
            result["files"][name] = artifact
        if controls:
            result["step"] = CONTROL_SOURCE
            payload = wire_json.dumps({"synthetic_controls": controls}, sort_keys=True).encode()
            ids[CONTROL_SOURCE] = deposit("blob", payload)
        owner = None
        for name, spec in nodes:
            result["step"] = name
            links = [{"role": edge[0], "target": resolve(edge[1]), "qualifier": edge[2] if len(edge) == 3 else ""}
                     for edge in spec.get("inputs", [])]
            if "definition" in spec:
                if not owner:
                    owner = deposit("blob", study["responsible"].encode())
                definition = spec["definition"]
                source = deposit("blob", wire_json.dumps(definition, sort_keys=True).encode())
                links.extend([{"role": "source-input", "target": source}, {"role": "responsible", "target": owner}])
                doc = {"kind": "profile", "subject": spec["title"], "scope": scope, "inputs": links,
                       "fields": {"domain": spec.get("domain", project), "version": spec.get("version", "1"),
                                  "definition": definition}}
            else:
                doc = {"kind": spec["kind"], "subject": spec.get("subject", study["subject"]), "scope": project,
                       "inputs": links, "fields": spec["fields"]}
            ids[name] = deposit("put", wire_json.dumps(doc, sort_keys=True).encode())

        if isinstance(policy, dict):
            result["step"] = "policy"
            policy = protocol.capture("policy", policy_request(policy, resolve))["policy"]
        if policy:
            result["policy"] = identifier(policy)
        result["step"] = "snapshot"
        registered = {ids[name]: ({"kind": "profile", "subject": spec["title"],
                                   "definition_type": spec["definition"]["type"]} if "definition" in spec
                                  else {"kind": spec["kind"]}) for name, spec in nodes}
        if planning:
            registered[ids["plan"]].update(subject=study["subject"], format=FORMAT)
        for name, spec in nodes:
            for edge in spec.get("inputs", []):
                if (("definition" in spec and edge[0] == "previous-version") or
                        (planning and name == "plan" and edge[0] == "references" and edge[2:] == [METHOD_LINKS["revises"]])):
                    registered[ids[name]].setdefault("predecessors", []).append(resolve(edge[1]))
        computations = [{key: resolve(ref) for key, ref in item.items()} for item in computations]
        compute_roots = {record for item in computations for record in item.values()}
        roots = [*registered, *compute_roots]
        requests = [assessment_request(q, resolve) for q in study.get("assess", [])]
        for request in requests:
            roots.extend([request["target"], *request["arguments"], *request.get("previous_receipts", ()),
                          *request.get("required_notices", ())])
        if policy:
            roots.append(policy)
        head = result["head"] = seal(roots)
        dependencies = set(ids.values()) | compute_roots
        for index, query in enumerate(requests):
            result["step"] = "assess"
            request = {**query, "policy": policy}
            report = protocol.assess("assess", {"head": head, "request": request})
            receipt = report["receipt"]
            dependencies.update(receipt["dependencies"])
            row = {"target": request["target"], "receipt": identifier(report["id"]), "head": head,
                   "coverage_reasons": report["coverage_reasons"],
                   **{k: receipt[k] for k in ("result", "open_tasks", "visible_notices", "applicable_notices",
                                              "horizon_complete", "judgment", "synthesis", "interpretations") if k in receipt}}
            if cases:
                row["case"] = cases[index]
                if cases[index] in controls:
                    row["synthetic_control"] = True
            result["assessments"].append(row)
            result["step"] = "replay"
            replay = protocol.assess("replay", {"record_id": row["receipt"]})
            row["matches"] = replay["matches"] is True and replay["replayed"] == receipt
            if not row["matches"]:
                raise DeliveryError("The saved assessment did not replay exactly.")
        if result["assessments"]:
            result["step"] = "seal receipts"
            if cases:
                # The question is part of the sealed inventory. This receipt only indexes the selected table.
                selector = study["records"]["question"]["fields"].get("table")
                if selector:
                    registered[ids["question"]].update(table=selector, source=ids[test["source"]])
            receipts = {item["receipt"]: {"kind": "assessment", **(
                {"control": item.get("synthetic_control", False), "rule": resolve(test["rule"]),
                 "plan": test.get("plan")} if cases else {})} for item in result["assessments"]}
            for item in result["assessments"]:
                if any(task.get("key", {}).get("code") == "invalid_science_definition"
                       for task in item.get("open_tasks", [])):
                    receipts[item["receipt"]]["definition_issue"] = True
            result["head"] = seal([*roots, *receipts])
            registered.update(receipts)
        study_receipts(protocol, result["head"], registered)
        for computation in computations:
            result["step"] = "compute"
            value = protocol.assess("compute", {"head": head, "policy": policy, **computation})
            result["computations"].append({"record_id": computation["record_id"], "head": head, **value})
        result.pop("step")
        result["complete"] = True
        if result["assessments"]:
            observed = [{"receipt": item["receipt"]} for item in result["assessments"]
                        if not item.get("synthetic_control")]
            if observed:
                result["review_request"] = {"horizon": result["head"], "policy": policy, "cases": observed}
                result["review_limits"] = ("Optional review_research(request=review_request) at the sealed head. "
                                           "No commitment, independent roles or origin specified. Add only known "
                                           "conditions. Inspect rejections and review later corrections separately.")
        if planning:
            result["run"] = run_template(study["subject"], ids["plan"],
                                         [*study.get("definitions", {}), *study.get("use", {})])
        if cases:
            selection = study["records"]["question"]["fields"].get("table")
            if selection:
                result["table"] = selection
            result["finding"] = {"study_head": result["head"]}
        if cases and not full:
            result["ids"] = {name: ref for name, ref in ids.items() if name not in study["records"]}
            result["input_head"] = head
            for row in result["assessments"]:
                row.pop("head")
        result["next_action"] = ("Check results, open tasks and notices against the originals. Replay confirms "
                                 "this selected inventory only. Cite receipts in record_finding before replying.")
        if planning:
            result["next_action"] = ("Plan saved without results or permission grants. When data are ready, adapt run "
                                     "and explicitly select authorized definitions for the receiver.")
        elif computations:
            references = {}
            for item in computations:
                references[item["record_id"]] = "typed computation"
                if "unit" in item:
                    references.setdefault(item["unit"], "reporting unit")
            if len(references) <= MAX_REFERENCES:
                result["finding"] = {"references": [
                    {"record_id": record, "relation": relation} for record, relation in references.items()]}
                citation = "Select the references you used from finding."
            else:
                citation = "Cite the relevant computation and reporting unit IDs in references."
            result["next_action"] = ("Check the value, unit, inputs and notices. " + citation
                                     + " Cite an assessment only for the exact proposition.")
        elif cases:
            result["next_action"] = ("Review each result, coverage and open tasks. In record_finding pass study_head "
                                     "to link observations, rule and plan. Add assessment for one matching proposition. "
                                     "Keep authorized raw inputs and producer files in artifacts if absent here. "
                                     "Controls stay separate. Replay does not check the scientific interpretation.")
            if selection and not selection["complete"]:
                end = selection["start"] + selection["count"]
                if end < selection["total"]:
                    result["next_table"] = {**test["table"], "start": end,
                                            "count": min(selection["count"], selection["total"] - end)}
                progress = ("Continue with next_table." if end < selection["total"] else
                            "Last page reached. Retain the earlier page heads.")
                result["next_action"] = (f"Checked rows [{selection['start']},{end}) of {selection['total']}. "
                                         f"{progress} Check for omitted or overlapping rows. Pass all reviewed page "
                                         "heads as study_head=[head1,head2,...] in record_finding. "
                                         "Check open tasks and notices separately.")
        review = bridge.shared_lab(binding).input_review(protocol.db, dependencies)
        if result["assessments"]:
            result["next_action"] += (" For a procedural change cite the finding or plan in references. "
                                      "Use investigate_research for a reproducible decision when appropriate.")
        if review:
            result["review"] = review
            result["next_action"] += " Review input notices and coverage before relying on any result."
        if cases and any(row.get("definition_issue") for row in receipts.values()):
            result["next_action"] += (" Protocol reported invalid_science_definition. Inspect the rule and its links. "
                                      "For labels use view=study,definition=categories. Preserve this failed attempt "
                                      "and declare actual outcome access in any revised plan.")
    except DeliveryError as error:
        if "head" in result and result["step"] in ("assess", "replay", "seal receipts"):
            # The input snapshot already exists. Keep it discoverable without
            # registering any assessment that has not passed the full readback.
            study_receipts(protocol, head, registered)
        result["failure"] = error.failure if isinstance(error, ProtocolError) else str(error)
        result["next_action"] = "Partial study. Inspect saved IDs and pending writes before retrying. No verdict implied."
    return result
