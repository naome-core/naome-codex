"""Resolve explicit file coordinates against the exact bytes selected by the agent."""

import hashlib
import re

from evidence import object_schema, pair

OFFSET = {"type": "integer", "minimum": 0}
POSITIVE = {"type": "integer", "minimum": 1}
FRAME = object_schema({
    "index": OFFSET,
    "first_byte": {**OFFSET, "description": "First data byte of frame zero."},
    "stride": {**POSITIVE, "description": "Bytes between frame starts."},
    "length": {**POSITIVE, "description": "Bytes of data per frame."},
}, ["index", "first_byte", "stride", "length"])
SELECTORS = {
    "lines": {**pair(POSITIVE), "description": "One-based inclusive UTF-8 lines with endings."},
    "quote": {"type": "string", "minLength": 1, "maxLength": 4096,
              "description": "Exact UTF-8. Use occurrence for repeats."},
    "byte_range": {**pair(OFFSET), "description": "Original bytes [start,end), zero-based."},
    "frame": {**FRAME, "description": "Zero-based fixed stride. No decoding."},
}
SELECTION_FIELDS = {
    **SELECTORS, "occurrence": {**POSITIVE, "description": "One-based exact quote match, counting overlaps."},
    "expected_sha256": {"type": "string", "pattern": "^[a-f0-9]{64}$",
                        "description": "Whole source digest."},
    "retain_file": {"type": "boolean", "description": "Keep full file if authorized."},
}


def checksum(raw):
    return hashlib.sha256(raw).hexdigest()


def source_revision(item):
    return item.get("root"), item.get("file"), item.get("commit"), item.get("source_sha256", item["sha256"])


def file_coverage(artifacts):
    """Report retained extents per source revision. Citations alone never select a path."""
    groups = {}
    for item in artifacts:
        revision = source_revision(item)
        size = item.get("source_bytes", item["bytes"])
        label = {key: item[key] for key in ("file", "root", "commit") if key in item}
        _, ranges = groups.setdefault(revision, ({**label, "source_bytes": size}, []))
        ranges.append(item["byte_range"] if item.get("retained") == "selection" else [0, size])
    files = []
    for info, ranges in groups.values():
        end, missing = 0, []
        size = info["source_bytes"]
        for start, stop in sorted(ranges):
            if start > end:
                missing.append([end, start])
            end = max(end, stop)
        if end < size:
            missing.append([end, size])
        files.append({**info, "missing_byte_ranges": missing})
    return files


def complete_source(parts, expected):
    """Join verified payloads only where they describe one full, consistent revision."""
    ranges = []
    revision = None
    for item, data in parts:
        identity = (source_revision(item), item.get("source_bytes", len(data)))
        if revision is None:
            revision = identity
        if identity != revision or identity[0][-1] != expected:
            raise ValueError("Select parts from the same file revision with its whole source SHA-256.")
        if item.get("retained") == "selection":
            start, end = coordinates(item.get("byte_range"), 0)
            if end - start != len(data):
                raise ValueError("An archived selection has inconsistent coordinates.")
        else:
            start = 0
        ranges.append((start, data))
    result = bytearray()
    for start, data in sorted(ranges):
        overlap = min(len(result) - start, len(data))
        if overlap < 0 or result[start:start + overlap] != data[:overlap]:
            raise ValueError("The selections leave a gap or conflict. Inspect each original range.")
        result.extend(data[overlap:])
    if not revision or len(result) != revision[1] or checksum(result) != expected:
        raise ValueError("The recovered bytes do not match the complete source length and SHA-256.")
    return result


def coordinates(value, minimum):
    if (not isinstance(value, list) or len(value) != 2
            or not all(type(v) is int and v >= minimum for v in value)):
        raise ValueError("Provide two integer file coordinates.")
    return value


def line_range(raw, lines):
    first, last = coordinates(lines, 1)
    if last < first:
        raise ValueError("The first line cannot follow the last.")
    raw.decode("utf-8")
    line, start = 1, 0
    for ending in re.finditer(rb"\r\n|\r|\n", raw):
        if line == last:
            return start, ending.end()
        line += 1
        if line == first:
            start = ending.end()
    if line == last and raw and not raw.endswith((b"\r", b"\n")):
        return start, len(raw)
    raise ValueError("Line selection extends beyond the source.")


def quote_range(raw, quote, occurrence):
    if not isinstance(quote, str) or not 1 <= len(quote) <= 4096:
        raise ValueError("Choose a nonempty UTF-8 quote of at most 4096 characters.")
    if type(occurrence) is not int or not 0 <= occurrence <= len(raw):
        raise ValueError("Select an existing, one-based quote occurrence.")
    raw.decode("utf-8")
    encoded = quote.encode("utf-8")
    start = -1
    for _ in range(occurrence or 1):
        start = raw.find(encoded, start + 1)
        if start < 0:
            raise ValueError("The exact quote occurrence is absent from the source.")
    if not occurrence and raw.find(encoded, start + 1) != -1:
        raise ValueError("The quote is ambiguous. Specify a one-based occurrence or a longer passage.")
    return start, start + len(encoded)


def frame_range(frame):
    if (not isinstance(frame, dict) or set(frame) != FRAME["properties"].keys()
            or any(type(v) is not int or v < FRAME["properties"][k]["minimum"] for k, v in frame.items())
            or frame["length"] > frame["stride"]):
        raise ValueError("Specify a zero-based frame index, first_byte, stride and positive length up to the stride.")
    start = frame["first_byte"] + frame["stride"] * frame["index"]
    return start, start + frame["length"]


def select_bytes(raw, artifact, spec, limit):
    if "expected_sha256" in spec and spec["expected_sha256"] != artifact["sha256"]:
        raise ValueError("The source SHA-256 differs from the requested revision.")
    choices = SELECTORS.keys() & spec.keys()
    if "occurrence" in spec and ("quote" not in choices or type(spec["occurrence"]) is not int or spec["occurrence"] < 1):
        raise ValueError("Use a one-based occurrence only with a quote.")
    if len(choices) > 1 or ("retain_file" in spec and (not choices or type(spec["retain_file"]) is not bool)):
        raise ValueError("Use one selection per artifact. Only set retain_file with a selection.")
    if not choices:
        return raw, artifact
    key, = choices
    if key == "lines":
        start, end = line_range(raw, spec[key])
    elif key == "quote":
        start, end = quote_range(raw, spec[key], spec.get("occurrence", 0))
    elif key == "frame":
        start, end = frame_range(spec[key])
    else:
        start, end = coordinates(spec[key], 0)
    if not 0 <= start < end <= len(raw):
        raise ValueError("Select a nonempty byte range inside the original file.")
    whole = spec.get("retain_file", False)
    if (len(raw) if whole else end - start) > limit:
        raise ValueError(f"The selected artifact exceeds {limit // 1024} KiB.")
    selected = raw[start:end]
    if artifact["media_type"].startswith("text/") or artifact["media_type"] == "application/json":
        selected.decode("utf-8")
    payload = raw if whole else selected
    # The source digest came from the same immutable bytes before selection.
    source_digest = artifact["sha256"]
    selection_digest = source_digest if start == 0 and end == len(raw) else checksum(selected)
    artifact.update(source_sha256=source_digest, source_bytes=len(raw), byte_range=[start, end],
                    selection_sha256=selection_digest, retained="file" if whole else "selection",
                    bytes=len(payload), sha256=source_digest if whole else selection_digest)
    if key in ("lines", "frame"):
        artifact[key] = spec[key]
    if key == "quote":
        artifact["occurrence"] = spec.get("occurrence", 1)
    return payload, artifact
