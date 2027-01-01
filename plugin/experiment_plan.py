"""Translate a named test plan into Protocol records. Only Protocol evaluates the rule."""

from evidence import DESIGN, METHOD_LINKS, workflow_value
from protocol_capture import archive_access
from protocol_tools import identifier, label, number, object_value, sequence, validate

FORMAT = "naome-codex/test-plan/1"


def named_inputs(inputs):
    for role, spec in object_value(inputs).items():
        label(role)
        if len(sequence(spec)) != 2 or spec[0] not in ("type", "unit"):
            raise ValueError(f"Bind test.inputs.{role[:80]} as ['type', name] for a datatype or structure, "
                             "or ['unit', name] for a unit.")
        label(spec[1])
    if not inputs:
        raise ValueError("Provide at least one named input.")
    return inputs


def expand_rule(study):
    """Translate explicit scales into native links. Protocol checks dimensional compatibility."""
    spec = object_value(study["rule"])
    validate(spec, ("unit", "parameters", "steps"), ("requires", "domain"))
    unit, title = label(spec["unit"]), label(study["subject"])
    key = "plan" if "plan" in study else "test"
    test = object_value(study.get(key))
    if {"inputs", "rule", "plan"} & test.keys() or {"definitions", "use"} & study.keys():
        raise ValueError("Use rule alone for one scale, or supply explicit definitions with named test inputs.")
    params = [label(p) for p in sequence(spec["parameters"])]
    if not params or len(set(params)) != len(params):
        raise ValueError("Name each parameter once.")
    steps = [{"op": "input", "name": param} for param in params]
    links = [["parameter", "quantity", p] for p in params]
    for raw in sequence(spec["steps"]):
        step = dict(object_value(raw))
        op = label(step.get("op"))
        if op == "input":
            raise ValueError("Parameters supply input steps in order, starting at zero. Append only later operations.")
        if op in ("constant", "multiply", "divide"):
            scale = step.pop("scale", "unit" if op == "constant" else None)
            if scale not in ("unit", "scalar"):
                raise ValueError(f"Set scale on {op} step {len(steps)} to unit for the input quantity or scalar "
                                 "for a dimensionless number. Use explicit definitions for other dimensions.")
            if op == "constant":
                links.append(["unit", "scalar_unit" if scale == "scalar" else "unit", str(len(steps))])
            else:
                links.append(["result-kind", "scalar" if scale == "scalar" else "quantity", str(len(steps))])
        elif op in ("call", "fold", "length", "ranges", "read", "symbol") or "scale" in step:
            raise ValueError("Use full definitions and native links for this operation. Only constant, "
                             "multiply and divide accept scale in the single-unit shorthand.")
        steps.append(step)
    rule = {"type": "rule", "parameters": params, "steps": steps}
    if "requires" in spec:
        rule["requires"] = sequence(spec["requires"])
    definitions = {
        "dimension": {"title": title + " dimension", "definition": {"type": "base_dimension"}},
        "quantity": {"title": title + " quantity", "definition": {"type": "quantity"},
                     "inputs": [["dimension", "dimension"]]},
        "unit": {"title": f"{title} ({unit})", "definition": {"type": "unit", "symbol": unit, "factor": [1, 1]},
                 "inputs": [["quantity", "quantity"]]},
        "rule": {"title": title, "definition": rule, "inputs": links},
    }
    if any(link[1] in ("scalar", "scalar_unit") for link in links):
        definitions["dimensionless"] = {"title": title + " dimensionless",
                                        "definition": {"type": "dimension", "powers": []}}
        definitions["scalar"] = {"title": title + " scalar", "definition": {"type": "quantity"},
                                 "inputs": [["dimension", "dimensionless"]]}
    if any(link[1] == "scalar_unit" for link in links):
        definitions["scalar_unit"] = {"title": title + " (1)",
                                      "definition": {"type": "unit", "symbol": "1", "factor": [1, 1]},
                                      "inputs": [["quantity", "scalar"]]}
    if "domain" in spec:
        for definition in definitions.values():
            definition["domain"] = label(spec["domain"])
    inputs = {p: ["unit", "unit"] for p in params}
    return {**{k: v for k, v in study.items() if k != "rule"}, "definitions": definitions,
            key: {**test, "rule": "rule", "inputs": inputs}}


def plan_records(protocol, study):
    if "policy" in study:
        raise ValueError("Omit policy when saving a plan. Select the authorized policy only for the subsequent run.")
    validate(study, ("subject", "plan"), ("responsible", "files", "use", "definitions"))
    plan = dict(object_value(study["plan"]))
    if "revises" in plan and not {"rule", "inputs"} <= plan.keys():
        raise ValueError("A revision needs explicit rule and inputs. Inspect the earlier plan with view=study, "
                         "head and record_id. Adapt its revision template and document the new design.")
    validate(plan, ("question", "predicate", "rule", "inputs", "budget"),
             ("design", "revises", "compares", "motivated_by"))
    fields = {"format": FORMAT, "test": plan}
    if "design" in plan:
        design = workflow_value(plan.pop("design"), DESIGN)
        if not design:
            raise ValueError("Provide approach, scope, criterion and outcome_access in plan.design.")
        fields["design"] = design
    inputs = named_inputs(plan["inputs"])
    number(plan["budget"])
    methods = [*object_value(study.get("definitions", {})), *object_value(study.get("use", {}))]
    rule = label(plan["rule"])
    if any(n not in methods for n in [rule, *(v[1] for v in inputs.values())]):
        raise ValueError("Bind the plan rule and input types by name in definitions or use.")
    if rule in study.get("definitions", {}) and object_value(
            object_value(study["definitions"][rule]).get("definition")).get("type") != "rule":
        raise ValueError("Select a rule definition for the plan.")
    links = [["question", "question"], ["science-rule", rule]]
    for relation in ("revises", "compares", "motivated_by"):
        if relation not in plan:
            continue
        ref = identifier(plan.pop(relation))
        if relation == "motivated_by":
            if not protocol.bridge.shared_lab(protocol.binding).reference(protocol.db, ref):
                raise ValueError("Select visible evidence motivating the new plan.")
        elif not read_plan(protocol.db, protocol.bridge.shared_lab(protocol.binding), ref):
            raise ValueError("Select a readable test plan in this lab as a predecessor or alternative.")
        links.append(["references", ref, METHOD_LINKS[relation]])
    links.extend([kind, name, role] for role, (kind, name) in inputs.items())
    links.extend(["definition", name, name] for name in methods)
    links.extend(["source-input", name, name] for name in object_value(study.get("files", {})))
    records = {
        "question": {"kind": "question", "fields": {"title": label(plan["question"])}},
        "plan": {"kind": "plan", "fields": fields, "inputs": links},
    }
    label(plan["predicate"])
    return {**{k: v for k, v in study.items() if k != "plan"}, "records": records}


def run_template(subject, record, names):
    return {"subject": subject, "files": {"raw": "output.csv"},
            "test": {"plan": record, "source": "raw", "table": {}},
            "policy": {"receiver": "Local analysis", "definitions": sorted(names)}}


def plan_links(doc):
    return {key: edge["target"] for edge in doc["inputs"] if edge["role"] == "references"
            for key, label in METHOD_LINKS.items() if edge.get("qualifier") == label}


def visible_lineage(db, shared, doc):
    links = plan_links(doc)
    if not links:
        return {}
    visible = {key: ref for key, ref in links.items() if shared.reference(db, ref)}
    return {"lineage": visible, **({"lineage_limited": True} if visible != links else {})}


def read_plan(db, shared, record):
    """Resolve the plan through an enrolled submission and its authorized inventory, never journal text alone."""
    rows = db.execute(
        "SELECT DISTINCT b.project FROM entry e JOIN binding b USING(session) WHERE b.lab=? AND e.record=? "
        "AND e.event GLOB 'protocol:study:*' AND json_extract(e.document,'$.kind')='plan' "
        "AND json_extract(e.document,'$.format')=?",
        (shared.directory, identifier(record), FORMAT)).fetchall()
    for row in rows:
        target = shared.targets.get(row["project"])
        if not target or not archive_access(shared.bridge.configured_lab(target)):
            continue
        shared.load_snapshots()
        for pin in shared.inventories(db, target, record):
            doc = pin.document(record)
            if doc:
                break
        else:
            continue
        if doc["kind"] != "plan" or doc["fields"].get("format") != FORMAT:
            continue
        use = {edge["qualifier"]: edge["target"] for edge in doc["inputs"] if edge["role"] == "definition"}
        if shared.project_only and not all(shared.put_receipt(db, target, ref) for ref in use.values()):
            raise ValueError("This project has no receipt for one of the plan definitions.")
        files = {edge["qualifier"]: edge["target"] for edge in doc["inputs"] if edge["role"] == "source-input"}
        plan = doc["fields"]["test"]
        return {"head": pin.head, "record_id": record, "subject": doc["subject"], "plan": plan, "use": use,
                **({"design": doc["fields"]["design"]} if "design" in doc["fields"] else {}),
                **visible_lineage(db, shared, doc),
                "files": files, "run": run_template(doc["subject"], record, use)}


def bind_plan(protocol, study):
    test = study["test"]
    validate(study, ("subject", "test", "policy"), ("files",))
    validate(test, ("plan", "source"), ("cases", "controls", "table"))
    saved = read_plan(protocol.db, protocol.bridge.shared_lab(protocol.binding), test["plan"])
    if not saved:
        raise ValueError("Use a readable test plan in this lab. Inspect its rule and notices before reuse.")
    return {**study, "use": {**saved["use"], "plan": test["plan"]}, "test": {**saved["plan"], **test}}
