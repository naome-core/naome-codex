"""Translate selected-lab MCP operations to the installed Protocol command contract."""

import re
import sqlite3
from pathlib import Path

import wire_json
from acquisition import ARTIFACT_FILE, MAX_ARTIFACT_BYTES, MAX_SOURCE_BYTES, read_artifact_file
from artifact_view import artifact_view
from evidence import ID
from execution_attribution import ATTRIBUTION, attribution_request, review_attribution
from protocol_capture import archive_access, check_configuration, enqueue_native, require_protocol
from protocol_cli import DeliveryError, ProtocolError, inventory_page, label, limited_page, search_page, valid_id
from study import check_route

IDENTIFIER = {"type": "string", "pattern": ID.pattern}
IDENTIFIERS = {"type": "array", "items": IDENTIFIER}
NAME = {"type": "string", "minLength": 1}
NUMBER = {"type": "integer", "minimum": 0}
FLAG = {"type": "boolean"}
REQUEST = {"type": "object", "description": "Protocol JSON. Inspect the named definition with view=specification."}
HEAD = {"head": IDENTIFIER}
AT_POLICY = {**HEAD, "policy": IDENTIFIER}
QUERY = {**AT_POLICY, "request": REQUEST}
PUBLIC_KEY = {"type": "string", "pattern": "^[0-9a-f]{2624}$",
              "description": "Independently trusted ML-DSA-44-v1 public key, lowercase hex."}
CONTROLLER = {**PUBLIC_KEY, "description": "Independently trusted trial-controller or comparison-witness public key."}
NATIVE_CATEGORIES = ("custody", "stream", "wire", "document", "blob", "file", "policy", "snapshot", "signature", "index", "study")
CAPTURE_FIELDS = {
    "study": {"type": "object", "required": ["subject"],
              "description": "Before measuring use inspect_research(view=study,definition=plan). Save the plan, "
                             "then use its run with files, test.table or cases and explicit policy. "
                             "For typed calculations use definition=records, reuse exact IDs in use, "
                             "and set compute=[{record_id:'value',unit:'unit_name'}] for a chosen unit."},
    "document": {**REQUEST, "description": "Exact Protocol Document. Host metadata stays in the queue."},
    "parent": IDENTIFIER, "stream": IDENTIFIER, "append_at": NUMBER, "record_wire": FLAG, "expected": IDENTIFIER,
    "direct": {**FLAG, "description": "file only. Synchronous, without a queue. Requires expected_sha256."},
    "linear": {**FLAG, "description": "Custody import at a single source tip. Retry the identical batch with its original parent."},
    "batch": {"type": "array", "items": {"type": "object", "required": ["id", "access", "artifact_file"],
              "properties": {"id": IDENTIFIER, "access": IDENTIFIER, "position": REQUEST, "artifact_file": ARTIFACT_FILE},
              "additionalProperties": False}, "description": "Pinned members for one atomic custody append."},
    "text": {"type": "string"}, "access": IDENTIFIER, "artifact_file": ARTIFACT_FILE,
    "receiver": NAME, "definitions": IDENTIFIERS, "permissions": {**REQUEST, "description": "Protocol Permissions for this policy. No implicit grants."},
    "source": NAME, "parents": IDENTIFIERS, "roots": IDENTIFIERS, "continue": FLAG,
    "max_bytes": NUMBER, "max_steps": NUMBER,
    **HEAD, "record_id": IDENTIFIER, "signer": NAME, "rebuild": FLAG,
    "blocks": {"type": "integer", "minimum": 1, "default": 16,
               "description": "Index work per call. Resume continue_index at the same full head."},
}
SESSION_LIMIT = 8
ASSESS_FIELDS = {
    "operation": {"enum": ["assess", "assess_session", "replay", "reassess", "compute", "verify_execution",
                           "verify_signature", "verify_disclosure"]},
    "requests": {"type": "array", "items": REQUEST, "minItems": 1, "maxItems": SESSION_LIMIT,
                 "description": "Independent AssessmentQuery objects at one full head. Inspect each frame in order."},
    **QUERY, "record_id": IDENTIFIER, "arguments": IDENTIFIERS, "budget": NUMBER, "byte_limit": NUMBER,
    "at": NUMBER, "unit": IDENTIFIER, "plan": IDENTIFIER, "signature": IDENTIFIER, "explain_warrants": FLAG,
    "role": NAME, "scope": NAME, "public_key": PUBLIC_KEY, "attribution": ATTRIBUTION,
}
INSPECT_VIEWS = ("capabilities", "commands", "specification", "archive", "history", "explain", "artifact", "study", "revisit",
                 "inventory", "refs", "tips", "custody_head", "custody_receipt", "custody_inventory", "custody_verify")
INSPECT_FIELDS = {
    **AT_POLICY, "budget": NUMBER, "depth": NUMBER, "after": NAME,
    "byte_limit": {**NUMBER, "description": "Impact only. Retry the full request at the same head after a byte stop."},
    "definition": NAME, "module": NAME, "resolve": FLAG,
    "command": {**NAME, "description": "One CLI command path, for example science admit."},
    "limit": NUMBER, "filter": {**REQUEST, "description": "Protocol Filter for an inventory page without links."},
    "request": {**REQUEST, "description": "For custody_verify use {members:[IDs]} and on continuation include the returned after object here. "
                "Per page defaults are 16 members, 64 MiB and 10000 steps."},
    "max_bytes": NUMBER, "max_steps": NUMBER,
    "names": {"type": "array", "minItems": 1, "items": NAME},
    "collection": {"enum": ["records", "local", "snapshots", "receipts"]},
    "purpose": NAME, "source": NAME, "manifest": FLAG,
    "at_head": {**NAME, "description": "History prefix resolution at a head ID, prefix, @ or @source."},
    "byte_range": {**ARTIFACT_FILE["properties"]["byte_range"],
                   "description": "Display up to 8192 bytes using offsets in the stored payload."},
    "encoding": {"enum": ["auto", "utf-8", "base64", "digest"]},
    "readback_keys": {"type": "array", "items": PUBLIC_KEY},
}

def validate(args, required=(), optional=()):
    missing = set(required) - args.keys()
    extra = args.keys() - set(required) - set(optional)
    if missing or extra:
        raise ValueError(f"Missing fields {sorted(missing)} or unexpected fields {sorted(extra)}.")


def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("Expected a complete Protocol identifier.")
    return value


def sequence(values):
    if not isinstance(values, list):
        raise ValueError("Expected a JSON array.")
    return values


def identifiers(values):
    return [identifier(value) for value in sequence(values)]


def number(value):
    if type(value) is not int or value < 0:
        raise ValueError("Expected a nonnegative integer.")
    return str(value)


def enabled(args, key):
    value = args.get(key, False)
    if type(value) is not bool:
        raise ValueError(f"Expected a boolean for {key}.")
    return value


def key(value):
    if not isinstance(value, str) or not re.fullmatch(PUBLIC_KEY["pattern"], value):
        raise ValueError("Expected a current ML-DSA-44-v1 public key in lowercase hexadecimal.")
    return value


def object_value(value):
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object.")
    return value


def repeated(option, values):
    return [part for value in values for part in (option, value)]


def options(args, numbers=(), ids=()):
    result = []
    for names, parse in ((numbers, number), (ids, identifier)):
        for name in names:
            if name in args:
                result.extend(["--" + name.replace("_", "-"), parse(args[name])])
    return result


def cursor(args):
    """Only Protocol can validate a native continuation against the selected inventory."""
    return ["--after", label(args["after"])] if "after" in args else []


class Protocol:
    """One explicit, archive-wide request for the active destination only."""

    def __init__(self, bridge, db, binding):
        self.bridge, self.db, self.binding = bridge, db, binding
        self.lab = bridge.configured_lab(binding)
        if not self.lab:
            raise ValueError("Select an enrolled lab first.")
        self.directory = self.lab["path"]
        self.settings = self.lab["protocol"]
        self.reports = []

    @property
    def runtime(self):
        return self.bridge.capabilities(self.directory, self.lab["nao"])

    def recheck(self):
        check_route(self.db, self.binding)
        check_configuration(self.bridge)

    def active_destination(self, args):
        target = self.bridge.read_destination(self.binding, args)
        if target["project"] != self.binding["project"] or target["lab"] != self.directory:
            raise ValueError("This operation uses the active project and lab. Use topic for shared discovery.")
        return target

    def call(self, *args, data=None, tail=(), database=None):
        self.recheck()
        self.bridge.require_lab(self.directory)
        return self.bridge.call(self.directory, *args, executable=self.lab["nao"], timeout=25,
                                data=data, after_input=tail, database=database, reports=self.reports)

    def seal_decision(self, head, branch):
        """Continue the named working lineage only when the caller supplied that exact basis."""
        latest = self.call("status")["archive"].get("full_snapshot")
        if latest and latest["id"] == head:
            branch = label(latest["source"])
        return self.call("snapshot", branch, "--parent", head)

    def capture(self, category, args):
        if category == "file" and enabled(args, "direct"):
            from custody import capture
            require_protocol(self.bridge, self.lab)
            return capture(self, category, args)
        if category in ("document", "blob", "file"):
            artifact = None
            if category == "document":
                validate(args, ("document",), ("access",))
                payload = wire_json.dumps(object_value(args["document"])).encode("utf-8")
                action, media = "put", None
            elif category == "blob" and "text" in args:
                validate(args, ("text",), ("access",))
                if not isinstance(args["text"], str):
                    raise ValueError("A text blob needs a string.")
                payload = args["text"].encode("utf-8")
                action, media = "blob", None
            else:
                validate(args, ("artifact_file",), ("access", "direct") if category == "file" else ("access",))
                # Whole native files are recoverable as descriptors. Inline blobs and selected
                # excerpts retain the smaller limit used by the bounded evidence viewer.
                limit = MAX_SOURCE_BYTES if category == "file" else MAX_ARTIFACT_BYTES
                payload, artifact = read_artifact_file(self.bridge, self.binding, args["artifact_file"],
                                                       file_limit=limit)
                action = "capture" if category == "file" else "blob"
                media = artifact["media_type"]
            access = identifier(args["access"]) if "access" in args else None
            result = enqueue_native(self, action, payload, media_type=media, access=access)
            if artifact is not None:
                # The native ID identifies the bytes. Keep host provenance separate.
                result["artifact"] = artifact
            return result

        runtime = require_protocol(self.bridge, self.lab)
        if category in ("custody", "stream", "wire"):
            from custody import capture
            return capture(self, category, args)
        if category == "study":
            from agent_study import capture_study
            if "files" in args:
                raise ValueError("Place authorized files inside study.files, alongside subject and plan or test.")
            validate(args, ("study",), ("detail",))
            if args.get("detail", "compact") not in ("compact", "full"):
                raise ValueError("Use compact or full study detail.")
            return capture_study(self, object_value(args["study"]), full=args.get("detail") == "full")
        if category == "index":
            validate(args, ("head",), ("rebuild", "blocks"))
            if runtime.get("search", {}).get("index_command") != "index":
                raise DeliveryError("The installed Protocol CLI does not offer a local search index.")
            head = identifier(args["head"])
            blocks = number(args.get("blocks", CAPTURE_FIELDS["blocks"]["default"]))
            if blocks == "0":
                raise ValueError("Choose at least one index block.")
            flags = ["--rebuild"] if enabled(args, "rebuild") else []
            report = self.call("index", "--head", head, "--blocks", blocks, *flags)
            if (report.get("head") != head or report.get("base") is not None and not valid_id(report["base"], "1:1:")
                    or type(report.get("complete")) is not bool or type(report.get("limited")) is not bool
                    or any(type(report.get(k)) is not int or report[k] < 0 for k in ("indexed", "records"))
                    or report["indexed"] > report["records"]):
                raise DeliveryError("Unconfirmed index progress. Inspect the selected snapshot before retrying.")
            return report
        if category == "policy":
            validate(args, ("receiver", "definitions"), ("permissions", "access"))
            permissions = object_value(args.get("permissions", {}))
            receiver, definitions = label(args["receiver"]), identifiers(args["definitions"])
            if permissions.get("checkers"):
                if runtime["science"].get("checker", {}).get("admission") != "admit-checker":
                    raise DeliveryError("The installed Protocol cannot admit custom checkers.")
                if not set(identifiers(permissions["checkers"])) <= set(definitions):
                    raise ValueError("List each permitted checker in both definitions and permissions.checkers.")
            access = options(args, ids=("access",))
            request = {"receiver": receiver, "definitions": definitions, "permissions": permissions}
            return {"policy": self.call("science", "admit", data=request, tail=access)}
        if category == "snapshot":
            limits = ("max_bytes", "max_steps")
            validate(args, optional=("source", "roots", "parents", "continue", *limits))
            if "roots" not in args and set(limits) & args.keys():
                raise ValueError("Snapshot budgets apply to a selection of roots.")
            flags = [label(args["source"])] if "source" in args else []
            if enabled(args, "continue"):
                if "parents" in args or "roots" in args:
                    raise ValueError("Continuing the full tip cannot select parents or roots.")
                flags.append("--continue")
            elif not flags:
                raise ValueError("Name the snapshot source or continue an existing tip.")
            for name in ("roots", "parents"):
                if name in args:
                    values = identifiers(args[name])
                    if not values:
                        raise ValueError("Do not supply an empty snapshot selection.")
                    flags.extend(repeated("--" + name[:-1], values))
            return {"head": self.call("snapshot", *flags, *options(args, limits))}
        validate(args, ("head", "record_id", "signer"))
        signer, role, scope = self.signer(args["signer"])
        head, record = identifier(args["head"]), identifier(args["record_id"])
        if self.call("show", head, record)["scope"] != scope:
            raise ValueError("The record is outside the configured signing scope.")
        try:
            return {"signature": self.call("sign", head, record, signer, role, scope)}
        except ProtocolError as error:
            raise DeliveryError("Protocol declined the configured signature.") from error

    def signer(self, alias):
        signers = object_value(self.settings.get("signers", {}))
        signer = signers.get(label(alias))
        if not isinstance(signer, dict) or not isinstance(signer.get("file"), str) or not Path(signer["file"]).is_absolute():
            raise ValueError("Choose a signer configured for this lab, role and scope.")
        role, scope = label(signer.get("role")), label(signer.get("scope"))
        return signer["file"], role, scope

    def assess(self, operation, args):
        if operation == "assess_session":
            validate(args, ("head", "requests"))
            head = identifier(args["head"])
            queries = sequence(args["requests"])
            if not 1 <= len(queries) <= SESSION_LIMIT:
                raise ValueError(f"Supply between one and {SESSION_LIMIT} assessment requests.")
            limit = self.runtime.get("cli", {}).get("session_request_bytes")
            if type(limit) is not int or limit <= 0:
                raise DeliveryError("This CLI does not advertise structured assessment sessions. Use individual assessments.")
            # Validate every frame size before the first receipt can be saved.
            frames = [(wire_json.dumps({"head": head, "query": object_value(q)}) + "\n").encode() for q in queries]
            if any(len(frame) > limit for frame in frames):
                raise ValueError(f"Each session request including its head and newline must fit {limit} bytes.")
            self.recheck()
            self.bridge.require_lab(self.directory)
            session = self.bridge.call(self.directory, "assess-session", executable=self.lab["nao"],
                                       input_bytes=b"".join(frames), timeout=25)
            return {"head": head, **session}
        if operation == "assess":
            validate(args, ("head", "request"), ("explain_warrants",))
            flags = ["--explain-warrants"] if enabled(args, "explain_warrants") else []
            return self.call("assess", identifier(args["head"]), data=object_value(args["request"]), tail=flags)
        if operation == "replay":
            validate(args, ("record_id",), ("head",))
            return self.call("replay", identifier(args["record_id"]), *options(args, ids=("head",)))
        if operation == "reassess":
            validate(args, ("record_id", "head"), ("at", "arguments", "budget", "byte_limit"))
            return self.call("reassess", identifier(args["record_id"]), "--head", identifier(args["head"]),
                             *repeated("--argument", identifiers(args.get("arguments", []))),
                             *options(args, ("at", "budget", "byte_limit")))
        if operation == "compute":
            validate(args, ("head", "policy", "record_id"), ("budget", "unit"))
            return self.call("science", "compute", identifier(args["head"]), identifier(args["policy"]),
                             identifier(args["record_id"]), *options(args, ("budget",), ("unit",)))
        if operation == "verify_execution":
            validate(args, ("head", "policy", "plan", "signature"), ("attribution",))
            head = identifier(args["head"])
            request = None
            if "attribution" in args:
                request = attribution_request(args["attribution"])
                if self.lab["search_head"] not in (None, head):
                    raise ValueError("Select the approved snapshot for the attribution check.")
            proof = self.call("verify-execution", head, *(identifier(args[k]) for k in ("policy", "plan", "signature")))
            if request is not None:
                proof = {**proof, "attribution": review_attribution(self, head, proof, request)}
            return proof
        if operation == "verify_disclosure":
            validate(args, ("head", "policy", "record_id", "signature"), ("budget",))
            return self.call("science", "verify-disclosure",
                             *(identifier(args[k]) for k in ("head", "policy", "record_id", "signature")),
                             *options(args, ("budget",)))
        if operation == "verify_signature":
            validate(args, ("head", "signature", "record_id", "role", "scope", "public_key"))
            result = self.call("verify", identifier(args["head"]), identifier(args["signature"]),
                               identifier(args["record_id"]), label(args["role"]), label(args["scope"]),
                               key(args["public_key"]))
            # The structured CLI returns Empty on successful verification.
            if result is not None:
                raise DeliveryError("Protocol returned an unexpected verification response.")
            return {"verification": "pass", "head": args["head"], "signature": args["signature"],
                    "record_id": args["record_id"], "role": args["role"], "scope": args["scope"],
                    "limits": "Signature checked with the supplied key. It cannot establish signing time, "
                              "independence or current authorization."}
        raise ValueError("Unknown Protocol assessment operation.")

    def inspect(self, view, args):
        if view == "revisit":
            validate(args, (*AT_POLICY, "record_id"), ("budget",))
            return self.call("science", "revisit", identifier(args["head"]), identifier(args["policy"]),
                             identifier(args["record_id"]), *options(args, ("budget",)))
        if view == "inventory":
            validate(args, ("head", "budget"), ("filter", "after"))
            page = inventory_page(self.call, identifier(args["head"]), number(args["budget"]), after=cursor(args),
                                  predicate=object_value(args["filter"]) if "filter" in args else None)
            page["limited_coverage"] = limited_page(page, args)
            return page
        if view in ("custody_inventory", "custody_verify"):
            from custody import inspect_page
            return inspect_page(self, view, args)
        if view == "refs":
            collection = args.get("collection", "records")
            validate(args, ("names",), ("collection", "at_head", "purpose"))
            if collection not in ("records", "local", "snapshots", "receipts"):
                raise ValueError("Select records, local, snapshots or receipts.")
            names = [label(v) for v in sequence(args["names"])]
            if not names or ("at_head" in args or "purpose" in args) and collection != "records":
                raise ValueError("Select names. Only record references take an inventory and purpose.")
            if collection == "records":
                flags = ["--head", label(args.get("at_head", "@"))]
                if "purpose" in args:
                    flags.extend(("--purpose", label(args["purpose"])))
            else:
                flags = ["--" + collection]
            return {"ids": self.call("refs", *flags, *names)}
        if view == "tips":
            validate(args, ("source",))
            return {"heads": self.call("history", "--tips", label(args["source"]))}
        if view == "custody_head":
            validate(args, ("head",), ("manifest",))
            extra = ["--manifest"] if enabled(args, "manifest") else []
            return self.call("custody", "head", identifier(args["head"]), *extra)
        if view == "custody_receipt":
            validate(args, ("record_id",))
            return self.call("custody", "receipt", identifier(args["record_id"]))
        if view == "archive":
            validate(args, optional=("project", "lab"))
            self.active_destination(args)
            status = self.call("status")
            # The logical destination identifies the inventory for this turn.
            # An archive file path does not authorize direct storage access.
            return {"archive": status["archive"], "project": self.binding["project_name"], "lab": self.lab["name"]}
        if view == "commands":
            validate(args, optional=("command",))
            path = [label(word) for word in label(args["command"]).split()] if "command" in args else []
            tree = self.call("describe", *path)
            if path:
                return tree
            return {"version": tree["version"], "specification_id": tree["specification_id"],
                    "commands": [{"command": " ".join(c["path"]), **c["operation"]}
                                 for c in tree["commands"] if c.get("operation")]}
        if view == "history":
            validate(args, optional=("record_id", "at_head", "after", "limit"))
            if "at_head" in args and "record_id" not in args:
                raise ValueError("Use at_head with a record ID or prefix.")
            flags = ["--record", label(args["record_id"])] if "record_id" in args else []
            if "at_head" in args:
                flags.extend(["--head", label(args["at_head"])])
            return self.call("history", *flags, *options(args, ("limit",)), *cursor(args))
        if view == "specification":
            validate(args, optional=("module", "resolve", "definition"))
            if "definition" in args:
                validate(args, ("definition",))
                name = label(args["definition"])
                definitions = self.call("specification", "--resolve")["schema"]["$defs"]
                if name not in definitions:
                    raise ValueError("Unknown definition in the installed specification.")
                return {"definition": name, "schema": definitions[name]}
            flags = ["--module", label(args["module"])] if "module" in args else []
            if enabled(args, "resolve"):
                flags.append("--resolve")
            return self.call("specification", *flags)
        head = identifier(args.get("head"))
        record = identifier(args.get("record_id"))
        required = ("head", "record_id")
        if view == "artifact":
            validate(args, required, ("byte_range", "encoding", "project", "lab", "project_only"))
            return artifact_view(self, head, record, args)
        if view == "record":
            validate(args, required)
            if record.startswith("1:1:"):
                raise ValueError("For a submitted source blob use view=artifact with head and record_id.")
            return {"record_id": record, "head": head, **self.call("show", head, record)}
        if view == "question":
            validate(args, required, ("policy", "budget", "readback_keys"))
            keys = [key(v) for v in sequence(args.get("readback_keys", []))]
            return self.call("question", record, "--head", head, *options(args, ("budget",), ("policy",)),
                             *repeated("--trusted-readback-key", keys))
        if view == "impact":
            validate(args, required, ("policy", "budget", "byte_limit"))
            request = {"view": view, **args}
            try:
                trace = self.call("impact", head, record, *options(args, ("budget", "byte_limit"), ("policy",)))
            except ProtocolError as error:
                raise ProtocolError({**error.failure, "request": request}) from error
            return {**trace, "request": request, "advisory": True,
                    "limited_coverage": bool(trace["frontier"] or trace.get("unscanned"))}
        if view == "explain":
            validate(args, required, ("budget", "depth", "after"))
            return self.call("explain", head, record, *options(args, ("budget", "depth")), *cursor(args))
        raise ValueError("Use record, question, impact or explain with an explicit head.")

    def run(self, name, args):
        self.recheck()
        if name == "capture_research":
            result = self.capture(args.pop("category"), args)
        elif name == "inspect_research" and args.get("view") == "capabilities":
            validate(args, ("view",), ("project", "lab"))
            self.active_destination(args)
            result = {"protocol": self.runtime, "archive_access": archive_access(self.lab)}
        elif name == "inspect_research" and args.get("view") == "study":
            from agent_study import inspect_study
            args.pop("view")
            result = inspect_study(self, args)
        elif name == "inspect_research" and args.get("view") in ("commands", "specification"):
            # The installed specification is independent of evidence permissions.
            result = self.inspect(args.pop("view"), args)
        else:
            runtime = require_protocol(self.bridge, self.lab)
            if name == "lookup_research":
                validate(args, ("search",), ("head", "at_head", "after", "scan", "require_index", "project", "lab"))
                if "at_head" in args and "head" in args:
                    raise ValueError("Select one search inventory.")
                head = identifier(args["head"]) if "head" in args else args.get("at_head", self.lab["search_head"])
                if not head:
                    raise ValueError("Select a head or use at_head='@' for the unique working tip.")
                query = object_value(args["search"])
                selector = query.get("filter")
                if "project" in args or "lab" in args:
                    target = self.active_destination(args)
                    if "project" in args:
                        scope = self.bridge.configured_snapshot(target)[1]
                        query = {**query, "filter": {"all": [{"scope": scope}, object_value(selector)]}}
                result = search_page(self.call, head, query, args.get("after"), selector=selector,
                                     scan=enabled(args, "scan"), require_index=enabled(args, "require_index"))
                result["limited_coverage"] = limited_page(result, args)
            elif name == "inspect_research":
                result = self.inspect(args.pop("view", "record"), args)
            elif name == "assess_research":
                result = self.assess(args.pop("operation"), args)
            elif name == "review_research":
                validate(args, ("request",))
                request = object_value(args["request"])
                result = self.call("review", data=request)
            elif name == "investigate_research":
                validate(args, QUERY, ("budget", "seal"))
                head, policy = identifier(args["head"]), identifier(args["policy"])
                seal = enabled(args, "seal")
                result = self.call("science", "investigate", head, policy, data=object_value(args["request"]),
                                   tail=options(args, ("budget",)))
                # The trace is Protocol's response. A workflow decision grants no execution authority.
                if seal and any(item["effect"] == "deposited" for item in self.reports):
                    try:
                        result["head"] = self.seal_decision(head, "Research decision")
                    except DeliveryError as error:
                        result["snapshot_error"] = error.failure if isinstance(error, ProtocolError) else str(error)
            elif name == "propose_research":
                validate(args, QUERY, ("seal",))
                if runtime["science"].get("generate", {}).get("command") != "propose":
                    raise DeliveryError("This Protocol does not advertise an experiment generator.")
                seal = enabled(args, "seal")
                request = object_value(args["request"])
                if seal and (type(request.get("limit")) is not int or not 1 <= request["limit"] <= SESSION_LIMIT):
                    raise ValueError(f"For inline readback select a proposal limit between one and {SESSION_LIMIT}.")
                result = self.call("propose", identifier(args["head"]), identifier(args["policy"]),
                                   data=request)
                if seal:
                    from agent_study import study_receipts
                    # Preserve the returned alternatives together. Nothing here selects a winner.
                    try:
                        plans = identifiers(result["proposals"])
                        trace = identifier(result["generation"])
                        head = self.capture("snapshot", {"source": "Generated alternatives", "roots": [trace, *plans]})["head"]
                        result["head"] = head
                        result["plans"] = {ref: self.call("show", head, ref) for ref in plans}
                        local = {ref: {"kind": "plan"} for ref, plan in result["plans"].items()
                                 if plan["kind"] == "plan" and plan["scope"] == self.binding["project"]}
                        study_receipts(self, head, local)
                    except DeliveryError as error:
                        result["readback_error"] = error.failure if isinstance(error, ProtocolError) else str(error)
            elif name == "compare_research":
                validate(args, (*QUERY, "controller_key"), ("rule", "seal"))
                if "rule" not in args:
                    raise ValueError("Select rule=defined-study for protected trials or evidence-comparison for "
                                     "named signed inputs. Never infer one from failure of the other.")
                rule = args["rule"]
                if rule not in ("defined-study", "evidence-comparison") or rule not in runtime["science"].get(
                        "comparison_rules", []):
                    raise DeliveryError(f"Protocol does not advertise comparison rule {str(rule)[:64]}.")
                seal = enabled(args, "seal")
                record = self.call("compare", identifier(args["head"]), "--policy", identifier(args["policy"]), "--rule", rule,
                                   data=object_value(args["request"]), tail=(key(args["controller_key"]),))
                # The decision is outside the input inventory. Sealing the full
                # local inventory for readback is an explicit caller choice.
                result = {"record_id": identifier(record), "rule": rule}
                if rule == "evidence-comparison":
                    result["limits"] = ("Signed inputs only. No controlled exposure, resource matching or "
                                        "independent trial is established by this comparison.")
                if seal:
                    from agent_study import study_receipts
                    try:
                        result["head"] = self.seal_decision(args["head"], "Registered comparison")
                        decision = result["decision"] = self.call("show", result["head"], record)
                        if (decision["kind"] == "derivation" and decision["scope"] == self.binding["project"]
                                and decision["fields"].get("rule") == rule):
                            try:
                                study_receipts(self, result["head"],
                                               {record: {"kind": "derivation", "comparison_rule": rule}})
                            except (OSError, sqlite3.Error):
                                result["receipt_error"] = ("Comparison saved. Local citation index unavailable. "
                                                           "Inspect the returned record at its head before retrying.")
                            else:
                                result["finding"] = {"references": [{"record_id": record, "relation": rule}]}
                    except DeliveryError as error:
                        result["readback_error"] = error.failure if isinstance(error, ProtocolError) else str(error)
            elif name == "exchange_research":
                from exchange import exchange
                result = exchange(self, args)
            else:
                raise ValueError("Unknown Protocol operation.")
        self.recheck()
        if self.reports and isinstance(result, dict):
            return {**result, "cli": self.reports}
        return result
