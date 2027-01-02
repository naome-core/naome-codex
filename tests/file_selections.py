"""Independent byte oracles for multi-file findings, provenance and deferred delivery."""

import base64
import hashlib
import json
import sqlite3
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from integration import instrument_cli, metadata, value
from native_lab import Lab, link

FINDING = dict(detail="full", title="Decoder field evidence", question="When did the stream change?",
               method="Compare the first committed decoder with the working copy and inspect the captured frames.",
               observation="The second frame contains the marker. The second account quotes the same sentence.",
               sources=["Review by shift B, case StreamTest.repeated_marker"],
               summary="The marker recurs at the second sample.", limits="Synthetic fixed-stride stream.")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def delivery_state(reply):
    retry = None
    if "local_retry" in reply:
        retry = "cli_unavailable_or_timed_out" if "unavailable or timed out" in reply["local_retry"] else "other"
    return {"pending_findings": reply["pending_findings"], "pending_snapshots": reply.get("pending_snapshots", 0),
            "retry": retry, "rejected": "local_rejection" in reply}


def finish_findings(lab):
    states = []
    for _ in range(6):
        state = delivery_state(lab.tool("retry_research_delivery", findings_only=True))
        states.append(state)
        assert not state["rejected"] and state["retry"] != "other", states
        if not state["pending_findings"] and not state["pending_snapshots"]:
            return
    raise AssertionError(f"Verified readback is still pending after bounded delivery: {states}")


def readback(lab, head, result, expected):
    observation = lab.cli("show", head, result["records"]["evidence"])
    ids = [e["target"] for e in observation["inputs"] if e["role"] == "source-input"]
    assert ids == [item["record_id"] for item in result["artifacts"]]
    assert len(set(ids)) == len(expected)
    for i, (identifier, raw) in enumerate(zip(ids, expected)):
        doc = lab.cli("show", head, identifier)
        assert doc["fields"]["source_order"] == i and doc["scope"] == lab.scope
        meta = doc["fields"]["artifact"]
        assert {"record_id": identifier, **meta} == result["artifacts"][i]
        assert meta["sha256"] == sha(raw) and meta["bytes"] == len(raw)
        assert [e["target"] for e in doc["inputs"] if e["role"] == "payload"] == [meta["descriptor"]]
        path = lab.root / f"payload-{i}"
        lab.cli("recover", "file", head, meta["descriptor"], path, "--bytes", str(len(raw)))
        assert path.read_bytes() == raw
        inline = lab.tool("inspect_research", view="artifact", head=head, record_id=identifier,
                          byte_range=[0, len(raw)], encoding="base64")
        assert base64.b64decode(inline["content"], validate=True) == raw and inline["payload_sha256_verified"]
        assert inline["entire_source_archived"] == (meta.get("retained") != "selection")


def exercise(root):
    lab = Lab(root)
    work = lab.workspace

    def git(*args):
        return subprocess.check_output(["git", "-C", str(work), *args]).decode().strip()

    git("init", "-q")
    git("config", "core.autocrlf", "false")
    before = b"def decode():\n    return 'A'\n"
    after = before.replace(b"'A'", b"'B'")
    code = work / "decoder.py"
    code.write_bytes(before)
    git("add", "decoder.py")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Initial")
    commit = git("rev-parse", "HEAD")
    blob = git("rev-parse", "HEAD:decoder.py")
    code.write_bytes(after)
    phrase = "café".encode()
    log = b"X\r\n" + phrase + b"\r\n" + phrase + b"\r\nY"
    (work / "handover.txt").write_bytes(log)
    frames = b"HDR:1234--abcd--WXYZ"
    (work / "film.raw").write_bytes(frames)
    large = b"x" * (256 * 1024) + b"finished\n"
    (work / "build.log").write_bytes(large)
    reading = b'{"quantity":"level","value":-7,"unit":"mV"}\n'
    (work / "sensor.json").write_bytes(reading)
    files = [
        {"file": "decoder.py", "revision": "HEAD", "expected_sha256": sha(before)},
        "decoder.py",
        {"file": "handover.txt", "lines": [2, 2]},
        {"file": "handover.txt", "quote": "café", "occurrence": 2},
        {"file": "film.raw", "frame": {"index": 1, "first_byte": 4, "stride": 6, "length": 4}},
        {"file": "build.log", "byte_range": [262144, 262153]},
        {"file": "handover.txt", "lines": [4, 4], "retain_file": True},
        {"file": "handover.txt", "byte_range": [3, 8]},
    ]

    def save(artifacts, **kwargs):
        return lab.tool("record_finding", **FINDING, artifacts=artifacts, **kwargs)

    previous_state = lab.cli("status")
    invalid = [
        {"quote": "café"}, {"quote": "cafe\u0301"}, {"quote": "café", "occurrence": 3},
        {"quote": "café", "occurrence": False}, {"lines": [0, 1]}, {"lines": [1, 5]},
        {"lines": [1, 2], "quote": "café"}, {"lines": [True, 1]}, {"lines": [4, 3]},
        {"byte_range": [7, 8]}, {"byte_range": [1, 7]}, {"byte_range": [1, 1]},
        {"byte_range": [-1, 12]}, {"byte_range": [0, 999]}, {"expected_sha256": sha(phrase)},
        {"retain_file": True}, {"revision": None}, {"file": "decoder.py", "revision": "main"},
        {"file": "film.raw", "frame": {"index": 3, "first_byte": 4, "stride": 6, "length": 4}},
        {"file": "film.raw", "frame": {"index": True, "first_byte": 4, "stride": 6, "length": 4}},
        {"file": "build.log", "lines": [1, 1]}, {"file": "../config.json"},
        {"file": "../config.json", "revision": commit}, {"file": "not-found", "revision": commit},
        {"file": "missing.txt"}, {"file": "build.log", "byte_range": [0, 4], "retain_file": True},
    ]
    for spec in invalid:
        assert save(["film.raw", {"file": "handover.txt", **spec}], error=True)
    for bad in (["decoder.py", "decoder.py"], files + ["decoder.py"], [3], "not a list"):
        assert save(bad, error=True)
    assert lab.cli("status") == previous_state
    state = lab.env["NAOME_CODEX_STATE"]
    with closing(sqlite3.connect(state)) as db:
        assert db.execute("SELECT COUNT(*) FROM entry").fetchone()[0] == 0
    saved = save(files, measurement_file="sensor.json")
    assert saved["local_record"] and not saved["pending_local"]
    # A full retained text covers all ranges. A measurement is separate.
    before_file, current_file, text, frame, tail = saved["file_coverage"]["artifacts"]
    assert before_file["commit"] == commit and "commit" not in current_file
    assert text["missing_byte_ranges"] == []
    assert frame["missing_byte_ranges"] == [[0, 10], [14, len(frames)]]
    assert tail["missing_byte_ranges"] == [[0, 262144]]
    assert save(files, measurement_file="sensor.json") == saved
    artifacts = saved["artifacts"]
    assert artifacts[0]["git_blob"] == blob and artifacts[0]["commit"] == commit
    assert "commit" not in artifacts[1]
    assert [a["byte_range"] for a in artifacts[2:]] == [[3, 10], [10, 15], [10, 14], [262144, 262153],
                                                     [17, 18], [3, 8]]
    assert artifacts[3]["sha256"] == artifacts[7]["sha256"] and artifacts[3]["descriptor"] == artifacts[7]["descriptor"]
    assert artifacts[6]["retained"] == "file" and artifacts[6]["selection_sha256"] == sha(b"Y")
    assert artifacts[5]["source_bytes"] == len(large) and artifacts[5]["source_sha256"] == sha(large)
    head = saved["evidence_head"]
    assert lab.cli("status")["archive"]["full_snapshot"] is None
    assert lab.tool("inspect_research", view="artifact", head=head, record_id=artifacts[6]["record_id"])["content"] == "Y"
    assert lab.tool("inspect_research", view="artifact", head=head, record_id=artifacts[3]["record_id"],
                    byte_range=[4, 5], encoding="utf-8", error=True)
    assert lab.tool("inspect_research", view="artifact", head=head, record_id=saved["local_record"], error=True)
    error = lab.tool("inspect_research", view="artifact", head=head, record_id=artifacts[0]["record_id"],
                     byte_range=[0, 100000], error=True)
    assert f"{len(before)} bytes" in error and "8192" in error
    reading_id = saved["records"]["evidence"]
    measured = lab.cli("show", head, reading_id)["fields"]
    assert measured["value"] == -7 and measured["artifact"]["sha256"] == sha(reading)
    readback(lab, head, saved, [before, after, phrase + b"\r\n", phrase, b"abcd", b"finished\n", log, phrase])
    for topic in ("StreamTest.repeated_marker", "film.raw", sha(large), commit, blob[:12]):
        hit, = lab.tool("lookup_research", topic=topic, detail="full")["hits"]
        assert hit["record_id"] == saved["local_record"] and hit["artifacts"] == artifacts and hit["evidence_head"] == head
    lab.options["archive_access"] = False
    lab.save()
    assert "evidence_head" not in lab.tool("lookup_research", topic="film.raw")["hits"][0]
    assert lab.tool("inspect_research", view="artifact", head=head, record_id=artifacts[6]["record_id"], error=True)
    lab.options["archive_access"] = True
    lab.save()
    # A byte outside a retained excerpt changes its provenance, even for an identical payload.
    (work / "handover.txt").write_bytes(log[:-1] + b"Z")
    revised = save(files, measurement_file="sensor.json")
    assert revised["local_record"] != saved["local_record"]
    assert revised["artifacts"][3]["source_sha256"] != artifacts[3]["source_sha256"]
    assert revised["artifacts"][3]["descriptor"] == artifacts[3]["descriptor"]
    notice = lab.capture("correction", title="Sensor interval", summary="The layout declaration was revised.",
                         sources=["Instrument revision"], inputs=[{"role": "target", "target": artifacts[4]["record_id"]}])
    warning, = lab.tool("lookup_research", topic=saved["local_record"])["hits"]
    assert warning["review"]["notices"] == [notice["local_record"]]
    assert warning["inspect_before_reuse"] and "summary" not in warning and "artifacts" not in warning
    scalar = save(["sensor.json"], measurement_file="sensor.json")
    assert "artifacts" not in scalar and len(scalar["records"]) == 4
    assert scalar == save([], measurement_file="sensor.json")
    # A native file receipt exposes the selection separately without adding
    # host fields to Protocol's canonical descriptor.
    original = {**files[0], "media_type": artifacts[0]["media_type"]}
    source = lab.capture("file", artifact_file=original)
    assert source["local_record"] == artifacts[0]["descriptor"]
    assert source["artifact"]["commit"] == commit and source["artifact"]["sha256"] == sha(before)
    event = lab.capture("observation", title="Original decoder", summary="Prior implementation.",
                        artifact_file=original, sources=["Git history"])
    assert lab.cli("show", lab.snapshot(), event["local_record"])["fields"]["acquisition"] == "git_blob"


def peer_readback(root, newline=b"\n"):
    lab = Lab(root, "origin")
    contents = b"Approved for series D only." + newline
    (lab.workspace / "bench.txt").write_bytes(contents)
    saved = lab.tool("record_finding", **FINDING, artifacts=["bench.txt"])
    peer = root / "reader"
    peer.mkdir()
    config = json.loads(lab.config.read_text())
    config["projects"][lab.scope]["shared_research"] = True
    config["projects"]["reader"] = {**lab.project, "workspace": str(peer), "shared_research": True}
    config["projects"]["separate"] = {**lab.project, "workspace": str(root / "other"), "lab": str(root / "elsewhere")}
    lab.config.write_text(json.dumps(config))
    meta = metadata(peer, "new-reader")

    def read(**args):
        return value(lab.env, "inspect_research", meta=meta, view="artifact", **args)

    hit, = value(lab.env, "lookup_research", meta=meta, topic="bench.txt")["hits"]
    source = dict(project=hit["project"], lab=hit["lab"], head=hit["evidence_head"],
                  record_id=hit["artifacts"][0]["record_id"])
    shared = read(**source)
    assert shared["content"] == contents.decode("utf-8")
    # A head can cover several projects. Check the occurrence's actual scope
    # even when the caller supplies no project or lab labels.
    pinned = {key: source[key] for key in ("head", "record_id")}
    original = lab.tool("inspect_research", view="artifact", project_only=True, **pinned)
    assert original["payload_sha256_verified"] and original["content"] == shared["content"]
    request = dict(operation="recover", head=source["head"], parts=[source["record_id"]],
                   expected_sha256=sha(contents), file="copy.txt")
    for filters in ({}, {"project_only": True}, {"project_only": True, "project": "origin"}, {"project": "reader"}):
        assert value(lab.env, "exchange_research", meta=meta, error=True, **request, **filters)
    restored = value(lab.env, "exchange_research", meta=meta, project="origin", **request)
    assert Path(restored["file"]).read_bytes() == contents
    assert "scope" in read(error=True, project_only=True, **pinned)
    assert read(error=True, project_only=True, **source)
    assert read(error=True, project_only=1, **pinned)
    assert read(project_only=False, **source) == shared
    for wrong in ("reader", "separate", "absent"):
        assert read(error=True, **dict(source, project=wrong))
    rid = saved["local_record"]
    citation = dict(FINDING, title="Conversion", sources=["bench.txt line 1, result " + rid, rid])
    linked = value(lab.env, "record_finding", meta=meta, **citation)
    assert linked["references"] == [rid]
    assert linked == value(lab.env, "record_finding", meta=meta, references=[rid], **citation)
    document = lab.cli("show", linked["evidence_head"], linked["local_record"])
    assert [i["target"] for i in document["inputs"] if i["role"] == "references"] == [rid]
    literal = value(lab.env, "record_finding", meta=meta, references=[], **citation)
    assert "references" not in literal and literal["local_record"] != linked["local_record"]
    prose = dict(citation, observation=rid, sources=["Example " + rid[:20], "Longer " + rid + "f"])
    assert "references" not in value(lab.env, "record_finding", meta=meta, **prose)
    config["projects"]["origin"]["automatic_research"] = False
    lab.config.write_text(json.dumps(config))
    assert read(error=True, **source)
    assert value(lab.env, "record_finding", meta=meta, error=True, **citation)
    config["projects"]["origin"]["automatic_research"] = True
    config["projects"]["origin"]["protocol"]["archive_access"] = False
    lab.config.write_text(json.dumps(config))
    assert read(error=True, **source)
    assert value(lab.env, "exchange_research", meta=meta, project="origin", error=True,
                 **dict(request, file="denied.txt"))
    assert not (lab.path / "exchange" / "denied.txt").exists()


def method_inputs(root):
    lab = Lab(root)
    raw = b"reading\n" * 33000
    file = lab.workspace / "results.csv"
    file.write_bytes(raw)
    report = dict(FINDING, sources=["results.csv", "unread.txt"])
    refused = lab.tool("record_finding", **report, artifacts=["results.csv"], error=True)
    assert "256 KiB" in refused and str(len(raw)) in refused and "byte_range" in refused
    assert "split" in refused
    # One explicit selection can retain a complete large input as ordinary bounded extents.
    spec = {"file": "results.csv", "split": True, "expected_sha256": sha(raw)}
    for bad in (dict(spec, split=1), dict(spec, split=False), dict(spec, lines=[1, 2]), dict(spec, quote="reading"),
                dict(spec, byte_range=[0, 100]), dict(spec, expected_sha256=sha(b"changed")),
                dict(spec, retain_file=False)):
        assert lab.tool("record_finding", **report, artifacts=[bad], error=True)
    previous_state = lab.cli("status")
    assert lab.tool("record_finding", **report, artifacts=[spec] * 9, error=True)
    assert lab.cli("status") == previous_state
    saved_all = lab.tool("record_finding", **report, artifacts=[spec])
    assert saved_all["source_count"] == 2 and not saved_all["pending_local"]
    expected = [dict(file="results.csv", byte_range=[0, 262144]),
                dict(file="results.csv", byte_range=[262144, len(raw)])]
    assert saved_all == lab.tool("record_finding", **report, artifacts=expected)
    assert saved_all["file_coverage"]["artifacts"][0]["missing_byte_ranges"] == []
    citation = lab.tool("record_finding", **report)
    assert citation["file_coverage"]["artifacts"] == [] and citation["source_count"] == 0
    pieces = [{"file": "results.csv", "byte_range": r, "expected_sha256": sha(raw)}
              for r in ([248000, len(raw)], [0, 120000], [116000, 248000])]
    partial = lab.tool("record_finding", **report, artifacts=pieces[:2])
    assert partial["file_coverage"]["artifacts"][0]["missing_byte_ranges"] == [[120000, 248000]]
    saved = lab.tool("record_finding", **report, artifacts=pieces)
    assert saved["file_coverage"]["artifacts"] == [
        {"file": "results.csv", "source_bytes": len(raw), "missing_byte_ranges": []}]
    file.unlink()
    lab.start("later-investigation")
    history = lab.tool("inspect_research", view="evidence", record_id=saved["local_record"])
    item, = history["findings"]
    assert history["file_recovery"]["exchange_in_workspace"] is False
    assert not (lab.path / "exchange").exists()
    # One verified readback of a complete source, even with compatible overlaps.
    records = [a["record_id"] for a in item["artifacts"]]
    request = dict(head=item["evidence_head"], expected_sha256=sha(raw), parts=records[::-1],
                   project_only=True, file="copy.csv")
    exchange = lab.path / "exchange"
    first = next(a for a in item["artifacts"] if a["byte_range"][0] == 0)
    for change in (dict(expected_sha256=sha(b"wrong")), dict(parts=[]), dict(parts=records[:1]),
                   dict(parts=records * 3), dict(parts=records + records[:1]), dict(file="../copy.csv"),
                   dict(parts=[saved["local_record"]]), dict(descriptor=first["record_id"], bytes=64),
                   dict(project_only=1), dict(head=partial["evidence_head"])):
        assert lab.exchange("recover", **dict(request, **change), error=True)
        assert not (exchange / "copy.csv").exists() and not file.exists()
    result = lab.exchange("recover", **request)
    copy = exchange / "copy.csv"
    assert result["sha256"] == sha(raw) and result["bytes"] == len(raw) and Path(result["file"]) == copy
    assert copy.read_bytes() == raw and not file.exists()
    copy.write_bytes(b"other investigation")
    assert lab.exchange("recover", **request, error=True) and copy.read_bytes() == b"other investigation"
    invalid = lab.tool("record_finding", title="Recheck", observation="New rows.", relation="follow_up",
                       references=[saved["local_record"]], error=True)
    assert "continue_from" in invalid and "question" in invalid
    restored = bytearray(len(raw))
    for a in item["artifacts"]:
        assert a["source_sha256"] == sha(raw) and a["source_bytes"] == len(raw) and a["retained"] == "selection"
        start, end = a["byte_range"]
        record = lab.cli("show", item["evidence_head"], a["record_id"])
        ref = record["fields"]["artifact"]["descriptor"]
        dst = root / str(start)
        lab.cli("recover", "file", item["evidence_head"], ref, dst, "--bytes", str(end - start))
        assert dst.stat().st_size == end - start
        assert sha(dst.read_bytes()) == a["sha256"]
        restored[start:end] = dst.read_bytes()
    assert bytes(restored) == raw
    # A byte cutoff can land inside a multi-byte code point. Every part must still decode.
    utf8 = b"0" * (262144 - 1) + "📖".encode() + b"\nend"
    file.write_bytes(utf8)
    text = lab.tool("record_finding", **report, artifacts=[dict(spec, expected_sha256=sha(utf8))])
    file.unlink()
    lab.start("independent-readback")
    entry, = lab.tool("inspect_research", view="evidence", record_id=text["local_record"])["findings"]
    fragments = sorted(entry["artifacts"], key=lambda a: a["byte_range"])
    assert [a["byte_range"] for a in fragments] == [[0, 262143], [262143, len(utf8)]]
    request = dict(head=entry["evidence_head"], file="joined.csv", expected_sha256=sha(utf8),
                   parts=[a["record_id"] for a in fragments])
    assert Path(lab.exchange("recover", **request)["file"]).read_bytes() == utf8
    combined = lab.snapshot()
    assert lab.exchange("recover", **dict(request, head=combined, file="different.csv",
                                          parts=[first["record_id"], fragments[1]["record_id"]]), error=True)
    assert not (exchange / "different.csv").exists()
    lab.options["archive_access"] = False
    lab.save()
    assert lab.exchange("recover", **dict(request, file="blocked.csv"), error=True)
    assert not (exchange / "blocked.csv").exists()
    lab.options["archive_access"] = True
    lab.save()
    parts = []
    for i, a in enumerate(fragments):
        desc = lab.cli("show", entry["evidence_head"], a["record_id"])["fields"]["artifact"]["descriptor"]
        dst = root / f"piece-{i}"
        lab.cli("recover", "file", entry["evidence_head"], desc, dst, "--bytes", str(a["bytes"]))
        assert a["source_sha256"] == sha(utf8) and a["sha256"] == sha(dst.read_bytes())
        parts.append(dst.read_bytes().decode("utf-8"))
    assert "".join(parts).encode() == utf8
    # Refuse the entire request on a missing or unsuitable last piece.
    previous_state = lab.cli("status")
    for invalid in (b"\x00" * 262144 + b"\xFF", b"v" * (8 * 262144 + 1)):
        file.write_bytes(invalid)
        assert lab.tool("record_finding", **report, artifacts=[dict(spec, expected_sha256=sha(invalid))], error=True)
    assert lab.cli("status") == previous_state
    file.write_bytes(b"case\n")
    single = lab.tool("record_finding", **report, artifacts=["results.csv"])
    assert single == lab.tool("record_finding", **report, artifacts=[{"file": "results.csv", "split": True}])
    # A study blob can be recovered only at a head that admits it, under its submission scope.
    code = "result = 'provisional'\n"
    program = lab.blob(code)
    sample = lab.put("occurrence", {"summary": "Example function"}, [link("source-input", program)])
    head = lab.capture("snapshot", source="Program recovery", roots=[sample])["head"]
    lab.options["exchange_directory"] = str(lab.workspace / "local")
    lab.save()
    history = lab.tool("inspect_research", view="evidence", record_id=saved["local_record"])
    assert history["file_recovery"]["exchange_in_workspace"] is True
    assert not (lab.workspace / "local").exists()
    request = dict(file="readback.txt", expected_sha256=sha(code.encode()), parts=[program])
    assert lab.exchange("recover", head=single["evidence_head"], **request, error=True)
    path = Path(lab.exchange("recover", head=head, **request)["file"])
    assert path == lab.workspace / "local/readback.txt" and path.read_bytes() == code.encode()


def comparison_files(root):
    lab = Lab(root)
    payloads = {f"procedure-{i}.py": f"score = {i}\n".encode() for i in range(16)}
    for name, data in payloads.items():
        (lab.workspace / name).write_bytes(data)
    files = list(payloads)
    source = lab.workspace / "matrix.bin"
    piece = 128 * 1024
    data = b"".join(bytes([i]) * piece for i in range(16))
    source.write_bytes(data)
    lab.approve_opaque(*(data[i * piece:(i + 1) * piece] for i in range(16)),
                       b"\x00", data[:piece + 1])
    lab.save()
    parts = [dict(file=source.name, byte_range=[i * piece, (i + 1) * piece]) for i in range(16)]
    study = dict(FINDING)
    # The last selection is checked before any part enters the queue or archive.
    before = lab.cli("status")
    for invalid in (files + ["matrix.bin"], files[:-1] + ["../outside.py"],
                    files[:-1] + [dict(file="matrix.bin", split=True)],
                    parts[:-1] + [dict(file=source.name, byte_range=[15 * piece - 1, len(data)])],
                    files[:-1] + [dict(file=files[-1], expected_sha256=sha(b"wrong"))]):
        assert lab.tool("record_finding", **study, artifacts=invalid, error=True)
    large = lab.workspace / "large.bin"
    with large.open("wb") as stream:
        stream.truncate(16 * 1024 * 1024)
    # Tiny selections must not turn a single finding into an unbounded full-source read.
    excerpts = [dict(file=large.name, byte_range=[i, i + 1]) for i in range(9)]
    assert "128 MiB" in lab.tool("record_finding", **study, artifacts=excerpts, error=True)
    assert lab.cli("status") == before
    with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
        assert db.execute("SELECT COUNT(*) FROM entry").fetchone()[0] == 0

    # A complete 2 MiB selection can travel as sixteen bounded, verified excerpts.
    saved = lab.tool("record_finding", **study, artifacts=parts)
    assert saved["source_count"] == 16 and not saved["pending_local"]
    assert saved["file_coverage"]["artifacts"][0]["missing_byte_ranges"] == []
    head = saved["evidence_head"]
    ids = [row["record_id"] for row in saved["artifacts"]]
    copy = lab.exchange("recover", head=head, expected_sha256=sha(data), parts=ids[::-1], file="matrix.bin")
    assert Path(copy["file"]).read_bytes() == data
    # Overlapping selections across calls must not increase the recovery byte budget.
    extra = lab.tool("record_finding", **study, artifacts=[dict(file=source.name, byte_range=[0, piece + 1])])
    combined = lab.exchange("join", heads=[head, extra["evidence_head"]])["head"]
    assert "2 MiB" in lab.exchange("recover", head=combined, expected_sha256=sha(data), file="over.bin",
                                   parts=[extra["artifacts"][0]["record_id"], *ids[1:]], error=True)
    assert not (Path(copy["file"]).parent / "over.bin").exists()

    # Preserve the selected scripts even if the workspace is gone before delivery.
    lab.save(executable=root / "absent")
    waiting = lab.tool("record_finding", **study, artifacts=files)
    assert not waiting["local_record"] and waiting["pending_local"] == 20
    for name in files:
        (lab.workspace / name).unlink()
    # Sixteen captures cannot finish in one delivery slice when each process needs this much startup time.
    slow = instrument_cli(root / "slow-file-delivery.py",
                          "import time\nif sys.argv[4] == 'capture': time.sleep(.16)\n")
    lab.save(executable=slow)
    partial = delivery_state(lab.tool("retry_research_delivery", findings_only=True))
    assert partial["pending_findings"] == 1 and not partial["rejected"] and partial["retry"] != "other", partial
    lab.save()
    finish_findings(lab)
    hit, = lab.tool("lookup_research", topic="procedure-15.py", detail="full")["hits"]
    assert [a["file"] for a in hit["artifacts"]] == files
    readback(lab, hit["evidence_head"], {"records": {"evidence": hit["evidence"]}, "artifacts": hit["artifacts"]},
             list(payloads.values()))
    history = lab.tool("inspect_research", view="evidence", record_id=hit["record_id"])
    assert len(history["findings"][0]["artifacts"]) == 16
    with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
        assert db.execute("SELECT COUNT(*) FROM queued_payload").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM pending_context").fetchone()[0] == 0


def pending_sources(root):
    lab = Lab(root)
    state = lab.env["NAOME_CODEX_STATE"]
    (lab.workspace / "run.log").write_bytes(b"old\ntrace")
    (lab.workspace / "test.py").write_bytes(b"assert 1\n")
    lab.save(executable=root / "absent")
    waiting = lab.tool("record_finding", **FINDING)
    assert waiting["pending_local"] == 4
    with closing(sqlite3.connect(state)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM pending_context").fetchone()[0] == 6
    selected = dict(FINDING, artifacts=[{"file": "run.log", "lines": [1, 1]}, "test.py"])

    def record(_):
        return lab.tool("record_finding", **selected)

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = list(pool.map(record, range(2)))
    assert not a["local_record"] and a == b and a["pending_local"] == 10
    (lab.workspace / "run.log").write_bytes(b"replacement")
    (lab.workspace / "test.py").unlink()
    with closing(sqlite3.connect(state)) as db:
        assert db.execute("SELECT COUNT(*) FROM pending_context").fetchone()[0] == 18
        assert {row[0] for row in db.execute("SELECT bytes FROM queued_payload")} == {b"old\n", b"assert 1\n"}
    lab.save()
    finish_findings(lab)
    hit, = lab.tool("lookup_research", topic="run.log", detail="full")["hits"]
    readback(lab, hit["evidence_head"], {"records": {"evidence": hit["evidence"]}, "artifacts": hit["artifacts"]},
             [b"old\n", b"assert 1\n"])
    with closing(sqlite3.connect(state)) as db:
        assert db.execute("SELECT COUNT(*) FROM pending_context").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM queued_payload").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(DISTINCT record) FROM entry").fetchone()[0] == 10


def native_file(root):
    lab = Lab(root)
    source = lab.workspace / "readings.csv"
    # Cross a custody block and the smaller limit on data returned inline.
    data = b"sample,device,observed\n" + b"synthetic,23,24\n" * 64000
    source.write_bytes(data)
    artifact = {"file": source.name, "media_type": "text/csv", "expected_sha256": sha(data)}
    assert lab.capture("blob", artifact_file=artifact, error=True)
    assert lab.capture("file", artifact_file={**artifact, "expected_sha256": sha(b"wrong")}, error=True)
    receipt = lab.capture("file", artifact_file=artifact)
    assert receipt["artifact"]["bytes"] == len(data) and not receipt["pending_local"]
    direct = lab.capture("file", direct=True, artifact_file=artifact)
    assert direct["local_record"] == receipt["local_record"] and direct["direct"]
    source.unlink()
    head = lab.snapshot()
    request = dict(head=head, descriptor=receipt["local_record"], file="retrieved.csv")
    assert lab.exchange("recover", **request, bytes=len(data)-1, error=True)
    assert not (lab.path / "exchange/retrieved.csv").exists()
    lab.exchange("recover", **request, bytes=len(data))
    assert (lab.path / "exchange/retrieved.csv").read_bytes() == data


def direct_capture(root):
    lab = Lab(root)
    raw = bytes(range(256)) * 65536 + b"above the journal limit"
    source = lab.workspace / "readings.bin"
    source.write_bytes(raw)
    lab.approve_opaque(raw)
    lab.save()
    item = {"file": source.name, "media_type": "application/octet-stream"}
    assert lab.capture("file", direct=True, artifact_file=item, error=True)
    artifact = {**item, "expected_sha256": sha(raw)}
    assert lab.capture("file", artifact_file=artifact, error=True)
    for extra in ({"expected_sha256": sha(b"other")}, {"byte_range": [1, 2]},
                  {"file": "../readings.bin"}, {"revision": "HEAD"}, {"retain_file": True}):
        assert lab.capture("file", direct=True, artifact_file={**artifact, **extra}, error=True)
    for settings in ({"max_transfer_bytes": len(raw) - 1}, {"archive_access": False}):
        lab.options.update(settings)
        lab.save()
        assert lab.capture("file", direct=True, artifact_file=artifact, error=True)
    lab.options.update(archive_access=True, max_transfer_bytes=len(raw))
    lab.save()
    ok = lab.capture("file", direct=True, artifact_file=artifact)
    assert ok["artifact"]["bytes"] == len(raw) and ok["artifact"]["sha256"] == sha(raw)
    assert ok["direct"] and not ok["pending_local"] and "offset" not in ok
    assert lab.capture("file", direct=True, artifact_file=artifact)["local_record"] == ok["local_record"]
    source.unlink()
    lab.exchange("recover", head=lab.snapshot(), descriptor=ok["local_record"], file="retrieved.bin", bytes=len(raw))
    assert (lab.path / "exchange/retrieved.bin").read_bytes() == raw


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        native_file(root / "native-file")
        direct_capture(root / "direct")
        exercise(root / "selection")
        method_inputs(root / "method")
        comparison_files(root / "comparison")
        peer_readback(root / "peer")
        peer_readback(root / "peer-crlf", b"\r\n")
        pending_sources(root / "pending")
        print("PASS: committed and working files, exact excerpts, frame bytes, corrections and offline recovery.")
