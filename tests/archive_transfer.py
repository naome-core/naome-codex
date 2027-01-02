"""Use independent source pins, avoid partial merges and expand short names only at a known horizon."""

import hashlib
import json
import tempfile
from pathlib import Path

from integration import NAO, instrument_cli
from native_lab import Lab


def federation(root):
    receiver = Lab(root / "review", "reader")
    pins, records = [], []
    for subject in ("first", "second"):
        source = Lab(root / subject, subject)
        source.options.update(exchange_directory=str(receiver.path / "exchange"))
        source.save()
        question = source.put("question", {"scale": 7}, subject=subject)
        records.append(question)
        head = source.snapshot()
        archive = subject + ".nao"
        assert source.exchange("extract", head=head, file=archive, full=True)["completed"]
        pins.append({"file": archive, "expected_head": head})
        refs = source.tool("inspect_research", view="refs", at_head=head, names=[question[4:20]])
        assert refs["ids"] == [question]
        snapshots = source.tool("inspect_research", view="refs", collection="snapshots", names=[head[4:20]])
        assert snapshots["ids"] == [head]
        assert source.tool("inspect_research", view="tips", source="Test")["heads"] == [head]
        assert source.tool("inspect_research", view="refs", collection="local", at_head=head, names=["--db"], error=True)


    receiver.approve_opaque(*(receiver.path / "exchange" / p["file"] for p in pins))
    receiver.save()

    def transfer(**args):
        return receiver.exchange("merge", **args)

    archive = receiver.path / "evidence.nao"
    before = archive.read_bytes()
    assert transfer(sources=[pins[0], {**pins[1], "expected_head": pins[0]["expected_head"]}], error=True)
    assert transfer(sources=pins, members=[records[1]], error=True)
    assert transfer(sources=[], error=True)
    assert transfer(sources=[{**pins[0], "file": "../original.nao"}], error=True)
    assert transfer(sources=[pins[0], {**pins[1], "receipts": [records[1]]}])["reason"] == "replay_not_verified"
    receiver.options["max_transfer_bytes"] = max((receiver.path / "exchange" / p["file"]).stat().st_size for p in pins)
    receiver.save()
    assert "transfer limit" in transfer(sources=pins, error=True)
    del receiver.options["max_transfer_bytes"]
    receiver.save()
    trace = receiver.exchange("trace", sources=pins, record_id=records[0], corrections=True, trace_budget=100)
    assert trace["target"] == records[0] and trace["correction_search"] and trace["io"]["writes"] == 0
    assert trace["cli"][-1]["command"] == "custody trace"
    assert archive.read_bytes() == before
    result = transfer(sources=pins)
    heads = [s["expected_head"] for s in pins]
    assert result["completed"] and [entry["head"] for entry in result["merge"]] == heads
    assert sum(r["command"] == "merge" for r in result["cli"]) == 1
    assert [s["source_index"] for s in result["sources"]] == [0, 1]
    assert [entry["head"] for entry in transfer(sources=pins[::-1])["merge"]] == heads[::-1]
    head = receiver.exchange("join", heads=heads)["head"]
    filters = {"all": [{"kind": "question"}, {"field": {"path": ["scale"], "test": {"range": {"min": 6}}}}]}
    rows, args = [], {}
    for _ in range(16):
        page = receiver.tool("inspect_research", view="inventory", head=head, filter=filters, budget=1, **args)
        rows.extend(page["ids"])
        if not page.get("after"):
            break
        args = {"after": page["after"]}
    assert not page["after"] and rows == sorted(records)
    receiver.options["archive_access"] = False
    receiver.save()
    assert receiver.tool("inspect_research", view="inventory", head=head, budget=10, error=True)
    assert receiver.exchange("trace", sources=pins, record_id=records[0], error=True)


def linear_import(root):
    lab = Lab(root)
    paths = [lab.workspace / f"sheet-{i}.txt" for i in range(3)]
    for path in paths:
        path.write_text(path.name, encoding="utf-8")
    files = [{"file": p.name, "media_type": "text/plain", "expected_sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
             for p in paths]
    source = "Field notes"

    def submit(**kwargs):
        return lab.capture("custody", source=source, linear=True, **kwargs)

    assert submit(artifact_file={"file": paths[0].name, "media_type": "text/plain"}, error=True)
    first = submit(artifact_file=files[0])
    assert first["submitted"] == first["added"] == first["sequence"] == 1 and not first["replayed"]
    info = lab.tool("inspect_research", view="custody_head", head=first["head"])
    access = info["delta"][0]["access"]
    members = [{"id": lab.blob(p.name), "access": access, "artifact_file": f} for p, f in zip(paths[1:], files[1:])]
    request = {"parent": first["head"], "batch": members}
    saved = root / "confirmed.json"
    lost = instrument_cli(root / "lost.py",
        "import subprocess\nfrom pathlib import Path\n"
        "if '--linear' in sys.argv:\n"
        f"    Path({str(saved)!r}).write_bytes(subprocess.check_output([{str(NAO)!r}, *sys.argv[1:]]))\n"
        "    sys.exit(1)\n")
    lab.save(executable=lost)
    assert "original parent" in submit(**request, error=True)
    confirmed = json.loads(saved.read_bytes())["data"]
    assert not confirmed["replayed"] and confirmed["added"] == 2
    lab.save()
    lab.start("new-session")
    for _ in range(2):
        replay = submit(**request)
        assert replay["cli"][-1]["effect"] == "none" and replay["added"] == 0 and replay["replayed"]
        assert replay["sequence"] == replay["submitted"] == 2
        assert (replay["batch"], replay["head"]) == (confirmed["batch"], confirmed["head"])
    assert submit(artifact_file=files[0])["head"] == first["head"]
    assert json.loads(submit(parent=first["head"], batch=members[::-1], error=True))["code"] == "stale_import_parent"
    assert lab.tool("inspect_research", view="tips", source=source)["heads"] == [confirmed["head"]]
    assert all(p.read_bytes() == p.name.encode() for p in paths)
    paths[1].write_bytes(b"edited")
    assert submit(**request, error=True)
    paths[1].write_bytes(paths[1].name.encode())
    # A missing receipt and an inconsistent replay cannot authorize a no-effect acknowledgement.
    for i, patch in enumerate(({}, {"replayed": True}, {"replayed": True, "added": 0, "submitted": 1})):
        report = {"effect": "none", "status": "complete", "next_action": "none", "data": {**confirmed, **patch}}
        bad = instrument_cli(root / f"ambiguous{i}.py",
            f"if 'append' in sys.argv:\n    print({json.dumps(report)!r})\n    sys.exit(0)\n")
        lab.save(executable=bad)
        assert submit(**request, error=True)
        assert lab.capture("custody", source=source, **request, error=True)
    lab.save()
    lab.options["archive_access"] = False
    lab.save()
    assert submit(**request, error=True)


def custody(root):
    lab = Lab(root / "writer")
    peer = Lab(root / "reader")
    def file(name, raw):
        (lab.workspace / name).write_bytes(raw)
        return {"file": name, "media_type": "application/octet-stream",
                "expected_sha256": hashlib.sha256(raw).hexdigest()}
    description = file("instrument", b"instrument")
    stream = lab.blob("instrument")
    start = lab.capture("custody", artifact_file=description, source="site", expected=stream)
    assert start["sequence"] == 1 and start["cli"][-1]["effect"] == "batch_admitted"
    head = start["head"]
    info = lab.tool("inspect_research", view="custody_head", head=head)
    first, = [v for v in info["delta"] if v["id"] == stream]
    access = first["access"]
    readings = b"31415926" * 32768
    args = {"source": "site", "stream": stream, "parent": head, "artifact_file": file("first", readings)}
    result = lab.capture("stream", **args)
    assert result["end_offset"] == len(readings) and result["blocks"] == 1
    assert lab.capture("stream", **args)["head"] == result["head"]
    later = {**args, "parent": result["head"], "artifact_file": file("last", b"5358")}
    assert lab.capture("stream", **later, error=True)
    end = lab.capture("stream", append_at=len(readings), **later)
    assert end["start_offset"] == len(readings) and end["end_offset"] == len(readings) + 4
    request = {"stream": stream, "head": end["head"], "offset": len(readings) - 4, "bytes": 8, "file": "range.bin"}
    path = Path(lab.exchange("recover", **request)["file"])
    assert path.read_bytes() == readings[-4:] + b"5358"
    assert lab.exchange("recover", **request, error=True)
    assert lab.exchange("recover", **{**request, "file": "gap.bin", "bytes": 9}, error=True)
    assert not (path.parent / "gap.bin").exists()
    assert lab.tool("inspect_research", view="custody_head", head=head, manifest=True)["source"] == "site"
    assert lab.capture("custody", artifact_file=description, source="site", expected=head, error=True)

    # Each member must still match its own independent pin.
    two = lab.blob("second")
    items = [{"id": stream, "access": access, "artifact_file": description},
             {"id": two, "access": access, "artifact_file": file("second", b"second")}]
    assert lab.capture("custody", source="other", batch=[], error=True)
    assert lab.capture("custody", source="other", batch=[items[0], {**items[1], "id": head}], error=True)
    success = lab.capture("custody", source="other", batch=items)
    assert success["sequence"] == 1 and len(success["artifacts"]) == 2

    question = lab.put("question", {"text": "Which input?"})
    output = lab.exchange("show", head=lab.snapshot(), record_id=question, file="question.bin")
    (peer.workspace / "statement").write_bytes(Path(output["file"]).read_bytes())
    encoded = {"file": "statement", "media_type": "application/octet-stream"}
    peer.approve_opaque(peer.workspace / "statement")
    peer.save()
    assert peer.capture("wire", artifact_file=encoded)["local_record"] == question
    assert peer.capture("custody", source="received", expected=question, record_wire=True,
                        artifact_file=encoded)["sequence"] == 1
    assert lab.capture("wire", artifact_file=description, error=True)

    # A failed stream can already have a durable prefix. Preserve the exact boundary on retry.
    lab.capture("blob", text="restricted ending", access=stream)
    data = b"0" * (4 * 1024 * 1024) + b"restricted ending"
    proof = {**args, "source": "other", "parent": success["head"], "artifact_file": file("oversize", data)}
    failure = json.loads(lab.capture("stream", **proof, error=True))
    assert failure["effect"] == "stream_prefix_saved" and failure["retry"] == "use_original_parent", failure
    progress = failure["stream_progress"]
    assert progress["end_offset"] == 4 * 1024 * 1024 and progress["parent"] == success["head"]
    assert json.loads(lab.capture("stream", **proof, error=True))["stream_progress"] == progress


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        federation(Path(tmp))
        custody(Path(tmp) / "chain")
        linear_import(Path(tmp) / "linear")
    print("PASS: atomic pinned multi-source exchange, private trace, references and filtered inventories.")
