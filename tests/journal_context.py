"""Check provenance after offline capture, repeated requests and a change of question."""

import json
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from native_lab import Lab
from integration import NAO, call, cli, environment, initialize, start_turn, value


def concurrent_initialization(root):
    work, lab, config, journal = (root / name for name in ("work", "lab", "config.json", "journal.sqlite"))
    work.mkdir()
    initialize(lab)
    config.write_text(json.dumps({"nao": str(NAO), "projects": {"study": {"workspace": str(work), "lab": str(lab)}}}))
    env = environment(config, journal)
    with ThreadPoolExecutor(max_workers=4) as executor:
        turns = list(executor.map(lambda index: start_turn(env, work, f"first-{index}", "initial")[0], range(6)))
    assert len({m["threadId"] for m in turns}) == 6
    for meta in turns:
        assert value(env, "research_status", meta=meta)["chat_pending_local"] == 0
    assert not journal.exists()
    with ThreadPoolExecutor(max_workers=4) as executor:
        selected = list(executor.map(lambda meta: value(env, "select_lab", meta=meta, lab="default"), turns))
    assert {row["lab"] for row in selected} == {"default"}
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] > 0
        assert db.execute("SELECT count(*) FROM conversation").fetchone()[0] == len(turns)


def run(root, disconnected):
    fixture = Lab(root, "study", chat="study-chat", turn="first", native=False)
    work, lab, env, meta = fixture.workspace, fixture.path, fixture.env, fixture.meta
    if disconnected:
        lab.rename(root / "disconnected")

    def capture(category, title):
        return value(env, "capture_research", meta=meta, detail="full", category=category, title=title,
                     summary=title, sources=["Calibration log"])

    offsets = []
    for question in ("Initial calibration?", "Repeat calibration?"):
        capture("question", question)
        method = capture("method", "Compare readings")
        assert capture("method", "Compare readings")["offset"] == method["offset"]
        observation = capture("observation", "Readback agreed")
        assert capture("observation", "Readback agreed")["offset"] == observation["offset"]
        offsets.append((method["offset"], observation["offset"]))
    assert all(a != b for a, b in zip(*offsets))
    if disconnected:
        assert value(env, "research_status", meta=meta)["pending_local"] == 6
        (root / "disconnected").rename(lab)
    meta, _ = start_turn(env, work, "study-chat", "after-restart")
    assert value(env, "retry_research_delivery", meta=meta)["pending_local"] == 0
    recent = value(env, "lookup_research", meta=meta, limit=10)["records"]
    assert len(recent) == 6
    q_b, q_a = [row["record_id"] for row in recent if row["category"] == "question"]
    m_b, m_a = [row["record_id"] for row in recent if row["category"] == "method"]
    o_b, o_a = [row["record_id"] for row in recent if row["category"] == "observation"]
    head = cli(lab, "snapshot", "Compare delivered graph")
    for record, expected in ((m_a, {"question": q_a}), (m_b, {"question": q_b}),
                             (o_a, {"question": q_a, "plan": m_a}), (o_b, {"question": q_b, "plan": m_b})):
        native = cli(lab, "show", head, record)
        receipt = value(env, "inspect_research", meta=meta, view="record", record_id=record)
        assert {edge["role"]: edge["target"] for edge in native["inputs"]} == expected
        assert {edge["role"]: edge["target"] for edge in receipt["inputs"]} == expected
        assert len(expected) == len(receipt["inputs"]) == len(native["inputs"])
    dependents = value(env, "inspect_research", meta=meta, view="record", record_id=m_a)["dependents"]
    assert {row["record_id"] for row in dependents} == {o_a}


def dependent_coverage(root):
    work, foreign_work, lab, config, journal = (root / name for name in
                                               ("work", "foreign", "lab", "config.json", "journal.sqlite"))
    work.mkdir()
    foreign_work.mkdir()
    initialize(lab)
    config.write_text(json.dumps({"nao": str(NAO), "projects": {
        "study": {"workspace": str(work), "lab": str(lab)},
        "foreign": {"workspace": str(foreign_work), "lab": str(lab)},
    }}))
    env = environment(config, journal)
    meta, _ = start_turn(env, work, "coverage", "write")
    foreign, _ = start_turn(env, foreign_work, "hidden", "write")
    value(env, "select_lab", meta=foreign, lab="default")
    target = value(env, "capture_research", meta=meta, category="question",
                   title="Check dependency coverage", summary="Compare the bounded view.", sources=[])["local_record"]

    def add(project, start, stop, kind="plan"):
        roles = ("target",) if kind == "notice" else ("question", "references")
        inputs = [{"role": role, "target": target} for role in roles]
        body = json.dumps({"kind": kind, "scope": project, "subject": "Dependent method", "fields": {}, "inputs": inputs})
        with closing(sqlite3.connect(journal)) as db, db:
            session = db.execute("SELECT session FROM binding WHERE project=?", (project,)).fetchone()[0]
            for offset in range(start, stop):
                identifier = f"1:0:{offset:064x}"
                db.execute("INSERT INTO entry(session,offset,event,document,record) VALUES(?,?,?,?,?)",
                           (session, offset, f"research:fixture-{offset}", body, identifier))
                db.executemany("INSERT INTO journal_link VALUES(?,?,?,'')",
                               ((identifier, edge["role"], target) for edge in inputs))

    def inspect(view):
        return value(env, "inspect_research", meta=meta, record_id=target, view=view)

    add("foreign", 100, 103)
    add("study", 1, 65)
    summary, full = inspect("summary"), inspect("record")
    assert not summary["limited_coverage"] and not full["limited_coverage"]
    assert "dependents" not in summary and len(full["dependents"]) == 64
    assert full["dependents"][0]["roles"] == ["question", "references"]
    add("study", 65, 66)
    summary, full = inspect("summary"), inspect("record")
    assert summary["limited_coverage"] and full["limited_coverage"]
    assert [row["record_id"] for row in full["dependents"]] == [
        f"1:0:{offset:064x}" for offset in range(65, 1, -1)
    ]
    card = call(env, "show_research", meta=meta, record_id=target)
    assert not card["isError"] and json.loads(card["content"][0]["text"]) == summary

    # Foreign notices cannot exhaust the local correction budget. An extra
    # local notice must flag incomplete coverage without hiding the first 128.
    add("foreign", 103, 105, "notice")
    add("study", 200, 328, "notice")
    expected = [f"1:0:{i:064x}" for i in range(200, 328)]
    review = inspect("summary")["review"]
    assert review["notices"] == expected and not review["limited_coverage"]
    add("study", 328, 329, "notice")
    review = inspect("summary")["review"]
    assert review["notices"] == expected and review["limited_coverage"] and review["state"] == "needs_review"


if __name__ == "__main__":
    for disconnected in (False, True):
        with tempfile.TemporaryDirectory() as directory:
            run(Path(directory).resolve(), disconnected)
    with tempfile.TemporaryDirectory() as directory:
        dependent_coverage(Path(directory).resolve())
    with tempfile.TemporaryDirectory() as directory:
        concurrent_initialization(Path(directory).resolve())
    print("PASS: durable offline links, scoped dependency coverage and concurrent journal initialization.")
