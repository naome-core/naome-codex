"""Translate Codex research into native Protocol documents and typed edges."""

import json
import math
import re

ID = re.compile(r"1:[012]:[0-9a-f]{64}\Z")
RECORD_ID = r"^1:0:[0-9a-f]{64}$"
OUTCOME_CODE = r"^[a-z][a-z0-9_-]{0,31}$"
MAX_CONTRAST_OUTCOMES = 8
MAX_CONTRAST_HYPOTHESES = 6
KINDS = {
    "question": "question", "hypothesis": "claim", "method": "plan",
    "observation": "occurrence", "measurement": "occurrence", "result": "derivation",
    "claim": "claim", "limitation": "occurrence", "correction": "notice",
}
ROLES = ("question", "plan", "claim", "occurrence", "reading", "evidence", "source-input",
         "source-version", "target", "previous-version", "replacement-reading", "references")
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
    "observed_outcome": {"type": "string", "pattern": OUTCOME_CODE, "description": "Observed code from the cited plan's contrast."},
}, ["outcome", "basis", "limits"])
CONTRAST = object_schema({
    "outcomes": {"type": "object", "propertyNames": {"pattern": OUTCOME_CODE}, "additionalProperties": TEXT,
                 "minProperties": 2, "maxProperties": MAX_CONTRAST_OUTCOMES},
    "predictions": {"type": "object", "propertyNames": {"pattern": RECORD_ID},
                    "minProperties": 2, "maxProperties": MAX_CONTRAST_HYPOTHESES,
                    "additionalProperties": {"type": "array", "items": {"type": "string", "pattern": OUTCOME_CODE},
                                             "uniqueItems": True, "minItems": 1, "maxItems": MAX_CONTRAST_OUTCOMES}},
}, ["outcomes", "predictions"])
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
    "contrast": {**CONTRAST, "description": "Optional on a design. Map outcome codes to observable definitions and each linked hypothesis ID to its possible codes."},
    "evaluation": {**EVALUATION, "description": "Authored judgement on a result, with question, plan and evidence inputs."},
}


def text_field(value):
    return isinstance(value, str) and 0 < len(value.strip()) <= 500


def has_support(inputs, documents):
    return any(edge["role"] in SUPPORT_ROLES and documents[edge["target"]]["kind"] not in CONTEXT_KINDS
               for edge in inputs)


def workflow_item(value, schema):
    if "enum" in schema:
        return value in schema["enum"]
    if "pattern" in schema:
        return isinstance(value, str) and re.fullmatch(schema["pattern"], value) is not None
    return text_field(value)


def workflow_value(value, schema):
    properties = schema["properties"]
    if (isinstance(value, dict) and set(schema["required"]) <= value.keys() <= properties.keys()
            and all(workflow_item(item, properties[key]) for key, item in value.items())):
        return {key: item.strip() for key, item in value.items()}
    return None


def contrast_value(value):
    if not isinstance(value, dict) or set(value) != {"outcomes", "predictions"}:
        return None
    outcomes, predictions = value["outcomes"], value["predictions"]
    if not (isinstance(outcomes, dict) and 2 <= len(outcomes) <= MAX_CONTRAST_OUTCOMES
            and all(re.fullmatch(OUTCOME_CODE, key) and text_field(text) for key, text in outcomes.items())
            and isinstance(predictions, dict) and 2 <= len(predictions) <= MAX_CONTRAST_HYPOTHESES):
        return None
    for identifier, codes in predictions.items():
        if not (re.fullmatch(RECORD_ID, identifier) and isinstance(codes, list)
                and 1 <= len(codes) <= len(outcomes)
                and all(isinstance(code, str) and code in outcomes for code in codes)
                and len(set(codes)) == len(codes)):
            return None
    return {"outcomes": {key: title.strip() for key, title in outcomes.items()},
            "predictions": {key: sorted(codes) for key, codes in predictions.items()}}


def plan_contrast(document):
    if document["kind"] != "plan" or workflow_value(document["fields"].get("design"), DESIGN) is None:
        return None
    contrast = contrast_value(document["fields"].get("contrast"))
    claims = {edge["target"] for edge in document["inputs"] if edge["role"] == "claim"}
    return contrast if contrast and contrast["predictions"].keys() <= claims else None


def contrast_hypotheses(identifiers, questions, get_document):
    for identifier in identifiers:
        hypothesis = get_document(identifier)
        if not hypothesis or hypothesis["kind"] != "claim" or question_targets(hypothesis) != questions:
            return False
    return True


def workflow_fields(category, arguments, inputs, documents, read_hypotheses):
    fields = {}
    for name, kind, schema in (("design", "method", DESIGN), ("evaluation", "result", EVALUATION)):
        if name not in arguments:
            continue
        if category != kind:
            raise ValueError(f"Only a {kind} accepts {name}.")
        value = workflow_value(arguments[name], schema)
        if value is None:
            raise ValueError(f"Provide a valid {name} with all required fields.")
        fields[name] = value
    if "contrast" in arguments:
        if "design" not in fields:
            raise ValueError("A contrast needs a structured method design.")
        contrast = plan_contrast({"kind": "plan", "fields": arguments, "inputs": inputs})
        if contrast is None:
            raise ValueError("A contrast needs declared outcomes and predictions for at least two linked hypotheses.")
        fields["contrast"] = contrast
    if fields:
        questions = {edge["target"] for edge in inputs if edge["role"] == "question"}
        if len(questions) != 1:
            raise ValueError("A design or evaluation needs exactly one explicit question input.")
        if "contrast" in fields and not contrast_hypotheses(fields["contrast"]["predictions"], questions, documents.get):
            raise ValueError("All contrast hypotheses must belong to this question.")
        previous = [documents[edge["target"]] for edge in inputs if edge["role"] == "previous-version"]
        if previous and (len(previous) != 1 or previous[0]["kind"] != KINDS[category]
                         or question_targets(previous[0]) != questions):
            raise ValueError("A previous version must be one record of the same kind for this question.")
    if "evaluation" in fields:
        plans = {edge["target"] for edge in inputs if edge["role"] == "plan"}
        if len(plans) != 1 or not has_support(inputs, documents):
            raise ValueError("An evaluation needs exactly one explicit plan and a typed evidence input.")
        plan = documents[next(iter(plans))]
        if question_targets(plan) != questions:
            raise ValueError("The evaluation plan must belong to its question.")
        if "observed_outcome" in fields["evaluation"]:
            contrast = plan_contrast(plan)
            if not contrast or fields["evaluation"]["observed_outcome"] not in contrast["outcomes"]:
                raise ValueError("The observed outcome must be a code declared by the cited plan's contrast.")
            hypotheses = read_hypotheses(contrast["predictions"])
            if not contrast_hypotheses(contrast["predictions"], questions, hypotheses.get):
                raise ValueError("All contrast hypotheses must belong to this question.")
    return fields


def question_targets(document):
    return {edge["target"] for edge in document["inputs"] if edge["role"] == "question"}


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


def research_inputs(arguments, category):
    supplied = arguments.get("inputs", [])
    if not isinstance(supplied, list) or len(supplied) > 12:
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
        arguments["sources"] or {"measurement_file", "artifact_file"} & arguments.keys()
        or roles.intersection(SUPPORT_ROLES | {"references"})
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


def scalar_agrees(assertion, reading):
    if assertion["unit"] != reading["unit"]:
        raise ValueError("The claimed unit differs from the reading.")
    if reading.get("quantity") != assertion["quantity"]:
        raise ValueError("The claimed quantity differs from the reading.")
    return reading["value"] == assertion["value"]


REFUTED_ASSERTION = "The cited measurement refutes this assertion. Inspect the reading before recording a claim."


def assertion_statement(assertion, reading):
    if isinstance(assertion, dict) and set(assertion) == {"difference_above", "unit"}:
        if not signed(assertion["difference_above"]) or not text_field(assertion["unit"]):
            raise ValueError("A difference threshold needs a signed integer and a unit.")
        statement = f"The final reading minus the initial reading exceeds {assertion['difference_above']} {assertion['unit']}."
    else:
        assertion = measurement(assertion)
        if "quantity" not in assertion:
            raise ValueError("Use a quantity, value and unit for an equality claim.")
        statement = f"{assertion['quantity']} = {assertion['value']} {assertion['unit']}"
        if not scalar_agrees(assertion, reading):
            raise ValueError(REFUTED_ASSERTION)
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
