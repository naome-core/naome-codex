"""Compare actual compact and full MCP replies for the same research decisions."""

import argparse
import json
import os
import tempfile
from pathlib import Path

from integration import NAO, call, cli, initialize, prompt


def check(root, codec):
    work, lab, cfg = root / "work", root / "lab", root / "config.json"
    work.mkdir()
    initialize(lab)
    project = {"workspace": str(work), "lab": str(lab)}

    def configure():
        cfg.write_text(json.dumps({"nao": str(NAO), "projects": {"timing": project}}))

    configure()
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(cfg), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
    token, _ = prompt(env, work, "experiment", "initial")

    def response(name, **args):
        reply = call(env, name, binding_token=token, **args)
        assert not reply["isError"], reply
        return reply["content"][0]["text"]

    def pair(label, name, **kwargs):
        full_args = {"view": "record"} if name == "inspect_research" else {"detail": "full"}
        short = response(name, **kwargs)
        full = response(name, **full_args, **kwargs)
        if codec:
            print(label, len(codec.encode_ordinary(full)), len(codec.encode_ordinary(short)))
        return json.loads(short), json.loads(full)

    def record(kind, title, summary, **kw):
        reply = response("capture_research", category=kind, title=title, summary=summary,
                         sources=kw.pop("sources", []), **kw)
        return json.loads(reply)["local_record"]

    q = record("question", "Does lookup latency change?", "Measure elapsed time on the same fixture under two conditions.")
    m = record("method", "Compare warmed runs", "Run the timing probe on the pinned dataset and retain both outputs.")
    e = record("observation", "Baseline output", "The timing probe emitted JSON for the warmed baseline.",
               sources=["fixture/latency-baseline.json"])
    quantity = {"quantity": "latency", "value": 42, "unit": "ms"}
    write, detailed = pair("confirmed-write", "capture_research", category="measurement", title="Baseline latency",
                           summary="The baseline probe reported latency in milliseconds.", measurement=quantity,
                           sources=["fixture/latency-baseline.json"], inputs=[{"role": "evidence", "target": e}])
    reading = detailed["local_record"]
    assert write == {"local_record": reading, "pending_local": 0} and "offset" in detailed
    claim = json.loads(response("capture_research", category="claim", sources=[], assertion=quantity,
                                inputs=[{"role": "reading", "target": reading}]))["local_record"]
    recent, full = pair("browse-five", "lookup_research", limit=5)
    assert [r["record_id"] for r in recent["records"]] == [r["record_id"] for r in full["records"]] == [claim, reading, e, m, q]
    assert recent["records"][1]["measurement"] == quantity and "linked_records" not in recent["records"][1]
    assert full["records"][1]["sources"] == ["fixture/latency-baseline.json"]
    short, detail = pair("measurement-and-provenance", "inspect_research", record_id=reading)
    assert short["measurement"] == detail["measurement"] == quantity
    assert short["inputs"] == detail["inputs"] and {x["target"] for x in short["inputs"]} == {q, m, e}
    assert short["sources"] == detail["fields"]["sources"] and "fields" not in short
    short, detail = pair("claim-standing", "inspect_research", record_id=claim)
    assert short["review"] == detail["review"] and short["review"]["reading"] == reading
    assert short["statement"] == "latency = 42 ms" and short["review"]["state"] == "supported_by_reading"
    notice = record("correction", "Timing calibration under review", "A unit mismatch needs verification.",
                    inputs=[{"role": "source-version", "target": reading}, {"role": "evidence", "target": e}])
    short, detail = pair("claim-after-correction", "inspect_research", record_id=claim)
    assert short["review"] == detail["review"] and short["review"]["state"] == "needs_review"
    assert notice in short["review"]["notices"]
    project["search_head"] = cli(lab, "snapshot", "Lookup")
    configure()
    short, detail = pair("lexical-hits", "lookup_research", query="latency", mode="lexical", limit=5)
    assert short["scope"] == "timing" and short["head"] == project["search_head"] and short["coverage"] == "complete"
    assert short["hits"] and [h["record_id"] for h in short["hits"]] == [h["record_id"] for h in detail["hits"]]
    assert all("links" not in row for row in short["hits"]) and "links" in detail["hits"][0]

    doc = root / "control.json"
    for i in range(65):
        doc.write_text(json.dumps({"kind": "occurrence", "subject": f"Control {i}", "scope": "timing", "fields": {}, "inputs": []}))
        cli(lab, "put", doc)
    project["search_head"] = cli(lab, "snapshot", "Incomplete index")
    configure()
    partial = json.loads(response("lookup_research", query="nonexistentkeyword", mode="lexical"))
    assert partial["hits"] == [] and partial["coverage"] == "index_incomplete" and partial["index_complete"] is False
    assert partial["head"] == project["search_head"] and partial["scope"] == "timing"
    lab.rename(root / "offline")
    short, detail = pair("queued-write", "capture_research", category="method", title="Second timing probe",
                         summary="Repeat with a larger series.", sources=[])
    assert short == detail and short["local_record"] is None and short["pending_local"] and short["local_retry"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tokens", action="store_true", help="Print full and compact content token counts with o200k_base.")
    args = parser.parse_args()
    codec = None
    if args.tokens:
        import tiktoken
        codec = tiktoken.get_encoding("o200k_base")
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory).resolve(), codec)
    print("PASS: compact replies preserve the tested decisions and warnings; full evidence remains retrievable.")
