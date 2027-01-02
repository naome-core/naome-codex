"""Check an optional outer claim against a native signed execution report."""

import tempfile
from pathlib import Path

import wire_json
from evidence import ID, RECORD_ID
from protocol_cli import DeliveryError

ENVIRONMENT_BYTES = 8192
LINK_NAME = {"type": "string", "minLength": 1, "maxLength": 80}
LINK = {"type": "object", "required": ["role"], "additionalProperties": False,
        "properties": {"role": LINK_NAME, "qualifier": {"type": "string", "maxLength": 80}}}
REQUIRED = ("claim", "tool_link", "artifact_link", "signature_link", "environment_tool")
LINKS = ("tool_link", "artifact_link", "signature_link", "occurrence_link", "output_link")
ATTRIBUTION = {
    "type": "object", "required": list(REQUIRED), "additionalProperties": False,
    "properties": {"claim": {"type": "string", "pattern": RECORD_ID}, **{name: LINK for name in LINKS},
                   "environment_tool": {"type": "array", "items": LINK_NAME, "minItems": 1, "maxItems": 8}},
    "description": "Optional outer claim check for verify_execution. Select exact authored roles (and optional "
                   "qualifiers) and key path to the tool ID in the signed JSON environment. Also select any "
                   "outer occurrence or output link you rely on.",
}


def valid_name(value, *, optional=False):
    return isinstance(value, str) and len(value) <= 80 and "\0" not in value and (optional or bool(value.strip()))


def attribution_request(request):
    if not isinstance(request, dict) or not set(REQUIRED) <= request.keys() <= set(ATTRIBUTION["properties"]):
        raise ValueError("Provide the outer claim, authored link selectors and a signed environment key path.")
    if not isinstance(request["claim"], str) or not ID.fullmatch(request["claim"]) or not request["claim"].startswith("1:0:"):
        raise ValueError("Select the outer claim by its full record ID.")
    keys = request["environment_tool"]
    if not isinstance(keys, list) or not 1 <= len(keys) <= 8 or not all(map(valid_name, keys)):
        raise ValueError("Use one to eight keys to select the tool ID in the signed JSON environment.")
    for name in LINKS:
        if name not in request:
            continue
        edge = request[name]
        if (not isinstance(edge, dict) or not {"role"} <= edge.keys() <= {"role", "qualifier"}
                or not valid_name(edge["role"]) or not valid_name(edge.get("qualifier", ""), optional=True)):
            raise ValueError("Each attribution link selector needs a role and may specify an exact qualifier.")
    return request


def targets(document, selector):
    return [edge["target"] for edge in document["inputs"] if edge["role"] == selector["role"]
            and ("qualifier" not in selector or edge.get("qualifier", "") == selector["qualifier"])]


def signed_tool(protocol, head, environment, keys):
    # Read only the bounded environment named by the verified receipt. The
    # JSON contents stay in this request, and the scratch file is ephemeral.
    with tempfile.TemporaryDirectory(prefix="naome-attested-") as directory:
        path = Path(directory) / "environment"
        protocol.call("show", head, environment, "--output", str(path))
        with path.open("rb") as stream:
            data = stream.read(ENVIRONMENT_BYTES + 1)
    if len(data) > ENVIRONMENT_BYTES:
        return None
    value = wire_json.loads(data, object_pairs_hook=wire_json.unique_fields)
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, str) and ID.fullmatch(value) and value.startswith("1:0:") else None


def review_attribution(protocol, head, proof, request):
    """Keep the original verification result separate from the authored association."""
    scope = protocol.lab["search_scope"]
    unavailable = {"state": "unavailable", "reason": "attribution_evidence_unavailable"}
    try:
        claim = protocol.call("show", head, request["claim"])
        if scope is not None and claim["scope"] != scope:
            return unavailable
        if claim["kind"] not in ("claim", "derivation"):
            return {"state": "unverified", "reason": "outer_claim_required"}
        if targets(claim, request["signature_link"]) != [proof["signature"]]:
            return {"state": "unverified", "reason": "claim_signature_link"}
        if ("occurrence_link" in request
                and targets(claim, request["occurrence_link"]) != [proof["occurrence"]]):
            return {"state": "unverified", "reason": "claim_occurrence_link"}
        tool = signed_tool(protocol, head, proof["environment"], request["environment_tool"])
        if tool is None:
            return {"state": "unknown", "reason": "environment_tool_unconfirmed"}
        if targets(claim, request["tool_link"]) != [tool]:
            return {"state": "unverified", "reason": "claim_tool_link"}
        document = protocol.call("show", head, tool)
        if scope is not None and document["scope"] != scope:
            return unavailable
        if targets(document, request["artifact_link"]) != [proof["program"]]:
            return {"state": "unverified", "reason": "catalogue_program_link"}
        if "output_link" in request:
            output = proof["output"]
            if targets(claim, request["output_link"]) != ([output] if output is not None else []):
                return {"state": "unverified", "reason": "claim_output_link"}
    except ValueError:
        return {"state": "unknown", "reason": "environment_tool_unconfirmed"}
    except (DeliveryError, OSError):
        return unavailable
    return {"state": "identity_match", "tool": tool, "scientific_scope": "not_checked",
            "signed_output_linked": "output_link" in request and proof["output"] is not None}
