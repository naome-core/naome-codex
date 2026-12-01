"""Translate Codex research into native Protocol documents and typed edges."""

import json
import math
import re

ID = re.compile(r"1:[012]:[0-9a-f]{64}\Z")
KINDS = {
    "question": "question", "hypothesis": "claim", "method": "plan",
    "observation": "occurrence", "measurement": "occurrence", "result": "derivation",
    "claim": "claim", "limitation": "occurrence", "correction": "notice",
}
ROLES = ("question", "plan", "claim", "occurrence", "reading", "evidence", "source-input",
         "source-version", "target", "previous-version", "replacement-reading")
TARGET_KINDS = {"question": {"question"}, "plan": {"plan"}, "claim": {"claim"},
                "reading": {"occurrence"}, "occurrence": {"occurrence"}}
SUPPORT_ROLES = {"reading", "occurrence", "evidence", "source-input"}
CONTEXT_KINDS = {"question", "plan", "claim", "notice"}
TEXT = {"type": "string", "minLength": 1, "maxLength": 500}
INTEGER = {"type": "integer", "minimum": -(2**63), "maximum": 2**63 - 1}


def object_schema(properties, required):
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def pair(item):
    return {"type": "array", "items": item, "minItems": 2, "maxItems": 2}


ROWS = object_schema({
    "ranges": {"type": "array", "items": pair({"type": "integer", "minimum": 0, "maximum": 2**64 - 1}),
               "minItems": 1, "maxItems": 32},
    "columns": {"type": "array", "items": TEXT, "minItems": 1, "maxItems": 32, "uniqueItems": True},
}, ["ranges"])
TIME = object_schema({"start": INTEGER, "end": INTEGER, "time_basis": TEXT, "mode": TEXT},
                     ["start", "end", "time_basis", "mode"])
COVERAGE_SCHEMA = {"oneOf": [object_schema({"profile": {"const": profile}, "selector": selector},
                                          ["profile", "selector"])
                             for profile, selector in (("table-rows", ROWS), ("instrument-time", TIME))]}
MEASUREMENTS = [
    {"quantity": TEXT, "value": {"type": "number"}, "unit": TEXT},
    {"gauge": TEXT, "positions": pair(INTEGER), "mode": TEXT, "event": INTEGER, "unit": TEXT, "source": TEXT},
]
DESIGN = object_schema({
    "approach": {**TEXT, "description": "Chosen method and why it fits the question."},
    "scope": {**TEXT, "description": "Population, corpus, formal domain, or conditions covered."},
    "criterion": {**TEXT, "description": "What evidence would answer the question or change the conclusion."},
    "outcome_access": {"enum": ["unseen", "seen", "unknown", "not_applicable"],
                       "description": "Author's declaration of outcome access when writing the plan."},
    "stopping_rule": {**TEXT, "description": "End condition or resource bound when it affects the inference."},
    "method_reference": {**TEXT, "description": "Applicable primary method or standard, including edition when material."},
}, ["approach", "scope", "criterion", "outcome_access"])
EVALUATION = object_schema({
    "outcome": {"enum": ["supported", "refuted", "inconclusive", "descriptive"]},
    "basis": {**TEXT, "description": "How the evidence bears on the plan's criterion."},
    "limits": {**TEXT, "description": "Material uncertainty, assumptions, or competing explanations."},
    "next_check": {**TEXT, "description": "The smallest useful check still open, when there is one."},
}, ["outcome", "basis", "limits"])
RESEARCH_FIELDS = {
    "assertion": {"oneOf": [object_schema(MEASUREMENTS[0], list(MEASUREMENTS[0])),
                            object_schema({"difference_above": INTEGER, "unit": TEXT}, ["difference_above", "unit"])],
                  "description": "Checked claim from exactly one reading. Omit title and summary."},
    "inputs": {"type": "array", "maxItems": 12, "description": "Typed links to confirmed research in this lab. "
               "On source-input, coverage describes the part used.",
               "items": object_schema({"role": {"enum": list(ROLES)}, "target": {"type": "string"},
                                       "coverage": {"$ref": "#/$defs/coverage"}}, ["role", "target"])},
    "coverage": {"$ref": "#/$defs/coverage", "description": "Affected extent of a correct-input notice."},
    "measurement": {"oneOf": [object_schema(fields, list(fields)) for fields in MEASUREMENTS],
                    "description": "Observed numeric quantity and unit, or two signed integer instrument positions."},
    "design": {**DESIGN, "description": "Structured method record with one explicit question input."},
    "evaluation": {**EVALUATION, "description": "Authored judgement on a result, with question, plan and evidence inputs."},
}


def text_field(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 500


def has_support(inputs, documents):
    return any(edge["role"] in SUPPORT_ROLES and documents[edge["target"]]["kind"] not in CONTEXT_KINDS
               for edge in inputs)


def workflow_fields(category, arguments, inputs, documents):
    fields = {}
    for name, kind, schema in (("design", "method", DESIGN), ("evaluation", "result", EVALUATION)):
        if name not in arguments:
            continue
        if category != kind:
            raise ValueError(f"Only a {kind} accepts {name}.")
        value = arguments[name]
        properties = schema["properties"]
        if (not isinstance(value, dict) or not set(schema["required"]) <= value.keys() <= properties.keys()
                or not all(item in properties[key]["enum"] if "enum" in properties[key] else text_field(item)
                           for key, item in value.items())):
            raise ValueError(f"Provide a valid {name} with all required fields.")
        fields[name] = {key: item.strip() for key, item in value.items()}
    if fields:
        questions = {edge["target"] for edge in inputs if edge["role"] == "question"}
        if len(questions) != 1:
            raise ValueError("A design or evaluation needs exactly one explicit question input.")
    if "evaluation" in fields:
        plans = {edge["target"] for edge in inputs if edge["role"] == "plan"}
        if len(plans) != 1 or not has_support(inputs, documents):
            raise ValueError("An evaluation needs exactly one explicit plan and a typed evidence input.")
        plan = documents[next(iter(plans))]
        if {edge["target"] for edge in plan["inputs"] if edge["role"] == "question"} != questions:
            raise ValueError("The evaluation plan must belong to its question.")
    return fields


def signed(value):
    return type(value) is int and -(2**63) <= value < 2**63


def coverage(value):
    if not isinstance(value, dict) or set(value) != {"profile", "selector"} or not isinstance(value["selector"], dict):
        raise ValueError("Provide a coverage profile and selector.")
    selector = value["selector"]
    if value["profile"] == "table-rows" and selector.keys() <= {"ranges", "columns"}:
        ranges = selector.get("ranges")
        if (isinstance(ranges, list) and 1 <= len(ranges) <= 32
                and all(isinstance(r, list) and len(r) == 2 and all(type(n) is int for n in r)
                        and 0 <= r[0] < r[1] < 2**64 for r in ranges)
                and all(a[1] <= b[0] for a, b in zip(ranges, ranges[1:]))):
            if "columns" not in selector:
                return value
            columns = selector["columns"]
            if (isinstance(columns, list) and 1 <= len(columns) <= 32 and all(map(text_field, columns))
                    and len(set(columns)) == len(columns)):
                return {"profile": "table-rows", "selector": {"ranges": ranges, "columns": sorted(columns)}}
    if (value["profile"] == "instrument-time" and set(selector) == set(TIME["required"])
            and all(signed(selector[k]) for k in ("start", "end")) and selector["start"] < selector["end"]
            and all(text_field(selector[k]) for k in ("time_basis", "mode"))):
        return value
    raise ValueError("Invalid selector. Use ordered half-open table row ranges or an instrument time interval.")


def measurement(value):
    if isinstance(value, dict):
        if set(value) == set(MEASUREMENTS[0]) and all(text_field(value[k]) for k in ("quantity", "unit")):
            n = value["value"]
            if signed(n) or (type(n) is float and math.isfinite(n)):
                return value
        if set(value) == set(MEASUREMENTS[1]) and all(text_field(value[k]) for k in ("gauge", "mode", "unit", "source")):
            positions = value["positions"]
            if (isinstance(positions, list) and len(positions) == 2 and all(map(signed, positions))
                    and signed(value["event"])):
                return value
    raise ValueError("Provide a finite measurement with quantity and unit, or a complete paired instrument reading.")


def research_inputs(arguments, category, references):
    supplied = arguments.get("inputs", [])
    if not isinstance(supplied, list) or len(supplied) + len(references) > 12:
        raise ValueError("Provide at most twelve research inputs.")
    inputs = []
    for item in supplied:
        if (not isinstance(item, dict) or not {"role", "target"} <= item.keys() <= {"role", "target", "coverage"}
                or item["role"] not in ROLES or not isinstance(item["target"], str) or not ID.fullmatch(item["target"])):
            raise ValueError("Invalid typed research input.")
        role = item["role"]
        if role in ("target", "source-version", "replacement-reading") and category != "correction":
            raise ValueError("Only a correction can specify a target or source-version.")
        edge = {"role": role, "target": item["target"]}
        if "coverage" in item:
            if role != "source-input":
                raise ValueError("Only source-input links accept coverage.")
            edge["qualifier"] = json.dumps(coverage(item["coverage"]), sort_keys=True, separators=(",", ":"))
        inputs.append(edge)
    legacy_role = "target" if category == "correction" and not supplied else "references"
    inputs.extend({"role": legacy_role, "target": target} for target in references)
    return sorted({(edge["role"], edge["target"], edge.get("qualifier", "")): edge for edge in inputs}.values(),
                  key=lambda edge: (edge["role"], edge["target"], edge.get("qualifier", "")))


def research_fields(category, arguments, inputs, summary):
    roles = {edge["role"] for edge in inputs}
    fields = {}
    if category == "measurement":
        fields.update(measurement(arguments.get("measurement")))
    elif "measurement" in arguments:
        raise ValueError("Only a measurement accepts measured values.")
    if category == "claim":
        if not roles.intersection(SUPPORT_ROLES):
            raise ValueError("A claim requires a typed reading, occurrence, source-input or evidence link.")
        fields["statement"] = summary
    if category == "correction":
        fields["reason"] = summary
        if "source-version" in roles:
            versions = [e["target"] for e in inputs if e["role"] == "source-version"]
            evidence = [e["target"] for e in inputs if e["role"] == "evidence"]
            if len(versions) != 1 or len(evidence) != 1 or versions == evidence or "target" in roles:
                raise ValueError("An input correction needs one source-version and one distinct evidence record.")
            fields["action"] = "correct-input"
        elif "target" not in roles:
            raise ValueError("A correction must link to the original archived record.")
    if "coverage" in arguments:
        if fields.get("action") != "correct-input":
            raise ValueError("Correction coverage requires a source-version and evidence.")
        fields["coverage"] = coverage(arguments["coverage"])
    if category in {"observation", "measurement", "result"} and not (
        arguments["sources"] or "measurement_file" in arguments or roles.intersection(SUPPORT_ROLES | {"references"})
    ):
        raise ValueError("Observations, measurements and results need evidence references.")
    return fields


def execution_status(fields):
    if fields.get("isError") is True or type(fields.get("exit_code")) is int and fields["exit_code"] != 0:
        return "failed"
    if fields.get("isError") is False or type(fields.get("exit_code")) is int:
        return "succeeded"
    return "unknown"


def reading_value(document):
    """Accept only a complete measured occurrence, including native pre-plugin records."""
    fields = document["fields"]
    if document["kind"] != "occurrence" or fields.get("category") not in (None, "measurement"):
        raise ValueError("A reading link requires a measured occurrence with values and units.")
    keys = MEASUREMENTS[1] if "positions" in fields else MEASUREMENTS[0]
    return measurement({k: fields[k] for k in keys if k in fields})


def evaluate_assertion(assertion, reading):
    if assertion["unit"] != reading["unit"]:
        raise ValueError("The claimed unit differs from the reading.")
    if "difference_above" in assertion:
        if "positions" not in reading:
            raise ValueError("A difference threshold requires paired instrument positions.")
        before, after = reading["positions"]
        return after - before > assertion["difference_above"]
    if reading.get("quantity") != assertion["quantity"]:
        raise ValueError("The claimed quantity differs from the reading.")
    return reading["value"] == assertion["value"]


def checked_statement(assertion, reading):
    if isinstance(assertion, dict) and set(assertion) == {"difference_above", "unit"}:
        if not signed(assertion["difference_above"]) or not text_field(assertion["unit"]):
            raise ValueError("A difference threshold needs a signed integer and a unit.")
        statement = f"The final reading minus the initial reading exceeds {assertion['difference_above']} {assertion['unit']}."
    else:
        assertion = measurement(assertion)
        if "quantity" not in assertion:
            raise ValueError("Use a quantity, value and unit for an equality claim.")
        statement = f"{assertion['quantity']} = {assertion['value']} {assertion['unit']}"
    if not evaluate_assertion(assertion, reading):
        raise ValueError("The cited measurement refutes this assertion. Inspect the reading before recording a claim.")
    return statement


def record_details(document):
    inputs = document.get("inputs", [])
    details = {"linked_records": list(dict.fromkeys(edge["target"] for edge in inputs))}
    if any(edge["role"] != "references" for edge in inputs):
        details["inputs"] = inputs
    fields = document["fields"]
    if fields["category"] == "measurement":
        keys = MEASUREMENTS[1] if "positions" in fields else MEASUREMENTS[0]
        details["measurement"] = {key: fields[key] for key in keys}
    if "coverage" in fields:
        details["coverage"] = fields["coverage"]
    return details
