"""Exercise the published Protocol CLI contract through MCP."""

import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from integration import NAO, instrument_cli, inventory, invoke
from native_lab import Lab, link


def contracts(root):
    lab = Lab(root)
    runtime = lab.tool("inspect_research", view="capabilities")["protocol"]
    assert runtime["cli"]["report"]["result"] == "ResultReport"
    schema = lab.tool("inspect_research", view="specification", definition="Id")["schema"]
    catalog = invoke(lab.env, "mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]
    lookup = next(tool for tool in catalog["tools"] if tool["name"] == "lookup_research")
    assert lookup["inputSchema"]["properties"]["head"] == schema
    operations = lab.tool("inspect_research", view="commands")["commands"]
    assert {o["command"]: o["effect"] for o in operations}["assess"] == "receipt_saved"
    item, = lab.tool("inspect_research", view="commands", command="science admit")["commands"]
    request, = [a for a in item["arguments"] if isinstance(a, dict) and "file" in a]
    assert request["file"]["schema"] == "ScienceAdmission"
    assert lab.tool("inspect_research", view="commands", command="put --help", error=True)
    # A CLI can return the same content ID but no access to the bytes.
    revoked = lab.blob("Retired field note")
    lab.cli("withdraw", revoked)
    lab.start("different-turn")
    attempts = lab.capture("blob", text="Retired field note")
    assert attempts["pending_local"] == 1 and not attempts["local_record"] and attempts["local_retry"]
    assert lab.tool("retry_research_delivery")["pending_local"] == 1
    with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
        assert db.execute("SELECT bytes FROM queued_payload").fetchall() == [(b"Retired field note",)]
    # Real stable CLI plus a fixture for malformed, ambiguous or partial acknowledgments.
    ambiguous = [{"status": "partial"}, {"status": "open"}, {"effect": "none"},
                 {"next_action": "continue_scan"}, {"next_action": "check_input"}, {"status": "unexpected"},
                 {"data": "1:1:" + "f" * 64}, {"data": "1:2:" + "1" * 64}]
    for i, patch in enumerate(ambiguous):
        report = {"status": "complete", "next_action": "none", "effect": "deposited",
                  "data": "1:0:" + "d" * 64, **patch}
        caps = {"status": "complete", "next_action": "none", "effect": "none", "data": runtime}
        mock = instrument_cli(root / f"ambiguous{i}.py", "import sys\n"
                              f"if '--capabilities' in sys.argv:\n    print({json.dumps(caps)!r})\n    sys.exit(0)\n"
                              f"if 'put' in sys.argv:\n    print({json.dumps(report)!r})\n    sys.exit(0)\n")
        lab.save(executable=mock)
        attempt = lab.capture("document", document={"kind": "question", "scope": lab.scope,
                              "subject": f"Observation {i}", "fields": {}, "inputs": []})
        assert not attempt["local_record"] and attempt["local_retry"] and attempt["pending_local"] == i + 2
    lab.save()
    assert lab.tool("retry_research_delivery")["pending_local"] == 1
    assert len(inventory(lab.path, lab.snapshot(), scope=lab.scope)["ids"]) == len(ambiguous)


def interrupted_delivery(root):
    """Keep the original payload through a wrong reply and a lost acknowledgement after a real write."""
    lab = Lab(root)
    sample = b"One original sample."
    (lab.workspace / "source.txt").write_bytes(sample)
    replies = {"capture": "1:1:" + "a" * 64, "blob": {"availability": "available", "id": "1:0:" + "b" * 64}}
    wrong = instrument_cli(root / "mistyped.py",
        "import json\n"
        f"replies = {replies!r}\n"
        "if sys.argv[4] in replies:\n"
        "    print(json.dumps(dict(data=replies[sys.argv[4]], status='complete', effect='deposited', next_action='none')))\n"
        "    sys.exit(0)\n")
    lab.save(executable=wrong)
    for i, args in enumerate((dict(category="file", artifact_file={"file": "source.txt", "media_type": "text/plain"}),
                              dict(category="blob", text=sample.decode())), 1):
        queued = lab.tool("capture_research", **args)
        assert queued["pending_local"] == i and not queued["local_record"] and "identifier" in queued["local_retry"]
    with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
        assert db.execute("SELECT bytes FROM queued_payload").fetchall() == [(sample,), (sample,)]
    lab.save()
    assert not lab.tool("retry_research_delivery")["pending_local"]
    saved = root / "reply"
    lost = instrument_cli(root / "lost.py",
        "import subprocess\nfrom pathlib import Path\n"
        "if sys.argv[4] == 'put':\n"
        f"    Path({str(saved)!r}).write_bytes(subprocess.check_output([{str(NAO)!r}, *sys.argv[1:]]))\n"
        "    sys.exit(1)\n")
    lab.save(executable=lost)
    doc = dict(kind="occurrence", scope=lab.scope, subject="Logged once", fields={}, inputs=[])
    pending = lab.capture("document", document=doc)
    assert pending["pending_local"] == 1 and not pending["local_record"]
    confirmed = json.loads(saved.read_bytes())["data"]
    lab.save()
    for _ in range(2):
        assert not lab.tool("retry_research_delivery")["pending_local"]
    repeated = lab.capture("document", document=doc)
    assert repeated["offset"] == pending["offset"] and repeated["local_record"] == confirmed
    assert inventory(lab.path, lab.snapshot(), scope=lab.scope)["ids"] == [confirmed]
    with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
        assert not db.execute("SELECT 1 FROM queued_payload").fetchone()
        assert db.execute("SELECT count(record) FROM entry").fetchone()[0] == 3


def incomplete_search(root):
    lab = Lab(root)
    method = lab.capture("method", title="Original reading", summary="Compare both accounts.", sources=[])
    ref = method["local_record"]
    other = lab.capture("method", title="Recount", summary="Compare both dates.", sources=[])["local_record"]
    head = lab.snapshot()
    lab.project["search_head"] = head
    response = root / "reply.json"
    runtime = instrument_cli(root / "page.py",
        "import json, subprocess\nfrom pathlib import Path\n"
        f"p = Path({str(response)!r})\n"
        "if sys.argv[4] == 'search':\n"
        "    if '--inventory' not in sys.argv and p.with_suffix('.inventory').exists():\n"
        "        raw = sys.stdin.buffer.read()\n"
        "        if {'kind':'notice'} not in json.loads(raw)['filter']['all']:\n"
        f"            sys.exit(subprocess.run([{str(NAO)!r}, *sys.argv[1:]], input=raw).returncode)\n"
        "    print(p.read_text())\n"
        "    sys.exit(0)\n")
    lab.save(executable=runtime)

    def reply(**fields):
        metadata = dict(index="missing", candidates="inventory") if "query" in fields else {"ranking": "ascending content identifier"}
        response.write_text(json.dumps(dict(data=dict(head=head, source="Test", examined=2, **metadata, **fields), status="complete",
                                            effect="none", next_action="none")))

    def lookup():
        return lab.tool("lookup_research", topic=ref, source="codex_archive_receipts")

    reply(query=head, limited=False, hits=[])
    empty = lookup()
    assert not empty["hits"] and not empty.get("native_incomplete")
    invalid = (["1:2:" + "d" * 64], [head], [other], [ref, ref])
    for fields in ({"limited": False}, {"hits": []}, {"limited": "false", "hits": []},
                   *({"limited": False, "hits": [{"id": i} for i in ids]} for ids in invalid)):
        reply(query=head, **fields)
        assert "search page" in lab.tool("lookup_research", head=head, search={"filter": {"id": ref}}, error=True)
        assert "search page" in lab.tool("lookup_research", query=ref, head=head, error=True)
        result = lookup()
        assert not result["hits"] and result["native_incomplete"] and "absence" in result["next_action"]
    response.with_suffix(".inventory").touch()
    for fields in ({"ids": []}, {"ids": [], "limited": 0}, {"ids": [], "limited": "false"},
                   {"ids": [42], "limited": False}, {"ids": [head], "limited": False},
                   {"ids": [ref, ref], "limited": False}):
        reply(**fields)
        assert "inventory page" in lab.tool("inspect_research", view="inventory", head=head, budget=8, error=True)
        item, = lookup()["hits"]
        assert item["review"]["state"] == "incomplete" and item["inspect_before_reuse"] and "summary" not in item
    lab.save()
    item, = lookup()["hits"]
    assert item["summary"] == "Compare both accounts." and "review" not in item


def navigation(root):
    lab = Lab(root)
    state = lab.tool("inspect_research", view="archive")
    assert state["project"] == lab.scope and state["lab"] == "default"
    assert state["archive"] == lab.cli("status")["archive"] and "path" not in state
    for view in ("capabilities", "archive"):
        assert lab.tool("inspect_research", view=view, project=lab.scope, lab="default") == lab.tool("inspect_research", view=view)
        assert lab.tool("inspect_research", view=view, project="elsewhere", error=True)
    empty = lab.tool("lookup_research", topic="calibration")
    assert empty["empty_search_scope"] and empty["coverage"] == "limited" and not empty["hits"]
    runtime = lab.tool("inspect_research", view="capabilities")["protocol"]
    q = lab.put("question", {}, subject="Can the detector resolve both peaks?")
    earlier = lab.snapshot()
    original = lab.put("occurrence", {"trace": ["Two peaks split", 2], "unit": "samples"},
                       [link("question", q)], subject="Spectrometer")
    other = lab.put("occurrence", {"trace": ["Two peaks split", 2]}, scope="other")
    revision = lab.put("occurrence", {"trace": ["Two peaks merged", 3], "unit": "samples"},
                       [link("previous-version", original, "recalibrated")], subject="Revised trace")
    head = lab.seal()
    assert not lab.tool("lookup_research", topic="unrelatedxyz").get("empty_search_scope")
    assert runtime["search"]["query"] == "SearchQuery"
    assert lab.tool("inspect_research", view="specification", definition="SearchQuery")["schema"]["required"] == ["filter"]

    def search(predicate, *, after=None, pin=head, error=False, **query):
        args = {"head": head} if pin == head else {"at_head": pin}
        if after is not None:
            args["after"] = after
        return lab.tool("lookup_research", search={"filter": predicate, **query}, error=error, **args)

    needle = {"all": [
        {"field": {"path": ["trace", 1], "test": {"range": {"min": 2, "min_exclusive": True}}}},
        {"link": {"direction": "out", "role": "previous-version", "qualifier": "recalibrated",
                  "filter": {"text": {"phrase": "peaks split"}}}},
    ]}
    scan = search(needle, pin="@")
    assert scan["head"] == head and not scan["limited_coverage"] and scan["index"] == "missing"
    hit, = scan["hits"]
    assert hit["id"] == revision and hit["links"][0]["source"] == revision
    assert hit["links"][0]["target"] == original and hit["links"][0]["input"] == 0
    assert search(needle, pin=head[4:20])["hits"] == [hit]
    scoped = lab.tool("lookup_research", head=head, project=lab.scope, lab="default", search={"filter": {"all": []}})
    assert {row["id"] for row in scoped["hits"]} == {q, original, revision}
    assert lab.tool("lookup_research", head=head, project="other", search={"filter": {"all": []}}, error=True)
    assert search({"link": {"direction": "in", "role": "previous-version"}})["hits"][0]["id"] == original
    assert not search({"field": {"path": ["trace", 1], "test": {"eq": "2"}}})["hits"]
    assert lab.capture("index", head=head)["head"] == head
    indexed = search(needle)
    assert indexed["hits"] == scan["hits"] and indexed["index"] != "missing"
    command, = lab.tool("inspect_research", view="commands", command="search")["commands"]
    assert any(isinstance(arg, dict) and arg.get("name") == "--scan" for arg in command["arguments"])
    forced = lab.tool("lookup_research", search={"filter": needle}, head=head, scan=True)
    assert forced["hits"] == indexed["hits"] and forced["index"] != indexed["index"]
    assert lab.tool("lookup_research", search={"filter": needle}, head=head, scan=1, error=True)
    assert lab.capture("index", head=head, rebuild=True)["head"] == head
    assert search(needle)["hits"] == [hit]
    delta = search({"scope": lab.scope}, since=earlier)
    assert {item["id"] for item in delta["hits"]} == {original, revision}
    tiny = search({"all": []}, byte_limit=1)
    assert not tiny["hits"] and tiny["limited_coverage"]
    assert tiny["cli"][0]["status"] == "partial" and tiny["cli"][0]["next_action"] == "increase_byte_budget"
    page, seen = search({"all": []}, limit=1), []
    assert search(needle, after=page["after"], error=True)
    assert search({"all": []}, after=page["after"], pin=earlier, error=True)
    for _ in range(8):
        seen.extend(item["id"] for item in page["hits"])
        if not page["after"]:
            break
        assert page["cli"][0]["resume"] == {"argument": "--after", "value": page["after"]}
        page = search({"all": []}, limit=1, after=page["after"])
    assert seen == sorted([q, original, other, revision]) and not page["after"]
    assert page["limited_coverage"] and page["cli"][0]["status"] == "complete"
    prefix = hit.get("reference", revision[4:20])
    history = lab.tool("inspect_research", view="history", record_id=prefix, at_head=head, limit=1)
    assert history["record"] == revision and history["after"] == history["cli"][0]["resume"]["value"]
    second = lab.tool("inspect_research", view="history", record_id=revision, after=history["after"])
    entries = {item["head"]: item for item in history["entries"] + second["entries"]}
    assert entries[head]["readable"] and not entries[earlier]["readable"] and entries[head]["parents"] == [earlier]
    # Automatic search uses only the permitted scope and still checks correction state.
    lab.options["archive_access"] = False
    lab.project["search_head"] = head
    lab.save()
    result = lab.tool("lookup_research", topic="peaks split")
    assert [r["record_id"] for r in result["hits"]] == [original] and other not in json.dumps(result)
    assert lab.tool("lookup_research", topic="peaks merged")["hits"][0]["record_id"] == revision
    assert search(needle, error=True)
    assert lab.tool("inspect_research", view="history", error=True)
    assert lab.capture("index", head=head, error=True)
    assert lab.tool("inspect_research", view="commands", command="search")["commands"][0]["path"] == ["search"]
    return "scoped text, structural search, change sets, history, cursors and index parity"


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        contracts(root / "reports")
        interrupted_delivery(root / "delivery")
        incomplete_search(root / "search")
        result = navigation(root / "navigation")
        print("PASS: completion and effect checks, withdrawal, queue recovery,", result)
