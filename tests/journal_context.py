"""Check provenance after offline capture, repeated requests and a change of question."""

import json
import os
import tempfile
from pathlib import Path

from integration import NAO, cli, initialize, invoke, prompt, value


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
        assert value(env, "research_status", binding_token=token)["pending_local"] == 7
        (root / "disconnected").rename(lab)
    token, _ = prompt(env, work, "study-chat", "after-restart")
    assert value(env, "retry_research_delivery", binding_token=token)["pending_local"] == 0
    recent = value(env, "lookup_research", binding_token=token, limit=10)["records"]
    assert len(recent) == 6
    q_b, q_a = [row["record_id"] for row in recent if row["category"] == "question"]
    m_b, m_a = [row["record_id"] for row in recent if row["category"] == "method"]
    o_b, o_a = [row["record_id"] for row in recent if row["category"] == "observation"]
    callback_id = value(env, "inspect_research", binding_token=token, tool_call_id="reading")["record_id"]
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


if __name__ == "__main__":
    for disconnected in (False, True):
        with tempfile.TemporaryDirectory() as directory:
            run(Path(directory).resolve(), disconnected)
    print("PASS: two independent questions, durable offline links, retries and late hook replay.")
