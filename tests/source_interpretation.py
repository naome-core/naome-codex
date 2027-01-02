"""Check byte-level provenance across Codex capture and Protocol-defined interpretation."""

import hashlib
import tempfile
from pathlib import Path

from integration import NAO, instrument_cli
from native_lab import Lab, link


def assessment_session(lab, head, queries, assessments):
    def batch(requests, error=False):
        return lab.assess("assess_session", head=head, requests=requests, error=error)

    capabilities = lab.tool("inspect_research", view="capabilities")["protocol"]
    limit = capabilities["cli"]["session_request_bytes"]
    before = lab.cli("status")
    for bad in ([], [queries[0]] * 9, [queries[0], None], [queries[0], {"oversized": "é" * limit}]):
        assert batch(bad, error=True)
    assert lab.cli("status") == before
    mixed = batch([queries[0], {"unknown": True}, queries[2], queries[4]])
    assert mixed["head"] == head and not mixed["unconfirmed"] and "stream_error" not in mixed
    assert mixed["receipts_saved"] == 3 and mixed["rejected"] == 1
    first, error, second, third = mixed["frames"]
    assert error["failure"]["effect"] == "none" and error["failure"]["status"] == "failed"
    for frame, i in zip((first, second, third), (0, 2, 4)):
        assert frame["data"]["id"] == assessments[i]["id"]
        assert frame["data"]["receipt"] == assessments[i]["receipt"]
        assert frame["cli"]["status"] == assessments[i]["cli"][0]["status"]
        assert frame["cli"]["effect"] == "receipt_saved"
    # Truncate a real CLI session after a valid first result. The second
    # receipt may also exist. Its missing acknowledgment must stay visible.
    mock = instrument_cli(lab.root / "interrupted.py",
                          "import sys, subprocess\n"
                          "if 'assess-session' in sys.argv:\n"
                          f"    out = subprocess.check_output([{str(NAO)!r}, *sys.argv[1:]], input=sys.stdin.buffer.read())\n"
                          "    sys.stdout.buffer.write(out.split(b'\\n')[0] + b'\\n{')\n"
                          "    sys.exit(1)\n")
    lab.save(executable=mock)
    interrupted = batch([queries[0], queries[1]])
    assert interrupted["frames"] == [first] and interrupted["stream_error"] and interrupted["unconfirmed"] == 1
    lab.save()


def detector(root):
    lab = Lab(root, "camera")
    raw = b"Y8\n" + bytes([40, 190, 218, 0, 0, 241])
    (lab.workspace / "frames.raw").write_bytes(raw)
    lab.approve_opaque(raw)
    lab.approve_opaque(raw[5:7])
    lab.save()
    question = lab.put("question", {"title": "Is the first sample in frame one above 190?"})
    source = {"file": "frames.raw", "media_type": "application/octet-stream",
              "frame": {"index": 1, "first_byte": 3, "stride": 2, "length": 2}}
    full = lab.capture("file", artifact_file={**source, "retain_file": True})
    excerpt = lab.capture("file", artifact_file=source)
    assert full["artifact"]["byte_range"] == excerpt["artifact"]["byte_range"] == [5, 7]
    assert full["artifact"]["source_sha256"] == hashlib.sha256(raw).hexdigest()
    assert full["artifact"]["selection_sha256"] == excerpt["artifact"]["sha256"]
    assert full["local_record"] != excerpt["local_record"]

    # All scientific semantics come from the supplied definitions and the
    # receiver's admission. The host chooses only the bytes to preserve.
    dimension = lab.define({"type": "dimension", "powers": []})
    count = lab.define({"type": "quantity"}, [link("dimension", dimension)])
    level = lab.define({"type": "unit", "symbol": "Y", "factor": [1, 1]}, [link("quantity", count)])
    samples = lab.define({"type": "sequence"}, [link("item-type", count)])
    parse = lab.define({"type": "method", "parameters": ["samples"], "requires": [3], "steps": [
        {"op": "input", "name": "samples"}, {"op": "length", "sequence": 0},
        {"op": "constant", "value": [2, 1]}, {"op": "equal", "left": 1, "right": 2},
        {"op": "at", "sequence": 0, "index": 0},
    ]}, [link("parameter", samples, "samples"), link("result-kind", count, "1"),
         link("unit", level, "2"), link("result-type", count)])
    rule = lab.define({"type": "rule", "parameters": ["pixel"], "steps": [
        {"op": "input", "name": "pixel"}, {"op": "constant", "value": [190, 1]},
        {"op": "greater", "left": 0, "right": 1},
    ]}, [link("parameter", count, "pixel"), link("unit", level, "1")])
    policy = lab.policy(require_source_bytes=True)

    def test_case(source_record, window, title, *, declared=None, subject=None, input_subject=None):
        claim = lab.put("claim", {"predicate": "sample-above", "statement": title},
                        [link("question", question), link("science-rule", rule)], subject=title)
        fields = {"byte_range": window}
        if declared is not None:
            fields["value"] = [declared, 1]
        observation = lab.put("occurrence", fields, [link("source-input", source_record), link("interpret", parse)],
                              subject=input_subject or title)
        argument = lab.put("argument", {"method": "defined-rule"}, [
            link("claim", claim), link("science-rule", rule), link("input", observation, "pixel")],
            subject=subject or title)
        return observation, {"target": claim, "arguments": [argument], "policy": policy, "budget": 4096}

    # Byte coordinates are relative to the retained payload. The same coordinates
    # cannot be silently reused on an excerpt with a different origin.
    cases = [
        (*test_case(full["local_record"], [5, 7], "Frame one, original"), "supported", 218),
        (*test_case(excerpt["local_record"], [0, 2], "Frame one, excerpt"), "supported", 218),
        (*test_case(full["local_record"], [3, 5], "Frame zero, original"), "refuted", 40),
        (*test_case(full["local_record"], [4, 6], "Boundary at exactly 190"), "refuted", 190),
        (*test_case(full["local_record"], [5, 7], "Contradictory transcription", declared=217), "unresolved", None),
        (*test_case(excerpt["local_record"], [5, 7], "Original offsets in excerpt"), "unresolved", None),
        (*test_case(full["local_record"], [5, 6], "Truncated sample pair"), "unresolved", None),
        (*test_case(full["local_record"], [5, 7], "Different subject", subject="Other"), "unresolved", 218),
        (*test_case(full["local_record"], [5, 7], "Other input", input_subject="Other"), "unresolved", 218),
    ]
    head = lab.snapshot()
    (lab.workspace / "frames.raw").unlink()
    assessments = []
    for observation, query, expected, sample in cases:
        if sample is not None:
            computation = lab.assess("compute", head=head, policy=policy, record_id=observation)
            assert computation == lab.report("science", "compute", head, policy, observation)
            assert computation["value"]["value"] == [sample, 1]
            read = computation["source_reads"][observation]
            assert read["interpreter"] == parse
            assert read["payload_sha256_verified"] == (read["total_bytes"] == 2)
        assessment = lab.assess("assess", head=head, request=query)
        receipt = assessment["receipt"]
        assert receipt["result"] == expected, (expected, receipt["result"], receipt["checks"])
        if expected == "unresolved":
            assert receipt["open_tasks"]
        assessments.append(assessment)
    assessment_session(lab, head, [case[1] for case in cases], assessments)
    horizon = lab.seal()
    for assessment in assessments:
        replay = lab.assess("replay", head=horizon, record_id=assessment["id"])
        assert replay["matches"] and replay["replayed"] == assessment["receipt"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        detector(Path(directory))
    print("PASS: typed file windows, strict boundaries, conflicting transcriptions and replay without workspace data.")
