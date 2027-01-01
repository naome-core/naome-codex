"""Exercise ordinary work across enrolled repositories through the shipped MCP transport."""

import json
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from integration import NAO, cli, environment, initialize, invoke, metadata, value


def main(root):
    lab = root / "shared"
    initialize(lab)
    private = root / "isolated"
    initialize(private)
    config, journal = root / "config.json", root / "journal.sqlite"
    projects = {}
    for name in ("engine", "viewer", "private", "excluded"):
        work = root / name
        work.mkdir()
        projects[name] = {"workspace": str(work), "lab": str(private if name == "private" else lab)}
    for project in ("engine", "viewer"):
        projects[project]["shared_research"] = True
    projects["engine"]["archive_scope"] = "engine-v1"
    projects["excluded"]["automatic_research"] = False
    settings = {"nao": str(NAO), "projects": projects}
    config.write_text(json.dumps(settings))
    env = environment(config, journal)

    def tool(workspace, name, *, error=False, turn="first", chat="default", **args):
        thread = workspace + "-" + chat
        meta = {"threadId": thread, "x-codex-turn-metadata": {
            "thread_id": thread, "turn_id": turn, "workspaces": {str(root / workspace): {}},
        }}
        result = invoke(env, "mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"_meta": meta, "name": name, "arguments": args}})["result"]
        assert result["isError"] == error and "structuredContent" not in result, result
        data = result["content"][0]["text"]
        return data if error else json.loads(data)

    def guidance(**args):
        # An empty archive or a search miss can still leave useful local evidence.
        reply = tool("viewer", "lookup_research", **args)
        action = reply["next_action"]
        for cue in ("quick, low-risk", "within scope and existing permissions, do it now",
                    "Check independently when feasible", "conflicting evidence and missing context",
                    "Skip redundant", "unapproved work as a proposal", "Stop when answered",
                    "record_finding", "no-save"):
            assert cue in action, (cue, action)
        if reply["hits"]:
            assert "Reuse relevant evidence" in action and "records you used in references" in action
        return reply

    topic = "index rebuild latency"
    initial = guidance(topic=topic)
    assert initial["empty_search_scope"] and not initial["hits"]
    finding = dict(title="Index rebuild latency", question="Why is lookup slower on cold starts?",
                   method="Repeat lookups on a frozen index before and after the cache fix.",
                   observation="A trace showed a full rebuild on every lookup.",
                   sources=["tests/search.py at revision 21cba97, case test_warm_lookup"],
                   summary="Reusing the index removed repeated builds.",
                   limits="One synthetic corpus on macOS.", next_check="Repeat with a larger corpus.")
    record = tool("engine", "record_finding", **finding)
    assert record["local_record"] and record["pending_local"] == 0
    for side in ("engine", "viewer"):
        del projects[side]["shared_research"]
        config.write_text(json.dumps(settings))
        assert not tool("viewer", "lookup_research", topic=topic)["hits"]
        assert "explicit sharing" in tool("viewer", "lookup_research", query=record["local_record"],
                                          project="engine", error=True)
        projects[side]["shared_research"] = True
    config.write_text(json.dumps(settings))
    miss = guidance(topic="otherxyz")
    assert not miss["hits"] and not miss.get("empty_search_scope")
    assert "Stop repeating this lookup" in miss["next_action"]
    assert tool("engine", "record_finding", **finding)["local_record"] == record["local_record"]
    hits = guidance(topic=topic, turn="new")["hits"]
    best, = hits
    assert best["record_id"] == record["local_record"]
    assert best["observation"] == finding["observation"] and best["source_reference"] == finding["sources"][0]
    assert best["evaluation_by"] == "author" and best["retrospective"]
    for phrase in ("trace", "cold starts", "frozen index"):
        one, = tool("viewer", "lookup_research", topic=phrase, turn="new", limit=1)["hits"]
        assert one == best, (phrase, one)
    assert best["project"] == "engine" and best["scope"] == "engine-v1"
    assert best["summary"] == finding["summary"] and best["limits"] == finding["limits"]
    assert best["next_check"] == finding["next_check"]
    assert not tool("private", "lookup_research", topic=topic)["hits"]
    disabled = tool("excluded", "lookup_research", topic=topic)
    assert not disabled["hits"] and not disabled["automatic_research"]
    assert "record_finding" not in disabled.get("next_action", "")
    assert not tool("viewer", "lookup_research", turn="new", query=topic)["hits"]
    own = guidance(turn="new", topic=topic, project_only=True)
    assert own["automatic_research"] and own["project_only"] and own["search_project"] == "viewer"
    assert not own["hits"] and "engine" not in json.dumps(own)
    assert "project_only" in own["next_action"] and "if permitted" in own["next_action"]
    assert "Keep project_only when restricted" in own["next_action"]
    assert "same local archive" in own["next_action"] and "workspace files" in own["next_action"]
    # The earlier result lives in the same archive even if its checkout is offline.
    offline = (root / "engine").rename(root / "offline")
    try:
        assert not tool("viewer", "lookup_research", turn="new", topic=topic, project_only=True)["hits"]
        assert tool("viewer", "lookup_research", turn="new", topic=topic)["hits"] == [best]
    finally:
        offline.rename(root / "engine")
    for bad in ({"project_only": 1}, {"project_only": True, "project": "engine"},
                {"project_only": True, "lab": "default"}):
        assert tool("viewer", "lookup_research", turn="new", topic=topic, error=True, **bad)

    head = cli(lab, "snapshot", "Inspect ordinary work")
    result = cli(lab, "show", head, record["local_record"])
    assert result["scope"] == "engine-v1" and result["kind"] == "derivation"
    assert result["fields"]["evaluation"]["outcome"] == "descriptive"
    linked = {edge["role"]: edge["target"] for edge in result["inputs"]}
    assert linked.keys() == {"question", "plan", "evidence"}
    for role, kind in (("question", "question"), ("plan", "plan"), ("evidence", "occurrence")):
        doc = cli(lab, "show", head, linked[role])
        assert doc["kind"] == kind and doc["scope"] == "engine-v1"
        if role == "evidence":
            assert doc["fields"]["sources"] == finding["sources"]
            assert doc["fields"]["summary"] == finding["observation"]
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT COUNT(*) FROM entry").fetchone()[0] == 4

    def search(topic, **args):
        return tool("viewer", "lookup_research", chat="continuation", topic=topic, **args)["hits"]

    def cite(**args):
        return tool("viewer", "record_finding", chat="continuation", **args)

    assert tool("excluded", "record_finding", error=True, **finding)
    for invalid in ("unknown", "1:0:" + 64 * "a"):
        assert cite(error=True, references=[invalid], **finding)
    rid = record["local_record"]
    assert tool("private", "record_finding", error=True, references=[rid], **finding)
    assert cite(error=True, references=[rid, rid], **finding)
    for change in ({"sources": []}, {"sources": ["  "]}, {"sources": [1]}, {"limits": " "},
                   {"method": "M" * 501}, {"title": "X" * 181}, {"outcome": "proven"}, {"unapproved": 1}):
        assert cite(error=True, **{**finding, **change})
    assert not search("absentword")
    # Other scopes must honor both their own pin and the source's selection.
    projects["viewer"]["search_head"] = head
    config.write_text(json.dumps(settings))
    assert not search(topic)
    assert cite(error=True, references=[rid], **finding)
    projects["engine"]["search_head"] = head
    config.write_text(json.dumps(settings))
    pinned, = search(topic)
    assert pinned["head"] == head and pinned["record_id"] == rid
    for name in ("engine", "viewer"):
        del projects[name]["search_head"]
    projects["engine"]["search_scope"] = "elsewhere"
    config.write_text(json.dumps(settings))
    assert not search(topic)
    del projects["engine"]["search_scope"]
    config.write_text(json.dumps(settings))

    # Reuse an earlier method in a second project. Neither a shared title nor
    # a citation alone constitutes independent evidence.
    followup = dict(finding, title="Renderer startup", question="Does warm reuse transfer to the renderer?",
                    observation="A renderer trace still showed two builds.", outcome="inconclusive",
                    summary="The renderer needs a separate check.", sources=["renderer_test at 31cba98"],
                    references=[rid])
    derived = cite(**followup)["local_record"]
    head = cli(lab, "snapshot", "Inspect cross-project references")
    doc = cli(lab, "show", head, derived)
    assert doc["scope"] == "viewer" and [edge["target"] for edge in doc["inputs"] if edge["role"] == "references"] == [rid]
    copied, = search("renderer")
    assert copied["references"] == [rid] and copied["outcome"] == "inconclusive"
    assert copied["summary"] == followup["summary"] and "inspect_before_reuse" not in copied
    own, = search("renderer", project_only=True)
    assert own["record_id"] == derived and own["review"]["state"] == "incomplete"
    assert own["inspect_before_reuse"] and "summary" not in own and rid not in json.dumps(own)
    projects["engine"]["automatic_research"] = False
    config.write_text(json.dumps(settings))
    assert not search(rid)
    assert cite(error=True, references=[rid], **finding)
    hidden, = search("renderer")
    assert hidden["inspect_before_reuse"] and hidden["review"]["state"] == "incomplete"
    assert rid not in json.dumps(hidden) and "summary" not in hidden
    del projects["engine"]["automatic_research"]
    config.write_text(json.dumps(settings))
    assert search("renderer") == [copied]
    disputed = tool("engine", "capture_research", chat="correction", category="correction",
                    title="Wrong trace", summary="The trace came from the previous release.",
                    sources=["Trace header"], inputs=[{"role": "target", "target": linked["evidence"]}])
    for key in (rid, derived, "renderer"):
        alert, = search(key)
        assert alert["inspect_before_reuse"] and "summary" not in alert and "observation" not in alert, alert
        assert alert["review"]["state"] == "needs_review"
        assert alert["review"]["notices"] == [disputed["local_record"]]
    inspected = tool("viewer", "inspect_research", chat="continuation", record_id=derived)
    assert inspected["review"]["notices"] == [disputed["local_record"]]
    scoped, = search(derived, project="viewer")
    assert scoped["review"]["notices"] == [disputed["local_record"]]
    restricted, = search(derived, project_only=True)
    assert restricted["inspect_before_reuse"] and restricted["review"]["state"] == "incomplete"
    assert disputed["local_record"] not in json.dumps(restricted)
    graph = tool("viewer", "inspect_research", chat="continuation", view="related", record_id=derived, project_only=True)
    assert graph["project_only"] and graph["review"]["state"] == "incomplete"
    assert rid not in json.dumps(graph) and disputed["local_record"] not in json.dumps(graph)
    assert tool("viewer", "inspect_research", chat="continuation", view="related", record_id=rid,
                project_only=True, error=True)

    # A different Protocol client has no Codex journal. Read its exact
    # subjects only through an authorized snapshot and retain its provenance.
    path = root / "external.json"

    def deposit(doc):
        path.write_text(json.dumps(doc))
        return cli(lab, "put", path)

    subject = "trace-reader-256"
    peer = {"kind": "occurrence", "scope": "engine-v1", "subject": subject,
            "fields": {"summary": "The reader discarded the last sample."}, "inputs": []}
    native = deposit(peer)
    other = deposit({**peer, "scope": "private"})
    early = cli(lab, "snapshot", "Peer report")
    assert not search(native)
    assert cite(error=True, references=[native], **finding)
    projects["engine"]["search_head"] = early
    config.write_text(json.dumps(settings))
    external, = search(subject, limit=1)
    assert external["source"] == "protocol_snapshot" and external["scope"] == peer["scope"]
    assert external["record_id"] == native and external["head"] == early
    assert external["summary"] == peer["fields"]["summary"]
    assert search(native) == [external] and not search(other)
    assert cite(error=True, references=[other], **finding)
    adapted = cite(**dict(finding, title="Ingestion regression", references=[native]))["local_record"]
    restored = cli(lab, "snapshot", "Check prior inventory", "--root", adapted)
    saved = cli(lab, "show", restored, adapted)
    assert saved["fields"]["reference_heads"] == {native: early}
    valid, = search(adapted)
    assert valid["references"] == [native] and "inspect_before_reuse" not in valid
    notice = deposit({"scope": peer["scope"], "kind": "notice", "subject": "Reader revision",
                      "fields": {"reason": "The last sample was a footer."},
                      "inputs": [{"role": "target", "target": native}]})
    newest = cli(lab, "snapshot", "Correct peer evidence")
    assert search(subject, limit=1) == [external] and search(adapted) == [valid]
    del projects["engine"]["search_head"]
    projects["viewer"]["protocol"] = {"archive_access": True}
    config.write_text(json.dumps(settings))
    assert not search(native)
    projects["engine"]["protocol"] = {"archive_access": True}
    config.write_text(json.dumps(settings))
    for key in (native, subject, adapted):
        blocked, = search(key, limit=1)
        assert blocked["inspect_before_reuse"] and "summary" not in blocked, blocked
        assert blocked["review"]["notices"] == [notice]
    assert search(native)[0]["head"] == newest
    assert not search(other)

    # A third project must see new external corrections even when the
    # intermediate and source projects both have local Codex receipts.
    notes = root / "notes"
    notes.mkdir()
    projects["notes"] = {"workspace": str(notes), "lab": str(lab), "shared_research": True,
                         "protocol": {"archive_access": True}}
    config.write_text(json.dumps(settings))
    predecessor = tool("engine", "record_finding", chat="third-party", detail="full", **dict(finding, title="Tokenizer test"))
    linked_finding = cite(**dict(followup, title="Tokenizer findings", references=[predecessor["local_record"]]))
    dependent = linked_finding["local_record"]
    assert tool("notes", "lookup_research", topic=dependent)["hits"][0]["summary"] == followup["summary"]
    advisory = deposit({"scope": peer["scope"], "kind": "notice", "subject": "External correction",
                        "fields": {"reason": "A different corpus was used."},
                        "inputs": [{"role": "target", "target": predecessor["records"]["evidence"]}]})
    cli(lab, "snapshot", "External notice on a local reading")
    changed, = tool("notes", "lookup_research", topic=dependent)["hits"]
    assert changed["inspect_before_reuse"] and changed["review"]["notices"] == [advisory]
    assert "summary" not in changed

    # A later conclusion must retain the observation's own citations only where visible.
    checkpoint = cite(stage="observation", title="Check the original", question="Was this the same log?",
                      method="Read the footer.", observation="Two different release dates.", sources=["Footer"],
                      references=[{"record_id": native, "relation": "prior reading"}])
    closed = cite(continue_from=checkpoint["local_record"], title="Two dates", summary="Unresolved.",
                  limits="Uncertain publication date.")["local_record"]
    for view in ("record", "summary"):
        error = tool("viewer", "inspect_research", chat="continuation", view=view,
                     record_id=closed, project_only=True, error=True)
        assert all(term in error for term in ("project_only", "head", "view=evidence")), error
    assert tool("viewer", "inspect_research", chat="continuation", view="evidence",
                record_id=rid, project_only=True, error=True)
    for restricted in (False, True):
        body = tool("viewer", "inspect_research", chat="continuation", view="evidence",
                    record_id=closed, project_only=restricted)
        item, = body["findings"]
        if restricted:
            assert body["truncated"] and item["review"]["state"] == "incomplete"
            assert native not in json.dumps(body) and notice not in json.dumps(body)
            pinned = tool("viewer", "inspect_research", chat="continuation", view="record",
                          head=item["evidence_head"], record_id=closed, project_only=True)
            assert pinned["record_id"] == closed and pinned["scope"] == "viewer"
            assert native not in json.dumps(pinned) and notice not in json.dumps(pinned)
        else:
            assert item["evidence"]["inputs"] == [{"role": "references", "qualifier": "prior reading",
                                                  "target": native}]
            assert notice in item["review"]["notices"]


def delivery(root):
    lab, shadow, work, peer = (root / part for part in ("lab", "shadow", "work", "peer"))
    initialize(lab)
    initialize(shadow)
    work.mkdir()
    peer.mkdir()
    config, journal = root / "config.json", root / "journal.sqlite"
    selected = {"directory": str(lab)}
    project = {"workspace": str(work), "default_lab": "primary", "shared_research": True,
               "labs": {"primary": selected, "shadow": {"directory": str(shadow)}}}
    settings = {"nao": str(NAO), "projects": {"origin": project, "peer": {"workspace": str(peer), "lab": str(lab), "shared_research": True}}}

    def configure():
        config.write_text(json.dumps(settings))

    configure()
    env = environment(config, journal)
    measurement = {"quantity": "latency", "value": 42, "unit": "ms"}
    raw = json.dumps(measurement).encode("utf-8") + b"\r\n"
    path = work / "timing.json"
    path.write_bytes(raw)
    args = dict(title="Rerender timing", question="What was the elapsed time?", method="Read timing.json.",
                observation="One measurement took 42 ms.", sources=["timing.json produced by test_rerender"],
                summary="The fixture took 42 ms.", limits="One run.", measurement_file=path.name)
    first, second = metadata(work, "first"), metadata(work, "second")
    unavailable = root / "offline"
    lab.rename(unavailable)
    offline = value(env, "lookup_research", meta=first, topic="rerender")
    assert "local sources only" in offline["next_action"] and "existing permissions" in offline["next_action"]
    assert offline["automatic_research"] and not offline["hits"] and offline["coverage"] == "unavailable"
    assert "record_finding" in offline["next_action"] and "unavailable" in offline["local_retry"]

    def save(meta):
        return value(env, "record_finding", meta=meta, **args)

    # Concurrent requests for exactly the same finding must not create another chain.
    with ThreadPoolExecutor(2) as pool:
        pending, duplicate = list(pool.map(save, (first, first)))
    assert not pending["local_record"] and pending["pending_local"] == 4 and pending == duplicate
    assert value(env, "lookup_research", meta=first, topic="rerender")["pending_findings"] == 1
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT COUNT(*) FROM entry").fetchone()[0] == 4
        assert db.execute("SELECT COUNT(*) FROM pending_context").fetchone()[0] == 6
        assert db.execute("SELECT bytes FROM queued_payload").fetchone()[0] == raw
    path.write_text(json.dumps({**measurement, "value": 500}))
    other_finding = {**args, "title": "Independent timing", "observation": "The trace finished.",
                     "sources": ["Independent test run at 7d20eda"],
                     "summary": "The second test completed."}
    del other_finding["measurement_file"]
    assert not value(env, "record_finding", meta=first, **other_finding)["local_record"]
    unavailable.rename(lab)
    lookup = value(env, "lookup_research", meta=second, topic="rerender")
    assert lookup["pending_findings"] == 2 and not lookup["hits"]
    question = {"category": "question", "title": "New investigation", "summary": "Start a different study."}
    assert value(env, "capture_research", meta=metadata(peer, "peer"), **question)["local_record"]
    switched = metadata(work, "different")
    value(env, "select_lab", meta=switched, lab="shadow")
    assert value(env, "capture_research", meta=switched, **question)["local_record"]
    assert value(env, "retry_research_delivery", meta=switched, findings_only=True)["pending_findings"] == 0
    selected["automatic_research"] = False
    configure()
    assert not value(env, "lookup_research", meta=second, topic="rerender")["automatic_research"]
    assert value(env, "retry_research_delivery", meta=second, findings_only=True)["pending_findings"] == 2
    assert value(env, "retry_research_delivery", meta=first)["pending_local"] == 8
    del selected["automatic_research"]
    configure()
    assert not value(env, "lookup_research", meta=second, topic="rerender")["hits"]
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("UPDATE queued_payload SET bytes=?", (b"{}",))
    broken = value(env, "retry_research_delivery", meta=second, findings_only=True)
    assert broken["pending_findings"] == 1 and "do not match" in broken["local_retry"]
    independent, = value(env, "lookup_research", meta=second, topic="independent")["hits"]
    assert independent["summary"] == other_finding["summary"]
    settings["nao"] = str(root / "absent")
    configure()
    offline = value(env, "lookup_research", meta=second, topic="independent")
    assert offline["coverage"] == "unavailable" and not offline["hits"]
    settings["nao"] = str(NAO)
    configure()
    assert value(env, "lookup_research", meta=second, topic="7d20eda")["hits"] == [independent]
    assert not value(env, "lookup_research", meta=second, topic="test_rerender")["hits"]
    # An isolated letter or digit in a multiword query must not pull in
    # unrelated receipts that happen to mention a version or line number.
    noise = {**other_finding, "title": "Version B", "sources": ["build.log line 3", "shutdown.md"]}
    unrelated = value(env, "record_finding", meta=second, **noise)["local_record"]
    assert not value(env, "lookup_research", meta=second, topic="counter B cycle 3 ticks")["hits"]
    assert not value(env, "lookup_research", meta=second, topic="Westpier longitude map.md")["hits"]
    for label in ("B", "3", "Version B", "shutdown.md"):
        assert unrelated in {r["record_id"] for r in value(env, "lookup_research", meta=second, topic=label)["hits"]}
    # Missing terms must not silently broaden to unrelated keyword fragments.
    assert not value(env, "lookup_research", meta=second, topic="reboot shutdown.md")["hits"]
    explicit = value(env, "lookup_research", meta=second, topic="reboot", alternatives=["shutdown.md"])
    assert unrelated in {r["record_id"] for r in explicit["hits"]}
    assert not value(env, "lookup_research", meta=second, topic="rerender")["hits"]
    with closing(sqlite3.connect(journal)) as db, db:
        db.execute("UPDATE queued_payload SET bytes=?", (raw,))
    assert value(env, "capture_research", meta=second, **question)["local_record"]
    confirmed = value(env, "lookup_research", meta=second, topic="rerender")
    assert "pending_findings" not in confirmed
    hit, = confirmed["hits"]
    assert value(env, "lookup_research", meta=second, topic="test_rerender")["hits"] == [hit]
    assert hit["measurement"] == measurement and hit["summary"] == args["summary"]
    head = cli(lab, "snapshot", "Read the recovered finding")
    evidence = cli(lab, "show", head, hit["evidence"])
    assert evidence["fields"]["value"] == 42 and evidence["fields"]["unit"] == "ms"
    restored = root / "restored.json"
    cli(lab, "recover", "file", head, evidence["fields"]["artifact"]["descriptor"], restored, "--bytes", str(len(raw)))
    assert restored.read_bytes() == raw
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT COUNT(*) FROM pending_context").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM queued_payload").fetchone()[0] == 0
    path.write_bytes(raw)
    assert save(first)["local_record"] == hit["record_id"]
    # A retrospective must not take over a planned study in this turn.
    assert save(second)["local_record"] != hit["record_id"]
    obs = value(env, "capture_research", meta=second, category="observation", title="Trial",
                summary="A second observation.", sources=["New experiment"])
    links = value(env, "inspect_research", meta=second, view="record", record_id=obs["local_record"])["inputs"]
    planned = value(env, "capture_research", meta=second, **question)["local_record"]
    assert links == [{"role": "question", "target": planned}]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        main(Path(directory).resolve())
        delivery(Path(directory).resolve() / "delivery")
    print("PASS: cross-project recall, correction notices, isolation, concurrent retries and verified recovery.")
