"""Verify a linked Protocol payload before returning bounded source bytes to the agent."""

import base64
import tempfile
from pathlib import Path

from acquisition import MAX_ARTIFACT_BYTES
from protocol_capture import archive_access
from protocol_cli import DeliveryError
from routing import SharedLab, project_only
from source_ranges import checksum, coordinates

INLINE_BYTES = 8192


def submitted_blob(protocol, head, record, scope):
    """Resolve a native study source only against its authorized submission receipt."""
    shared = SharedLab(protocol.bridge, protocol.binding, head=head,
                       project_only=scope == protocol.binding["project"])
    rows = protocol.db.execute(
        "SELECT b.project, json_extract(e.document,'$.fields.sha256') FROM entry e JOIN binding b USING(session) "
        "WHERE b.lab=? AND e.record=? AND e.event GLOB 'protocol:*' "
        "AND json_extract(e.document,'$.fields.operation')='blob'", (protocol.directory, record))
    hashes = {digest for project, digest in rows if project in shared.targets and scope in (None, project)}
    if len(hashes) != 1:
        raise ValueError("Select a source blob submitted in an authorized project at this snapshot.")
    with tempfile.TemporaryDirectory(prefix="naome-study-") as directory:
        path = Path(directory) / "source"
        protocol.call("show", head, record, "--output", str(path))
        with path.open("rb") as stream:
            raw = stream.read(MAX_ARTIFACT_BYTES + 1)
    if len(raw) > MAX_ARTIFACT_BYTES:
        raise ValueError("Use an authorized file export for larger material.")
    digest, = hashes
    if checksum(raw) != digest:
        raise DeliveryError("The study source differs from its submitted digest.")
    return raw, {"bytes": len(raw), "sha256": digest, "source": "protocol_blob"}


def artifact_view(protocol, head, record, args):
    encoding = args.get("encoding", "auto")
    if encoding not in ("auto", "utf-8", "base64", "digest"):
        raise ValueError("Use auto, utf-8, base64 or digest for artifact inspection.")
    result, raw, window = verified_payload(protocol, head, record, args)
    return inline_payload(result, raw, window, args, encoding)


def verified_payload(protocol, head, record, args):
    """Use the same pinned read and integrity checks for display and explicit file recovery."""
    # Origin labels on a recall hit are assertions about the active archive.
    # They never redirect a native command to another project's destination.
    if project_only(args):
        args = {**args, "project": protocol.binding["project_name"]}
    if "project" in args or "lab" in args:
        bridge, binding = protocol.bridge, protocol.binding
        target = bridge.read_destination(binding, args)
        if target["lab"] != protocol.directory:
            raise ValueError("The cited source must belong to the selected lab.")
        if target["project"] != binding["project"]:
            peer = bridge.configured_lab(target)
            if (target["project"] not in bridge.shared_lab(binding).targets or not archive_access(peer)
                    or peer["search_head"] not in (None, head)):
                raise ValueError("The cited source needs a participating project and an authorized snapshot.")
    if record.startswith("1:1:"):
        raw, artifact = submitted_blob(protocol, head, record, target["project"] if "project" in args else None)
        result = {"head": head, "record_id": record, "artifact": artifact, "payload_sha256_verified": True}
        return result, raw, [0, len(raw)]
    doc = protocol.call("show", head, record)
    if "project" in args and doc["scope"] != target["project"]:
        raise ValueError("The cited occurrence belongs to a different project scope.")
    artifact = doc["fields"].get("artifact")
    if not isinstance(artifact, dict) or not any(
            edge["role"] == "payload" and edge["target"] == artifact.get("descriptor") for edge in doc["inputs"]):
        raise ValueError("Select the source occurrence that links to its archived file descriptor.")
    size = artifact.get("bytes")
    if type(size) is not int or not 0 <= size <= MAX_ARTIFACT_BYTES:
        raise ValueError("Use an authorized file export for larger material.")
    # Recover the entire bounded artifact even for a short display range. Never
    # read a workspace path or trust a file name supplied by an archive.
    with tempfile.TemporaryDirectory(prefix="naome-readback-") as directory:
        path = Path(directory) / "payload"
        count = protocol.call("recover", "file", head, artifact["descriptor"], str(path), "--bytes", str(size))
        with path.open("rb") as stream:
            raw = stream.read(size + 1)
    if count != size or len(raw) != size or (digest := checksum(raw)) != artifact.get("sha256"):
        raise DeliveryError("The recovered payload differs from the cited length or digest.")
    window = [0, size]
    if "byte_range" in artifact:
        start, end = coordinates(artifact["byte_range"], 0)
        if artifact.get("retained") == "file":
            if end > size or digest != artifact.get("source_sha256") or artifact.get("source_bytes") != size:
                raise DeliveryError("The recorded source revision is inconsistent.")
            window = [start, end]
        elif (artifact.get("retained") != "selection" or end - start != size
              or type(artifact.get("source_bytes")) is not int or end > artifact["source_bytes"]):
            raise DeliveryError("The recorded source extent is inconsistent.")
        if end <= start:
            raise DeliveryError("The cited selection does not match the stored bytes.")
        selection_digest = digest if window == [0, size] else checksum(raw[slice(*window)])
        if selection_digest != artifact.get("selection_sha256"):
            raise DeliveryError("The cited selection does not match the stored bytes.")
    result = {"head": head, "record_id": record, "artifact": artifact, "payload_sha256_verified": True,
              "entire_source_archived": artifact.get("retained") != "selection"}
    return result, raw, window


def inline_payload(result, raw, window, args, encoding):
    if "byte_range" in args:
        window = coordinates(args["byte_range"], 0)
        if not 0 <= window[0] < window[1] <= len(raw):
            raise ValueError(f"Request a nonempty byte range inside the stored payload ({len(raw)} bytes). "
                             f"Use [start,end) relative to this payload, at most {INLINE_BYTES} bytes per response.")
    if encoding == "digest":
        return result
    if window[1] - window[0] > INLINE_BYTES:
        return {**result, "inline_limit": INLINE_BYTES, "next_action": "select_payload_byte_range",
                "full_file": "For an authorized local copy use exchange_research with operation=recover, "
                             "head, parts=[all source IDs], expected_sha256 and a new filename in file."}
    selected = raw[slice(*window)]
    result["payload_byte_range"] = window
    if encoding != "base64":
        try:
            text = selected.decode("utf-8")
        except UnicodeDecodeError:
            if encoding == "utf-8":
                raise ValueError("The display range is not UTF-8. Adjust the range or request base64.") from None
        else:
            if encoding == "utf-8" or "\0" not in text:
                return {**result, "encoding": "utf-8", "content": text}
    return {**result, "encoding": "base64", "content": base64.b64encode(selected).decode("ascii")}
