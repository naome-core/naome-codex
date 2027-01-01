"""Local-only .nao exchange. Inspect and replay the very bytes being handed off."""

import os
import re
import stat
import tempfile
from pathlib import Path

from acquisition import MAX_RETAINED_BYTES, MAX_SOURCES, open_workspace_file
from artifact_view import verified_payload
from local_paths import exchange_path
from protocol_cli import DeliveryError, ProtocolError, inventory_page, limited_page
from protocol_tools import (
    REQUEST, FLAG, HEAD, IDENTIFIER, IDENTIFIERS, NAME, NUMBER, cursor, enabled, identifier, identifiers, label, number,
    object_value, options, repeated, sequence, validate,
)
from research_privacy import check_source_name, stage_research_bytes
from source_ranges import SELECTION_FIELDS, complete_source

EXCHANGE_FIELDS = {
    "operation": {"enum": ["preview", "extract", "open", "merge", "join", "recover", "show", "trace", "project"]},
    **HEAD, "heads": IDENTIFIERS, "expected_head": IDENTIFIER,
    "sources": {"type": "array", "minItems": 1, "items": {"type": "object",
                "properties": {"file": NAME, "expected_head": IDENTIFIER, "receipts": IDENTIFIERS},
                "required": ["file", "expected_head"], "additionalProperties": False},
                "description": "Ordered .nao files with independent pins for merge or trace. Receipts for merge only."},
    "signer": NAME, "selection": REQUEST, "registered": FLAG, "access": IDENTIFIER,
    "corrections": FLAG, "trace_budget": NUMBER,
    "file": {**NAME, "description": "A filename in the lab exchange directory. Use .nao for archives."},
    "roots": IDENTIFIERS, "omit": IDENTIFIERS, "members": IDENTIFIERS, "full": FLAG,
    "receipts": {**IDENTIFIERS, "maxItems": 16, "description": "Verify these replays inside the selected .nao."},
    "after": {**NAME, "description": "Read the next disclosure page with the same preview or open selection."},
    "budget": {"type": "integer", "minimum": 1, "maximum": 32,
               "description": "Protocol discovery budget per disclosure page. Defaults to 32."},
    "allow_partial": FLAG, "max_bytes": NUMBER, "max_steps": NUMBER,
    "stream": IDENTIFIER, "offset": NUMBER, "descriptor": IDENTIFIER, "bytes": NUMBER, "record_id": IDENTIFIER,
    "parts": {**IDENTIFIERS, "minItems": 1, "maxItems": MAX_SOURCES, "uniqueItems": True,
              "description": "Recover one file from source occurrence IDs or one submitted blob at head. "
                             "Up to 2 MiB in total. Use expected_sha256 and file instead of descriptor and bytes."},
    "expected_sha256": SELECTION_FIELDS["expected_sha256"],
    "project": {**NAME, "description": "For parts only. Defaults to the active project."},
    "project_only": {**FLAG, "description": "For parts in this project only. Omit project."},
}
LIMITS = ("max_bytes", "max_steps")


def directory(protocol):
    path = exchange_path(protocol.lab)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path.resolve(strict=True)


def filename(value, *, archive=True):
    if (not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,126}[a-zA-Z0-9]", value)
            or re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)", value.split(".")[0])
            or value.lower().endswith(".nao") != archive):
        raise ValueError("Use a plain local filename with .nao reserved for exchange archives.")
    return value


def stage(protocol, source, path, limit):
    # A caller can replace an incoming file between open and merge. Work on
    # one private copy, bounded independently of the logical Protocol budget.
    if source.is_symlink() or not source.is_file():
        raise ValueError("Choose a regular file in the lab exchange directory.")
    check_source_name(source.name)
    with os.fdopen(open_workspace_file(source.parent, source), "rb") as reader, path.open("xb") as writer:
        info = os.fstat(reader.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("Invalid archive or incoming file exceeds the lab transfer limit.")
        stage_research_bytes(protocol.bridge, protocol.binding, reader, writer, info.st_size, opaque=True)


def verify(protocol, path, head, member_flags, receipts, limits):
    checked = protocol.call("open", head, *member_flags, *limits, database=path)
    if checked.get("head") != head:
        raise DeliveryError("Protocol returned an unexpected archive identity.")
    replays = []
    for receipt in receipts:
        try:
            replay = protocol.call("replay", receipt, "--head", head, database=path)
            replays.append({"receipt": receipt, **{k: replay[k] for k in (
                "matches", "coverage_reasons", "verification", "assessment_scope") if k in replay}})
        except ProtocolError as error:
            replays.append({"receipt": receipt, "error": error.failure})
    return {"verification": checked, "replays": replays}


def preview(protocol, path, head, args, checked):
    # Report what the recipient can inspect, including host metadata names.
    budget = args.get("budget", 32)
    if type(budget) is not int or not 1 <= budget <= 32:
        raise ValueError("Choose a disclosure page budget from 1 to 32.")
    if checked["point_read"]:
        # A point grant authorizes only the named members. There is no
        # discoverable snapshot in this file. Page the verified request itself.
        members = sorted(set(args["members"]))
        if "after" in args:
            pin, _, last = label(args["after"]).partition("/")
            if pin != head or last not in members:
                raise ValueError("Continue with the same member selection.")
            members = members[members.index(last) + 1:]
        page = {"ids": members[:budget], "limited": bool(checked["omitted"]),
                "after": head + "/" + members[budget - 1] if len(members) > budget else None}
    else:
        page = inventory_page(lambda *a: protocol.call(*a, database=path), head, budget,
                              after=cursor(args))
    records = []
    for record in page["ids"]:
        try:
            doc = protocol.call("show", head, record, database=path)
        except ProtocolError:
            records.append({"id": record, "readable": False})
        else:
            records.append({"id": record, "scope": doc["scope"], "kind": doc["kind"],
                            "subject": doc["subject"], "fields": sorted(doc["fields"])})
    return {"records": records, "after": page["after"], "limited": page["limited"],
            "limited_coverage": bool(not checked["complete"] or limited_page(page, args)
                                     or any(r.get("readable") is False for r in records)),
            "inventory_metadata_visible": True}


def publish_local(path, dest):
    try:
        os.link(path, dest)  # Atomic, no replacement of existing files.
    except FileExistsError as error:
        raise ValueError("Choose a new exchange filename.") from error


def recover_source(protocol, args):
    validate(args, ("head", "parts", "expected_sha256", "file"), ("project", "project_only"))
    head = identifier(args["head"])
    parts = identifiers(args["parts"])
    if not 1 <= len(parts) <= MAX_SOURCES or len(set(parts)) != len(parts):
        raise ValueError(f"Select between one and {MAX_SOURCES} distinct source occurrence IDs.")
    digest = args["expected_sha256"]
    if not isinstance(digest, str) or not re.fullmatch(SELECTION_FIELDS["expected_sha256"]["pattern"], digest):
        raise ValueError("Provide the complete source SHA-256.")
    name = filename(args["file"], archive=False)
    if "project" not in args and not enabled(args, "project_only"):
        args = {**args, "project_only": True}
    sources = []
    available = MAX_RETAINED_BYTES
    for record in parts:
        result, raw, _ = verified_payload(protocol, head, record, args)
        available -= len(raw)
        if available < 0:
            raise ValueError("Recover up to 2 MiB of verified parts at once.")
        sources.append((result["artifact"], raw))
    raw = complete_source(sources, digest)
    protocol.recheck()
    dest = directory(protocol) / name
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".naome-") as tmp:
        path = Path(tmp) / "source"
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb") as stream:
            stream.write(raw)
        protocol.recheck()
        publish_local(path, dest)
    return {"file": str(dest), "head": head, "parts": parts, "bytes": len(raw), "sha256": digest}


def replay_ids(args):
    receipts = identifiers(args.get("receipts", []))
    if len(receipts) > 16:
        raise ValueError("Check at most 16 receipts per source.")
    return receipts


def incoming(protocol, operation, args, limits):
    """Use one frozen copy of each file for verification and Protocol's atomic merge or trace."""
    merge = operation == "merge"
    validate(args, ("sources",), (*LIMITS, "members", "allow_partial") if merge
             else ("record_id", "corrections", "trace_budget"))
    sources = sequence(args["sources"])
    if not sources:
        raise ValueError("Provide at least one pinned archive.")
    members = []
    if "members" in args:
        if len(sources) != 1 or not args["members"]:
            raise ValueError("Point reads require one source and an explicit member list.")
        members = repeated("--member", identifiers(args["members"]))
    root = directory(protocol)
    remaining = int(number(protocol.settings.get("max_transfer_bytes", 1024**3)))
    partial = enabled(args, "allow_partial")
    flags, checked, federation = [], [], []
    with tempfile.TemporaryDirectory(dir=root, prefix=".naome-") as tmp:
        for index, source in enumerate(sources):
            validate(object_value(source), ("file", "expected_head"), ("receipts",) if merge else ())
            head = identifier(source["expected_head"])
            path = Path(tmp) / f"source-{index}.nao"
            stage(protocol, root / filename(source["file"]), path, remaining)
            remaining -= path.stat().st_size
            if not merge:
                federation.append({"head": head, "db": str(path)})
                continue
            result = verify(protocol, path, head, members, replay_ids(source), limits)
            checked.append({"source_index": index, "file": source["file"], **result})
            reason = impediment(result, partial)
            if reason:
                return {"completed": False, "reason": reason, "source_index": index, "sources": checked}
            flags.extend(("--source", str(path), head))
        if not merge:
            flags = [identifier(args["record_id"])]
            if enabled(args, "corrections"):
                flags.append("--corrections")
            if "trace_budget" in args:
                flags.extend(("--budget", number(args["trace_budget"])))
            return protocol.call("custody", "trace", data=federation, tail=flags)
        return {"sources": checked, "merge": protocol.call("merge", *flags, *members, *limits), "completed": True}


def impediment(result, allow_partial):
    if any(r.get("matches") is not True for r in result["replays"]):
        return "replay_not_verified"
    if not result["verification"]["complete"] and not allow_partial:
        return "partial_archive"


def project(protocol, args):
    """Sign only a named selection or an explicitly requested registered disclosure."""
    validate(args, ("head", "record_id", "signer", "file"), ("selection", "registered", "access"))
    if ("selection" in args) == enabled(args, "registered"):
        raise ValueError("Provide one DisclosureSelection or request a registered projection.")
    selection = object_value(args["selection"]) if "selection" in args else None
    key, role, scope = protocol.signer(args["signer"])
    expected = "projection" if selection is None else "selected-fields"
    if role != expected or selection is not None and selection.get("scope") != scope:
        raise ValueError("The disclosure is outside the configured signing role or scope.")
    head, ref = identifier(args["head"]), identifier(args["record_id"])
    receipt = protocol.call("show", head, ref)
    claims = [edge["target"] for edge in receipt["inputs"] if edge["role"] == "claim"]
    if (receipt["kind"] != "assessment" or len(claims) != 1
            or protocol.call("show", head, claims[0])["scope"] != scope):
        raise ValueError("Select an assessment of a claim in the signer's scope.")
    output = directory(protocol) / filename(args["file"])
    flags = options(args, ids=("access",))
    if selection is not None:
        flags.append("--select")
    try:
        result = protocol.call("project", head, ref, key, str(output), *flags, data=selection)
    except ProtocolError as error:
        # Keep key paths out of diagnostics. A committed mapping or output may already exist.
        raise ProtocolError({k: error.failure[k] for k in ("code", "status", "effect", "next_action", "retry")
                             if k in error.failure}) from error
    return {"file": str(output), **result}


def exchange(protocol, args):
    operation = args.pop("operation")
    limits = options(args, LIMITS)
    if operation == "project":
        return project(protocol, args)
    if operation in ("merge", "trace"):
        return incoming(protocol, operation, args, limits)
    if operation == "join":
        validate(args, ("heads",), LIMITS)
        heads = identifiers(args["heads"])
        if not heads:
            raise ValueError("Select the exact local or merged snapshots to join.")
        return {"head": protocol.call("join", *heads, *limits)}
    if operation == "recover":
        if "parts" in args:
            return recover_source(protocol, args)
        stream = "stream" in args
        validate(args, ("head", "bytes", "file", *(("stream", "offset") if stream else ("descriptor",))))
        output = directory(protocol) / filename(args["file"], archive=False)
        head, size = identifier(args["head"]), number(args["bytes"])
        if int(size) > int(number(protocol.settings.get("max_transfer_bytes", 1024**3))):
            raise ValueError("Recovery exceeds the lab transfer limit.")
        flags = (("stream", head, identifier(args["stream"]), number(args["offset"]), size) if stream else
                 ("file", "--bytes", size, head, identifier(args["descriptor"])))
        return {"file": str(output), "recovery": protocol.call("recover", *flags, str(output))}
    if operation == "show":
        validate(args, ("head", "record_id", "file"))
        output = directory(protocol) / filename(args["file"], archive=False)
        protocol.call("show", identifier(args["head"]), identifier(args["record_id"]), "--output", str(output))
        return {"file": str(output), "head": args["head"], "record_id": args["record_id"], "bytes": output.stat().st_size}
    if operation not in {"preview", "extract", "open"}:
        raise ValueError("Unknown exchange operation.")
    outbound = operation in {"preview", "extract"}
    head_key = "head" if outbound else "expected_head"
    required = (head_key,) if operation == "preview" else (head_key, "file")
    optional = [*LIMITS, "members", "receipts"]
    if outbound:
        optional.extend(["roots", "omit", "full"])
    if operation == "extract":
        optional.append("allow_partial")
    else:
        optional.extend(["after", "budget"])
    validate(args, required, optional)
    head = identifier(args[head_key])
    full = enabled(args, "full")
    allow_partial = enabled(args, "allow_partial")
    receipts = replay_ids(args)
    selection = []
    for name, flag in (("members", "--member"), ("roots", "--root"), ("omit", "--omit")):
        if name in args:
            values = identifiers(args[name])
            if not values or selection or full:
                raise ValueError("Select one nonempty disclosure mode.")
            selection = repeated(flag, values)
    if outbound and not selection and not full:
        raise ValueError("Specify roots, omit, members or explicit full disclosure.")
    members = selection if "members" in args else []
    root = directory(protocol)
    dest = root / filename(args["file"]) if "file" in args else None
    with tempfile.TemporaryDirectory(dir=root, prefix=".naome-") as tmp:
        path = Path(tmp) / "exchange.nao"
        if outbound:
            protocol.call("extract", head, str(path), *selection, *limits)
        else:
            limit = protocol.settings.get("max_transfer_bytes", 1024**3)
            stage(protocol, dest, path, int(number(limit)))
        result = verify(protocol, path, head, members, receipts, limits)
        if operation in ("preview", "open"):
            result["disclosure"] = preview(protocol, path, head, args, result["verification"])
            return result
        reason = impediment(result, allow_partial)
        if reason:
            return {**result, "completed": False, "reason": reason}
        protocol.recheck()
        publish_local(path, dest)
        return {**result, "completed": True, "file": str(dest)}
