"""Supply authorized source bytes and preserve Protocol's pinned custody receipts."""

import tempfile
from pathlib import Path

import wire_json
from acquisition import MAX_SOURCE_BYTES, read_artifact_file
from protocol_cli import DeliveryError, ProtocolError, limited_page, valid_id, valid_ids
from protocol_tools import cursor, enabled, identifier, label, number, object_value, options, sequence, validate


def valid_member(item, profile):
    """Only records can carry a verified profile, interpretation or input selection."""
    if (not isinstance(item, dict) or type(item.get("interpreted")) is not bool
            or type(item.get("bytes")) is not int or item["bytes"] < 0
            or not valid_id(item.get("id")) or not valid_id(item.get("access"))):
        return False
    binding = item.get("verified_profile")
    if item["id"].startswith("1:1:"):
        return not item["interpreted"] and binding is None and item.get("inputs_selected") is None
    return (type(item.get("inputs_selected")) is bool and binding in (None, profile)
            and (not item["interpreted"] or binding == profile))


def inspect_page(protocol, view, args):
    """Read one bounded native page. Protocol owns grants, proofs and read-view cursors."""
    head = identifier(args.get("head"))
    if view == "custody_inventory":
        validate(args, ("head",), ("limit", "after"))
        page = protocol.call("custody", "inventory", head, *options(args, ("limit",)), *cursor(args))
        if (page.get("head") != head or type(page.get("limited")) is not bool
                or not valid_ids(page.get("ids")) or "limit" in args and len(page["ids"]) > args["limit"]
                or "after" in args and page.get("after") == args["after"]):
            raise DeliveryError("Protocol returned an invalid custody inventory page.")
        return {**page, "limited_coverage": limited_page(page, args)}

    validate(args, ("head", "request"), ("limit", "max_bytes", "max_steps"))
    request = object_value(args["request"])
    validate(request, ("members",), ("after",))
    members = request["members"]
    if not valid_ids(members) or not members:
        raise ValueError("Select distinct, complete member IDs for verification.")
    position = request.get("after")
    offset = 0
    if position is not None:
        validate(object_value(position), ("request", "offset"))
        identifier(position["request"])
        offset = position["offset"]
        if type(offset) is not int or not 0 < offset < len(members):
            raise ValueError("Resume verification with the previous after object.")
    limits = {k: args.get(k, default) for k, default in (("limit", 16), ("max_bytes", 64 * 1024**2), ("max_steps", 10000))}
    page = protocol.call("custody", "verify", head, data=request, tail=options(limits, limits))
    verified, missing = page.get("verified"), page.get("unavailable")
    profile = protocol.runtime["profile"]
    if (page.get("head") != head or not valid_id(page.get("request"), "1:1:")
            or position and page["request"] != position["request"]
            or not valid_ids(missing) or not isinstance(verified, list)
            or not all(valid_member(item, profile) for item in verified)):
        raise DeliveryError("Protocol returned an invalid member verification page.")
    # A proof page decides an exact slice, even if the next member exceeded the budget.
    decided = [item["id"] for item in verified] + missing
    end = offset + len(decided)
    after = {"request": page["request"], "offset": end} if end < len(members) else None
    if (not 0 < len(decided) <= limits["limit"] or sorted(decided) != sorted(members)[offset:end]
            or page.get("after") != after or after and type(page["after"]["offset"]) is not int):
        raise DeliveryError("Protocol did not confirm the requested member range.")
    used = page.get("used")
    if used is not None and (missing or not isinstance(used, dict) or any(
            type(used.get(k)) is not int or not 0 <= used[k] <= limits["max_" + k] for k in ("bytes", "steps"))):
        raise DeliveryError("Protocol returned inconsistent verification costs.")
    incomplete = any(item["id"].startswith("1:0:") and (not item["interpreted"] or not item["inputs_selected"])
                     for item in verified)
    return {**page, "limited_coverage": bool(position or after or used is None or incomplete),
            "limits": "Only this page at this head. Retain all gaps. Selecting inputs does not verify them. "
                      "Check original records, sources and corrections before relying on a claim."}


def capture(protocol, category, args):
    """These synchronous writes have their own Protocol retry boundary, including a committed prefix."""
    with tempfile.TemporaryDirectory(prefix="naome-capture-") as directory:
        root = Path(directory)
        artifacts = []

        def freeze(selection, limit=MAX_SOURCE_BYTES):
            raw, meta = read_artifact_file(protocol.bridge, protocol.binding, selection, file_limit=limit,
                                           read_limit=limit)
            path = root / str(len(artifacts))
            path.write_bytes(raw)
            artifacts.append(meta)
            return str(path)

        if category == "file":
            validate(args, ("artifact_file", "direct"), ("access",))
            flags = options(args, ids=("access",))
            limit = int(number(protocol.settings.get("max_transfer_bytes", 1024**3)))
            path = root / "input"
            with path.open("xb") as sink:
                _, artifact = read_artifact_file(protocol.bridge, protocol.binding, args["artifact_file"],
                                                 file_limit=limit, read_limit=limit, sink=sink)
            record = protocol.call("capture", "file", str(path), artifact["media_type"], *flags)
            return {"local_record": identifier(record), "artifact": artifact, "operation": "capture",
                    "direct": True, "pending_local": False}
        if category == "wire":
            validate(args, ("artifact_file",))
            record = protocol.call("wire", freeze(args["artifact_file"]))
            return {"local_record": identifier(record), "artifact": artifacts[0]}
        if category == "stream":
            validate(args, ("source", "parent", "stream", "artifact_file"), ("access", "append_at"))
            stream = identifier(args["stream"])
            path = freeze(args["artifact_file"])
            result = protocol.call("capture", "stream", label(args["source"]), stream, path,
                                   *options(args, ("append_at",), ("parent", "access")))
            if (result["stream"] != stream or result["sha256"] != artifacts[0]["sha256"]
                    or result["start_offset"] != args.get("append_at", 0)
                    or result["end_offset"] != result["start_offset"] + Path(path).stat().st_size):
                raise DeliveryError("Unconfirmed stream range. Inspect custody before repeating the same request.")
            return {**result, "artifact": artifacts[0]}
        linear = enabled(args, "linear")
        if "batch" in args:
            validate(args, ("source", "batch"), ("parent", "linear"))
            members = sequence(args["batch"])
            limits = protocol.runtime["archive"]["custody"]
            if not 1 <= len(members) <= limits["members"]:
                raise ValueError(f'Select between 1 and {limits["members"]} custody members.')
            remaining = MAX_SOURCE_BYTES if len(members) == 1 else limits["batch_bytes"]
            batch = []
            for entry in members:
                validate(object_value(entry), ("id", "access", "artifact_file"), ("position",))
                path = Path(freeze(entry["artifact_file"], remaining))
                remaining -= path.stat().st_size
                batch.append({"id": identifier(entry["id"]), "access": identifier(entry["access"]),
                              "position": entry.get("position"), "file": path.name})
            manifest = root / "batch.json"
            manifest.write_text(wire_json.dumps(batch), encoding="utf-8")
            flags = [str(manifest), *options(args, ids=("parent",))]
        else:
            validate(args, ("source", "artifact_file"), ("expected", "access", "parent", "record_wire", "linear"))
            if linear and "expected" not in args and "expected_sha256" not in object_value(args["artifact_file"]):
                raise ValueError("Pin a linear import with expected or artifact_file.expected_sha256.")
            flags = ["--file", freeze(args["artifact_file"]), *options(args, ids=("parent", "expected", "access"))]
            if enabled(args, "record_wire"):
                flags.append("--record")
        if linear:
            flags.append("--linear")
        try:
            result = protocol.call("custody", "append", label(args["source"]), *flags)
        except ProtocolError:
            raise
        except DeliveryError as error:
            if not linear:
                raise
            raise DeliveryError(f"{error} Import unconfirmed. Keep the files and retry the identical batch "
                                "only from its original parent.") from error
        if (not isinstance(result, dict) or not valid_id(result.get("head"), "1:1:")
                or type(result.get("sequence")) is not int
                or result["sequence"] < 1):
            raise DeliveryError("Unconfirmed custody checkpoint. Preserve the original files and parent.")
        if linear and (not valid_id(result.get("batch"), "1:1:")
                       or type(result.get("replayed")) is not bool or type(result.get("submitted")) is not int
                       or result["submitted"] != len(artifacts) or type(result.get("added")) is not int
                       or not 0 <= result["added"] <= len(artifacts) or result["replayed"] and result["added"]):
            raise DeliveryError("Unconfirmed import receipt. Retry the same batch from its original parent.")
        return {**result, "artifacts": artifacts}
