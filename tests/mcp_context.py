"""Verify Codex-provided identity, workspace checks and stale-request isolation."""

import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from integration import NAO, call, environment, initialize, metadata, value


def check(root):
    one, two, config, journal = (root / part for part in ("one", "two", "config.json", "journal.sqlite"))
    one.mkdir()
    two.mkdir()
    for folder in ("lab1", "lab2"):
        initialize(root / folder)
    projects = {"one": {"workspace": str(one), "lab": str(root / "lab1")},
                "two": {"workspace": str(two), "lab": str(root / "lab2")}}
    config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))
    env = environment(config, journal)
    active = metadata(one, "local", "first", 200)
    active["x-codex-turn-metadata"]["workspaces"][str(one)] = {"remote": "never persist this metadata"}
    invalid = [None, "not a mapping", {}, {**active, "threadId": "other"},
               metadata(one, "local", "", 200), metadata(one, "local", "bad-clock", True),
               metadata("relative", "local", "bad-root")]
    many = metadata(one, "local", "ambiguous")
    many["x-codex-turn-metadata"]["workspaces"][str(two)] = {}
    invalid.append(many)
    for context in invalid:
        assert "unique workspace" in value(env, "lookup_research", meta=context, topic="test", error=True)
    assert value(env, "show_research", view="recording")["recording"] == "turn_unbound"
    assert value(env, "research_status", view="recording")["recording"] == "turn_unbound"
    assert value(env, "lookup_research", meta=metadata(root, "unrelated"), topic="test") == {
        "automatic_research": False, "reason": "workspace_unenrolled", "coverage": "unavailable", "hits": [],
    }
    assert not journal.exists()
    quiet = call(env, "research_status", meta=active, view="recording")
    assert not quiet["isError"] and not {"_meta", "structuredContent"} & quiet.keys()
    card = call(env, "show_research", meta=active, view="recording")
    assert json.loads(quiet["content"][0]["text"]) == card["structuredContent"] == {
        "project": "one", "lab": "default", "view": "recording", "recording": "ready",
    }
    # Optional card labels confirm the current route. They cannot select another one.
    for labels in ({"project": "one"}, {"lab": "default"}, {"project": "one", "lab": "default"}):
        assert call(env, "show_research", meta=active, view="recording", **labels) == card
        assert call(env, "research_status", meta=active, view="recording", **labels)["isError"]
    for labels in ({"project": "two"}, {"lab": "elsewhere"}, {"query": "one"}, {"project": None}):
        assert call(env, "show_research", meta=active, view="recording", **labels)["isError"]
    assert call(env, "show_research", view="recording", project="one")["isError"]
    assert call(env, "research_status", meta=active, view="recording", lab="other")["isError"]
    assert call(env, "research_status", meta=active, view="question")["isError"]
    assert not journal.exists()
    for key in ("binding_token", "_meta", "workspace"):
        assert call(env, "lookup_research", meta=active, **{key: str(two)})["isError"]
    question = {"category": "question", "title": "Index selection", "summary": "Check the query."}
    first = value(env, "capture_research", meta=active, **question)
    assert first["local_record"]
    # A previously unseen but older call cannot take ownership of the thread.
    late = metadata(one, "local", "late", 100)
    assert "no longer" in value(env, "capture_research", meta=late, error=True, **question)
    other = root / "not-enrolled"
    other.mkdir()
    for clock in (None, 50, 200):
        assert value(env, "lookup_research", meta=metadata(other, "local", f"outside-{clock}", clock), error=True)
        assert value(env, "capture_research", meta=active, **question) == first
    assert "workspace changed" in value(env, "lookup_research", meta=metadata(two, "local", "first", 200), error=True)
    new = metadata(one, "local", "next", 300)
    before = journal.read_bytes()
    assert value(env, "research_status", meta=new)["project"] == "one"
    assert journal.read_bytes() == before
    assert value(env, "select_lab", meta=new, lab="default")["project"] == "one"
    assert "no longer" in value(env, "lookup_research", meta=active, error=True)
    assert "different workspace" in value(env, "capture_research", meta=metadata(two, "local", "moved", 400),
                                          error=True, **question)
    assert not value(env, "lookup_research", meta=metadata(two, "another"))["records"]
    projects["two"]["automatic_research"] = False
    config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))
    assert value(env, "show_research", meta=metadata(two, "another"), view="recording")["recording"] == "manual_only"
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT COUNT(*) FROM entry").fetchone()[0] == 1
        assert "never persist" not in "\n".join(db.iterdump())


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        check(Path(directory).resolve())
    print("PASS: host metadata, stale and ambiguous workspaces, recording status and minimal persistence.")
