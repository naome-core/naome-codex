"""Check provenance after offline capture, repeated requests and a change of question."""

import json
import os
import sqlite3
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

from integration import NAO, call, cli, initialize, invoke, prompt, value


def concurrent_initialization(root):
    work, lab, config, journal = (root / name for name in ("work", "lab", "config.json", "journal.sqlite"))
    work.mkdir()
    initialize(lab)
    config.write_text(json.dumps({"nao": str(NAO), "projects": {"study": {"workspace": str(work), "lab": str(lab)}}}))
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(journal))
    with ThreadPoolExecutor(max_workers=4) as executor:
        tokens = list(executor.map(lambda index: prompt(env, work, f"first-{index}", "initial")[0], range(6)))
    assert len(set(tokens)) == 6
    for token in tokens:
        assert value(env, "research_status", binding_token=token)["chat_pending_local"] == 0
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] > 0
        assert db.execute("SELECT count(*) FROM conversation").fetchone()[0] == len(tokens)


def run(root, disconnected):
    work, lab, config = (root / name for name in ("work", "lab", "config.json"))
    work.mkdir()
    initialize(lab)
    config.write_text(json.dumps({"nao": str(NAO), "projects": {"study": {"workspace": str(work), "lab": str(lab)}}}))
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
    token, _ = prompt(env, work, "study-chat", "first")
    if disconnected:
        lab.rename(root / "disconnected")

    def capture(category, title):
        return value(env, "capture_research", binding_token=token, detail="full", category=category, title=title,
                     summary=title, sources=["Calibration log"])

    callback = {"hook_event_name": "PostToolUse", "cwd": str(work), "session_id": "study-chat", "turn_id": "first",
                "tool_name": "meter", "tool_use_id": "reading", "tool_input": {}, "tool_response": {"exit_code": 0}}
    offsets = []
    for question in ("Initial calibration?", "Repeat calibration?"):
        capture("question", question)
        method = capture("method", "Compare readings")
        assert capture("method", "Compare readings")["offset"] == method["offset"]
        observation = capture("observation", "Readback agreed")
        assert capture("observation", "Readback agreed")["offset"] == observation["offset"]
        offsets.append((method["offset"], observation["offset"]))
        invoke(env, "hook", callback)
    assert all(a != b for a, b in zip(*offsets))
    if disconnected:
        assert value(env, "research_status", binding_token=token)["pending_local"] == 6
        (root / "disconnected").rename(lab)
    token, _ = prompt(env, work, "study-chat", "after-restart")
    assert value(env, "retry_research_delivery", binding_token=token)["pending_local"] == 0
    recent = value(env, "lookup_research", binding_token=token, limit=10)["records"]
    assert len(recent) == 6
    q_b, q_a = [row["record_id"] for row in recent if row["category"] == "question"]
    m_b, m_a = [row["record_id"] for row in recent if row["category"] == "method"]
    o_b, o_a = [row["record_id"] for row in recent if row["category"] == "observation"]
    callback_id = value(env, "archive_tool_event", binding_token=token, tool_call_id="reading")["local_record"]
    head = cli(lab, "snapshot", "Compare delivered graph")
    for record, expected in ((m_a, {"question": q_a}), (m_b, {"question": q_b}),
                             (o_a, {"question": q_a, "plan": m_a}), (o_b, {"question": q_b, "plan": m_b}),
                             (callback_id, {"question": q_a, "plan": m_a})):
        native = cli(lab, "show", head, record)
        receipt = value(env, "inspect_research", binding_token=token, view="record", record_id=record)
        assert {edge["role"]: edge["target"] for edge in native["inputs"]} == expected
        assert {edge["role"]: edge["target"] for edge in receipt["inputs"]} == expected
        assert len(expected) == len(receipt["inputs"]) == len(native["inputs"])
    dependents = value(env, "inspect_research", binding_token=token, view="record", record_id=m_a)["dependents"]
    assert {row["record_id"] for row in dependents} == {callback_id, o_a}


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
    env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(journal))
    token, _ = prompt(env, work, "coverage", "write")
    prompt(env, foreign_work, "hidden", "write")
    target = value(env, "capture_research", binding_token=token, category="question",
                   title="Check dependency coverage", summary="Compare the bounded view.", sources=[])["local_record"]
    inputs = [{"role": role, "target": target} for role in ("question", "references")]

    def add(project, start, stop):
        body = json.dumps({"kind": "plan", "scope": project, "subject": "Dependent method", "fields": {}, "inputs": inputs})
        with closing(sqlite3.connect(journal)) as db, db:
            session = db.execute("SELECT session FROM binding WHERE project=?", (project,)).fetchone()[0]
            for offset in range(start, stop):
                identifier = f"1:0:{offset:064x}"
                db.execute("INSERT INTO entry(session,offset,event,document,record) VALUES(?,?,?,?,?)",
                           (session, offset, f"research:fixture-{offset}", body, identifier))
                db.executemany("INSERT INTO journal_link VALUES(?,?,?,'')",
                               ((identifier, edge["role"], target) for edge in inputs))

    def inspect(view):
        return value(env, "inspect_research", binding_token=token, record_id=target, view=view)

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
    card = call(env, "show_research", binding_token=token, record_id=target)
    assert not card["isError"] and json.loads(card["content"][0]["text"]) == summary


if __name__ == "__main__":
    for disconnected in (False, True):
        with tempfile.TemporaryDirectory() as directory:
            run(Path(directory).resolve(), disconnected)
    with tempfile.TemporaryDirectory() as directory:
        dependent_coverage(Path(directory).resolve())
    with tempfile.TemporaryDirectory() as directory:
        concurrent_initialization(Path(directory).resolve())
    print("PASS: durable offline links, scoped dependency coverage and concurrent journal initialization.")
