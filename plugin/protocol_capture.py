"""Queue an explicit native input without adding host fields to its identity."""

import hashlib
import json

from journal import insert_entry, prior_entry
from protocol_cli import DeliveryError, ProtocolError
from research_privacy import check_research_bytes


def archive_access(lab):
    return bool(lab and isinstance(lab.get("protocol"), dict) and lab["protocol"].get("archive_access") is True)


def check_configuration(bridge):
    if not bridge.configuration_current():
        raise DeliveryError("The lab configuration changed. Inspect the destination before retrying.")


def require_protocol(bridge, lab):
    if not archive_access(lab):
        raise DeliveryError("This operation needs protocol.archive_access on the selected lab. "
                            "Scoped reads and local capture remain available.")
    return bridge.capabilities(lab["path"], lab["nao"])


def enqueue_native(protocol, operation, payload, *, media_type=None, access=None):
    bridge, db, binding = protocol.bridge, protocol.db, protocol.binding
    if not archive_access(protocol.lab):
        raise DeliveryError("Native capture requires protocol.archive_access on the selected lab.")
    check_research_bytes(bridge, binding, payload)
    session = binding["session"]
    fields = {"codex_turn": binding["turn"], "operation": operation, "access": access,
              "media_type": media_type, "sha256": hashlib.sha256(payload).hexdigest()}
    envelope = json.dumps({"fields": fields, "inputs": []}, sort_keys=True)
    event = "protocol:" + hashlib.sha256(envelope.encode()).hexdigest()
    with db:
        db.execute("BEGIN IMMEDIATE")
        protocol.recheck()
        existing = prior_entry(db, session, event)
        offset = existing["offset"] if existing else insert_entry(db, session, event, envelope, payload=payload)
    bridge.retry_pending(db, binding)
    result = bridge.archive(db, binding, offset, budget=10)
    result.pop("document")
    if result.get("local_rejection"):
        raise ProtocolError(json.loads(result["local_rejection"]))
    return {"operation": operation, "offset": offset, **result}


def deliver_native(bridge, binding, lab, row, timeout):
    require_protocol(bridge, lab)
    fields = json.loads(row["document"])["fields"]
    payload = row["payload"]
    operation = fields["operation"]
    if (operation not in ("put", "capture", "blob") or payload is None
            or hashlib.sha256(payload).hexdigest() != fields["sha256"]):
        raise DeliveryError("The queued Protocol input is incomplete.")
    check_research_bytes(bridge, binding, payload)
    return deposit(bridge, lab, operation, payload, timeout, media_type=fields["media_type"], access=fields["access"])


def deposit(bridge, lab, operation, payload, timeout, *, media_type=None, access=None):
    """Confirm the negotiated write once, after the caller has checked its own authority and bytes."""
    # Discovery can outlive a permission change. Check again immediately before writing.
    bridge.capabilities(lab["path"], lab["nao"])
    check_configuration(bridge)
    tail = [media_type] if operation == "capture" else []
    if access:
        tail.extend(["--access", access])
    command = ("capture", "file") if operation == "capture" else (operation,)
    result = bridge.call(lab["path"], *command, executable=lab["nao"], input_bytes=payload,
                         after_input=tail, timeout=timeout)
    return result["id"] if operation == "blob" else result
