"""First-use contracts through the shipped plugin, with disposable profiles only."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Barrier

from integration import ENTRY, NAO, PROTOCOL_VERSION, cli, environment, instrument_cli, metadata, value


class Profile:
    def __init__(self, base):
        self.home = base / "empty home"
        self.home.mkdir(parents=True)
        self.config = self.home / "config.json"
        self.journal = self.home / "journal.sqlite"
        self.env = environment(self.config, self.journal)
        self.env.update(HOME=str(self.home), USERPROFILE=str(self.home), CODEX_HOME=str(self.home / ".codex"))
        # Pin the tested standalone release on PATH without priming any Naome state.
        tools = base / "bin"
        tools.mkdir()
        shutil.copy2(NAO, tools / ("nao.exe" if os.name == "nt" else "nao"))
        self.env["PATH"] = str(tools) + os.pathsep + os.environ["PATH"]
        self.work = base / "existing project"
        self.work.mkdir()

    def settings(self):
        return json.loads(self.config.read_bytes())

    def edit(self, settings):
        self.config.write_text(json.dumps(settings), encoding="utf-8")

    def lookup(self, chat, folder=None, turn="first", **kwargs):
        return value(self.env, "lookup_research", meta=metadata(folder or self.work, chat, turn),
                     topic="Aperture", **kwargs)

    def save(self, chat, observation, folder=None, turn="first", **kwargs):
        return value(self.env, "record_finding", meta=metadata(folder or self.work, chat, turn),
                     title="Aperture check", question="Which aperture was selected?", method="Read the selector.",
                     observation=observation, sources=["Independent fixture"], summary=observation,
                     limits="Single session.", detail="full", **kwargs)

    def approve(self, *folders):
        settings = self.settings() if self.config.is_file() else {}
        paths = {str(Path(folder).resolve()) for folder in folders or (self.work,)}
        self.edit({**settings, "approved_workspaces": sorted(paths | set(settings.get("approved_workspaces", ())))})

    def retry(self, chat, folder=None, *, turn="first", error=False, **kwargs):
        return value(self.env, "retry_research_delivery", meta=metadata(folder or self.work, chat, turn),
                     error=error, **kwargs)

    def enroll(self, chat, folder=None):
        self.approve(folder or self.work)
        self.retry(chat, folder)
        return self.status(chat, folder)["project"]

    def lab(self, key):
        return Path(self.settings()["projects"][key]["lab"])

    def status(self, chat, folder=None):
        return value(self.env, "research_status", view="recording", meta=metadata(folder or self.work, chat, "first"))


def first_use(p):
    assert not list(p.home.iterdir())
    assert p.status("only-diagnostics")["recording"] == "workspace_unenrolled"
    assert p.lookup("one")["reason"] == "workspace_unenrolled"
    assert "approval" in p.retry("denied", error=True)
    assert not list(p.home.iterdir())
    p.edit({"automatic_setup": True})
    before = p.config.read_bytes()
    assert p.lookup("legacy")["reason"] == "workspace_unenrolled"
    assert "approval" in p.retry("legacy", error=True)
    assert p.config.read_bytes() == before and list(p.home.iterdir()) == [p.config]
    p.approve()
    before = p.config.read_bytes()
    assert p.status("only-diagnostics")["recording"] == "setup_approved"
    assert p.lookup("one")["reason"] == "setup_approved"
    assert p.config.read_bytes() == before and list(p.home.iterdir()) == [p.config]
    finish_setup(p, "one")
    result = p.lookup("one")
    assert result["automatic_research"] and not result["hits"] and result["archive_access"], result
    first = result["project"]
    lab = p.lab(first)
    assert p.home in lab.parents and (lab / "evidence.nao").is_file()
    assert not list(p.work.iterdir()) and p.status("one")["recording"] == "ready"
    assert p.lookup("one", turn="second")["project"] == p.lookup("two")["project"] == first
    with closing(sqlite3.connect(p.journal)) as db:
        assert db.execute("SELECT COUNT(*) FROM entry").fetchone()[0] == 0
        assert set(db.execute("SELECT session,turn FROM turn_route")) == {("one", "first")}
    saved = p.save("two", "Position 2.")
    assert saved["local_record"] and not saved["pending_local"]
    doc = cli(lab, "show", saved["evidence_head"], saved["local_record"])
    assert doc["scope"] == first and doc["fields"]["codex_session"] == "two"
    hit, = p.lookup("three")["hits"]
    assert hit["record_id"] == saved["local_record"]
    second = p.save("three", "Position 3.")
    assert second["local_record"] != saved["local_record"]
    for role in ("question", "plan"):
        assert saved["records"][role] == second["records"][role]
    assert not second.get("references")  # Sharing a question is not support or replication.
    assert p.save("three", "Position 3.")["local_record"] == second["local_record"]
    other = p.home.parent / "other" / p.work.name
    other.mkdir(parents=True)
    assert p.lookup("peer", other)["reason"] == "workspace_unenrolled"
    p.enroll("peer", other)
    peer = p.lookup("peer", other)
    assert peer["project"] != first and p.lab(peer["project"]) != lab and not peer["hits"]
    denied = value(p.env, "lookup_research", query=saved["local_record"], project=first,
                   meta=metadata(other, "peer"), error=True)
    assert "explicit sharing" in denied
    distinct = p.save("peer", "Position 4.", other)
    assert distinct["records"]["question"] != saved["records"]["question"]
    assert len(list(p.home.rglob("evidence.nao"))) == 2
    renamed = p.work.rename(p.work.with_name("new name"))
    assert p.lookup("renamed", renamed)["project"] == first
    assert Path(p.settings()["projects"][first]["workspace"]) != renamed.resolve()
    p.retry("renamed", renamed)
    assert Path(p.settings()["projects"][first]["workspace"]) == renamed.resolve()
    assert str(p.work) not in p.settings()["approved_workspaces"]
    p.work.mkdir()
    assert p.lookup("replacement")["reason"] == "workspace_unenrolled"
    assert len(p.settings()["projects"]) == 2


def parallel(p):
    other = p.work.with_name("simultaneous")
    other.mkdir()
    p.approve(p.work, other)
    start = Barrier(6)

    def visit(i):
        start.wait(timeout=15)
        folder = p.work if i % 2 else other
        return p.status(f"chat-{i}", folder)["recording"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(visit, range(6)))
    assert results == ["setup_approved"] * 6 and not p.journal.exists()
    start = Barrier(6)

    def enroll(i):
        start.wait(timeout=15)
        folder = p.work if i % 2 else other
        p.retry(f"chat-{i}", folder)
        return p.status(f"chat-{i}", folder)["project"]

    with ThreadPoolExecutor(max_workers=6) as pool:
        keys = list(pool.map(enroll, range(6)))
    assert keys[0] != keys[1] and keys == keys[:2] * 3
    assert len(p.settings()["projects"]) == 2 and len(list(p.home.rglob("evidence.nao"))) == 2
    with closing(sqlite3.connect(p.journal)) as db:
        assert db.execute("SELECT COUNT(*) FROM turn_route").fetchone()[0] == 6


def replacement_contention(p):
    # Hold the target across os.replace on Windows. Model that one OS error on POSIX.
    launcher = """
import errno, json, os, runpy, sys
from pathlib import Path
config = Path(os.environ["NAOME_CODEX_CONFIG"])
scenario = os.environ["NAOME_TEST_CONTENTION"]
replace = os.replace
attempts = 0

def contend(source, target):
    global attempts
    if target != config:
        return replace(source, target)
    attempts += 1
    if attempts > 1 and scenario != "always":
        return replace(source, target)
    if os.name == "nt":
        with config.open("rb"):
            try:
                replace(source, target)
            except PermissionError as error:
                assert error.winerror in (5, 32)
                blocked = error
            else:
                raise AssertionError("Replacing the open configuration unexpectedly succeeded.")
    else:
        blocked = PermissionError(errno.EACCES, "Synthetic Windows replace contention")
        blocked.winerror = 32
    if scenario == "changed":
        amended = json.loads(config.read_bytes())
        config.write_text(json.dumps({**amended, "recording_paused": True}), encoding="utf-8")
    raise blocked

os.replace = contend
entry = sys.argv[1]
sys.path.insert(0, str(Path(entry).parent))
sys.argv = [entry, "mcp"]
runpy.run_path(entry, run_name="__main__")
"""
    for scenario in ("transient", "always", "changed"):
        profile = Profile(p.home.parent / scenario)
        profile.approve()
        original = profile.config.read_bytes()
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "retry_research_delivery", "_meta": metadata(profile.work, "enroll")}}
        completed = subprocess.check_output(
            [sys.executable, "-B", "-c", launcher, str(ENTRY)],
            env={**profile.env, "NAOME_TEST_CONTENTION": scenario},
            input=(json.dumps(request) + "\n").encode(), timeout=20)
        reply = json.loads(completed)["result"]
        if scenario != "transient":
            assert reply["isError"] and not profile.journal.exists(), reply
            assert not list(profile.home.rglob("evidence.nao"))
            if scenario == "always":
                assert profile.config.read_bytes() == original
            else:
                assert profile.settings() == {**json.loads(original), "recording_paused": True}
                assert "configuration changed" in reply["content"][0]["text"]
            continue
        assert not reply["isError"], reply
        assert profile.status("enroll")["recording"] == "ready"
        assert len(profile.settings()["projects"]) == len(list(profile.home.rglob("evidence.nao"))) == 1
        assert not profile.settings()["approved_workspaces"]


def routing(p):
    def git(work, *args):
        subprocess.run(["git", "-C", str(work), *args], env=p.env, check=True, capture_output=True)

    git(p.work, "init", "-q")
    git(p.work, "-c", "user.name=Test", "-c", "user.email=test@example.invalid",
        "commit", "-q", "--allow-empty", "-m", "Fixture")
    linked, nested = p.work.with_name("linked"), p.work / "nested"
    git(p.work, "worktree", "add", "--detach", str(linked))
    nested.mkdir()
    git(nested, "init", "-q")
    name = p.enroll("main")
    assert p.lookup("linked", linked)["project"] == name
    assert p.lookup("nested", nested)["reason"] == "workspace_unenrolled"
    assert p.enroll("nested", nested) != name
    before = p.config.read_bytes()
    invalid = metadata(p.work, "ambiguous")
    invalid["x-codex-turn-metadata"]["workspaces"][str(linked)] = {}
    assert "unique workspace" in value(p.env, "lookup_research", meta=invalid, error=True, topic="test")
    assert p.config.read_bytes() == before
    settings = p.settings()
    for path in (linked, p.work):
        guard = {**settings, "excluded_workspaces": [str(path)]}
        p.edit(guard)
        assert not p.lookup("outside", linked)["automatic_research"]
        assert p.settings() == guard
    p.edit(settings)
    assert p.lookup("outside", linked)["project"] == name


def recovery(p):
    p.approve()
    saved = p.save("direct", "Position 1.")
    assert saved["local_record"]
    name = p.status("direct")["project"]
    archive = p.lab(name) / "evidence.nao"
    backup = archive.rename(archive.with_suffix(".offline"))
    assert p.status("offline")["recording"] == "archive_unavailable"
    assert p.lookup("offline")["coverage"] == "unavailable"
    queued = p.save("offline", "Position 2.")
    assert queued["pending_local"] and not queued["local_record"] and not archive.exists()
    assert not list(p.home.rglob("evidence.nao"))
    # A different valid archive at the same path must not receive the old queue.
    cli(p.lab(name), "init")
    unrelated = archive.read_bytes()
    assert p.lookup("substitute")["coverage"] == "unavailable"
    assert p.status("substitute")["recording"] == "archive_unavailable"
    assert archive.read_bytes() == unrelated
    archive.rename(archive.with_suffix(".substitute"))
    backup.rename(archive)
    found = p.lookup("after-restart")
    assert {h["observation"] for h in found["hits"]} == {"Position 1."} and found["pending_findings"] == 1
    p.retry("after-restart", project_pending=True)
    found = p.lookup("after-restart")
    assert {h["observation"] for h in found["hits"]} == {"Position 1.", "Position 2."}, found
    assert not found.get("pending_findings")
    assert len(p.lookup("reopened")["hits"]) == 2
    settings = p.settings()
    settings["projects"][name]["automatic_research"] = False
    p.edit(settings)
    assert not p.lookup("excluded")["automatic_research"] and p.status("excluded")["recording"] == "manual_only"
    settings["recording_paused"] = True
    p.edit(settings)
    assert p.status("paused")["recording"] == "paused"
    assert "paused" in p.retry("paused", error=True, project_pending=True)
    unknown = p.work.with_name("unmanaged")
    unknown.mkdir()
    assert not p.lookup("unknown", unknown)["automatic_research"]
    assert p.settings() == settings


def queued_records(p):
    name = p.enroll("first")
    archive = p.lab(name) / "evidence.nao"
    backup = archive.rename(archive.with_suffix(".offline"))
    pending = value(p.env, "capture_research", category="question", title="Aperture control",
                    summary="Which stop?", meta=metadata(p.work, "prior"))
    assert pending["pending_local"] == 1 and not pending["local_record"]
    backup.rename(archive)
    # Neither a different scope in the same archive nor a read-only request may flush it.
    peer = p.work.with_name("peer")
    peer.mkdir()
    assert not p.lookup("peer", peer)["hits"]
    readonly = metadata(p.work, "read-only")
    readonly["x-codex-turn-metadata"]["sandbox_mode"] = "read-only"
    assert value(p.env, "research_status", meta=readonly, view="recording")["recording"] == "read_only"
    assert not value(p.env, "lookup_research", topic="Aperture", meta=readonly)["hits"]
    assert "read-only" in value(p.env, "capture_research", category="question", title="Do not record",
                                summary="No write.", meta=readonly, error=True)
    with closing(sqlite3.connect(p.journal)) as db:
        assert db.execute("SELECT record FROM entry").fetchall() == [(None,)]
    assert not p.lookup("restart")["hits"]
    repaired = p.retry("restart", project_pending=True)
    assert repaired["pending_records"] == 0 and repaired["pending_findings"] == 0
    hit, = p.lookup("restart")["hits"]
    assert hit["title"] == "Aperture control"
    assert p.lookup("again")["hits"] == [hit]
    with closing(sqlite3.connect(p.journal)) as db:
        assert db.execute("SELECT record FROM entry").fetchall() == [(hit["record_id"],)]


def boundaries(p):
    for bad in ({"topic": ""}, {"topic": "ok", "project_only": "yes"}, {"topic": "ok", "query": ""},
                {"topic": "ok", "source": "other"}, {"topic": "ok", "detail": "unknown"}, {"topic": "ok", "limit": False}):
        assert value(p.env, "lookup_research", meta=metadata(p.work, "invalid"), error=True, **bad)
    assert value(p.env, "record_finding", meta=metadata(p.work, "invalid"), title="Incomplete", error=True)
    m = metadata(p.work, "readonly")
    m["x-codex-turn-metadata"]["sandbox_mode"] = "read-only"
    blocked = value(p.env, "lookup_research", meta=m, topic="sample")
    assert not blocked["automatic_research"] and blocked["reason"] == "read_only"
    assert not p.config.exists() and not p.journal.exists()
    settings = {"approved_workspaces": [str(p.work)], "excluded_workspaces": [str(p.work)]}
    p.edit(settings)
    nested = p.work / "private"
    nested.mkdir()
    for location in (p.work, nested):
        assert not p.lookup("excluded", location)["automatic_research"]
    assert not p.journal.exists() and p.settings() == settings
    p.edit({"projects": {}})
    assert not p.lookup("old-profile")["automatic_research"]
    assert p.settings() == {"projects": {}} and not p.journal.exists()
    p.config.unlink()
    other = p.home.parent / "other-project"
    other.mkdir()
    p.approve(p.work, other)
    p.retry("fresh", other)
    first = value(p.env, "lookup_research", meta=metadata(other, "fresh"), query="first visit")
    assert first["project"] and not first["hits"]
    original = p.config.read_bytes()
    assert "workspace" in p.retry("fresh", p.work, turn="moved", error=True)
    assert p.config.read_bytes() == original
    # Losing a config must never silently detach an existing journal and start over.
    p.config.unlink()
    assert not p.lookup("lost-config", other)["automatic_research"]
    assert not p.config.exists() and len(list(p.home.rglob("evidence.nao"))) == 1


def existing_profile(p):
    original = p.home / "custom-lab"
    original.mkdir()
    cli(original, "init")
    file = original / "evidence.nao"
    before = file.read_bytes()
    manual = {"workspace": str(p.work), "lab": str(original), "automatic_research": False}
    settings = {"nao": str(NAO), "projects": {"manual": manual}}
    p.edit(settings)
    folder = p.work.with_name("another")
    folder.mkdir()
    assert not p.lookup("unknown", folder)["automatic_research"]
    assert p.settings() == settings
    p.enroll("first", folder)
    new = p.lookup("first", folder)
    assert new["automatic_research"] and p.lab(new["project"]) != original
    assert not p.lookup("manual")["automatic_research"]
    assert p.settings()["projects"]["manual"] == manual and p.settings()["nao"] == str(NAO)
    assert file.read_bytes() == before and not list(folder.iterdir())
    settings = p.settings()
    settings["approved_workspaces"] = []
    p.edit(settings)
    assert p.lookup("again", folder)["project"] == new["project"]
    assert p.save("again", "Position 7.", folder)["local_record"]
    assert file.read_bytes() == before and p.settings() == settings


def legacy_managed(p):
    project = p.enroll("prepare")
    settings = p.settings()
    owned = settings["projects"][project]
    managed = owned.pop("managed_archive")
    settings["automatic_setup"] = True
    settings["personal_lab"] = {"directory": owned["lab"], "identity": managed["directory_identity"],
                               "archive_identity": managed["archive_identity"], "nao": managed["nao"],
                               "private_runtime": managed["private_runtime"]}
    p.edit(settings)
    p.journal.rename(p.home / "retained.sqlite")
    before = {path: path.read_bytes() for path in p.home.rglob("*") if path.is_file()}
    assert "original profile and reader" in p.retry("denied", error=True)
    assert "original profile and reader" in value(p.env, "research_status", view="recording",
                                                  meta=metadata(p.work, "denied"), error=True)
    assert {path: path.read_bytes() for path in p.home.rglob("*") if path.is_file()} == before


def finish_setup(p, chat):
    for _ in range(3):
        progress = p.retry(chat)
        retry = progress.get("local_retry")
        if not retry:
            return
        assert p.status(chat)["recording"] == "setup_approved" and "unavailable or timed out" in retry, (
            "Unexpected setup response", sorted(progress), p.status(chat)["recording"]
        )
    raise AssertionError("The approved archive is still initializing after three CLI timeouts.")


def interrupted_readiness(p):
    marker = p.home.parent / "delayed-status"
    runtime = instrument_cli(p.home.parent / "slow-readiness.py",
        "import time\n"
        "from pathlib import Path\n"
        f"marker = Path({str(marker)!r})\n"
        "if sys.argv[4] == 'status' and Path(sys.argv[2]).parent.name.startswith('.init-') and not marker.exists():\n"
        "    marker.touch()\n"
        "    time.sleep(2.4)\n"
        "    sys.exit(1)\n")
    p.edit({"nao": str(runtime)})
    p.approve()
    first = p.retry("setup")
    assert marker.is_file() and "unavailable or timed out" in first.get("local_retry", ""), sorted(first)
    reserved, = p.settings()["projects"].values()
    directory = Path(reserved["lab"])
    assert reserved["managed_archive"]["initializing"] and not (directory / "evidence.nao").exists()
    status = p.status("setup")
    recall = p.lookup("setup")
    assert status["recording"] == "setup_approved" and recall["coverage"] == "unavailable" and not recall["hits"]
    assert p.settings()["projects"] == {status["project"]: reserved}
    finish_setup(p, "setup")
    activated, = p.settings()["projects"].values()
    assert Path(activated["lab"]) == directory and (directory / "evidence.nao").is_file()
    assert "initializing" not in activated["managed_archive"] and p.status("setup")["recording"] == "ready"


def interrupted_setup(p):
    # The first visit happened while the explicitly selected CLI was offline.
    binary = p.home / Path(NAO).name
    p.edit({"nao": str(binary)})
    p.approve()
    receipt = p.save("offline", "Position 5.")
    assert not receipt["local_record"] and receipt["pending_local"] == 4, receipt
    project = p.settings()["projects"][p.status("offline")["project"]]
    lab = project["managed_archive"]
    assert lab["initializing"] and not list(p.home.rglob("evidence.nao"))
    shutil.copy2(NAO, binary)
    # An unrelated archive can appear in the reserved directory while the CLI is offline.
    directory = Path(project["lab"])
    cli(directory, "init")
    foreign = directory / "evidence.nao"
    original = foreign.read_bytes()
    assert p.status("foreign")["recording"] == "archive_unavailable"
    assert p.lookup("do-not-adopt")["coverage"] == "unavailable"
    assert foreign.read_bytes() == original and project in p.settings()["projects"].values()
    foreign.rename(p.home / "other.nao")
    assert p.status("recoverable")["recording"] == "setup_approved"
    assert not p.lookup("online")["hits"]
    p.retry("online", project_pending=True)
    hit, = p.lookup("online")["hits"]
    assert hit["observation"] == "Position 5."
    managed = p.settings()["projects"][p.status("online")["project"]]
    assert managed["lab"] == project["lab"] and "initializing" not in managed["managed_archive"]
    assert p.lookup("reopened")["hits"] == [hit]
    with closing(sqlite3.connect(p.journal)) as db:
        assert db.execute("SELECT COUNT(*),COUNT(DISTINCT record) FROM entry").fetchone() == (4, 4)


def incompatible_runtime(p):
    # A CLI discovered on PATH exists but does not support the release contract.
    blocked = p.home / "older"
    blocked.touch()
    runtime = instrument_cli(p.home / "nao.py",
        "from pathlib import Path\n"
        f"if Path({str(blocked)!r}).exists():\n"
        "    assert sys.argv[4:] == ['describe', '--capabilities']\n"
        "    sys.exit(1)\n")
    if os.name != "nt":
        runtime.rename(p.home / "nao")
    p.env["PATH"] = str(p.home) + os.pathsep + p.env["PATH"]
    p.approve()
    assert p.lookup("start")["reason"] == "setup_approved"
    queued = p.save("writing", "Position 3.")
    assert queued["pending_local"] == 4 and not queued["local_record"]
    settings = p.settings()
    first = p.lookup("start")
    assert first["coverage"] == "unavailable" and PROTOCOL_VERSION in queued["local_retry"]
    assert "setup has not completed" in first["local_retry"]
    assert settings["projects"][first["project"]]["managed_archive"]["initializing"]
    assert p.status("diagnostic")["recording"] == "protocol_mismatch"
    lab = p.lab(first["project"])
    original = lab.rename(lab.with_name("detached"))
    lab.mkdir()
    assert p.status("replaced")["recording"] == "archive_unavailable"
    lab.rmdir()
    original.rename(lab)
    blocked.unlink()
    assert p.status("recheck")["recording"] == "setup_approved"
    assert p.settings() == settings and not list(p.home.rglob("evidence.nao"))
    assert not p.lookup("restored")["hits"]
    p.retry("restored", project_pending=True)
    recovered, = p.lookup("restored")["hits"]
    assert recovered["observation"] == "Position 3." and p.status("ready")["recording"] == "ready"


def method_identity(p):
    p.approve()
    first = p.save("one", "Position 1.")
    second = p.save("two", "Position 2.")
    plan = first["records"]["plan"]
    assert plan == second["records"]["plan"]

    def search(topic, **options):
        return value(p.env, "lookup_research", meta=metadata(p.work, "reader"), topic=topic, **options)["hits"]

    hit, = search("selector", methods_only=True)
    assert hit["record_id"] == plan and hit["category"] == "method", hit
    assert hit["summary"] == "Read the selector." and hit["question"] == first["records"]["question"]
    assert search(plan, methods_only=True) == [hit]
    assert search("selector", methods_only=True, detail="full")[0]["record_id"] == plan
    usage = value(p.env, "inspect_research", meta=metadata(p.work, "reader"), view="record", record_id=plan)
    assert {row["record_id"] for row in usage["dependents"] if row["kind"] == "derivation"} == {
        first["local_record"], second["local_record"]}
    assert not search("Position", methods_only=True)
    assert search("selector")[0]["record_id"] == first["local_record"]


def interrupted_reservation(p):
    orphan = p.home / "Archives" / "personal-incomplete"
    orphan.mkdir(parents=True)
    private = orphan / "evidence.nao"
    private.write_bytes(b"already present")
    p.approve()
    before = p.config.read_bytes()
    error = p.retry("blocked", error=True)
    assert "Unregistered archives" in error and private.read_bytes() == b"already present"
    assert p.config.read_bytes() == before and not p.journal.exists()
    private.rename(p.home / "preserved")
    p.retry("restart")
    first = p.lookup("restart")
    assert first["automatic_research"] and p.lab(first["project"]) != orphan
    assert orphan.is_dir() and not list(orphan.iterdir())


def distinct_studies(p):
    p.approve()
    one = p.save("one", "First observation.")
    two = p.save("two", "Independent study.", new_question=True)
    three = p.save("three", "Ambiguous wording.")
    assert len({r["records"]["question"] for r in (one, two, three)}) == 3
    more = value(p.env, "record_finding", meta=metadata(p.work, "four"), title="Continuation",
                 continue_from=one["local_record"], observation="A second observation.",
                 summary="Rechecked.", limits="One new observation.", sources=["Fixture"], detail="full")
    assert more["records"]["question"] == one["records"]["question"]
    assert more["references"] == [one["local_record"]]


def main():
    with tempfile.TemporaryDirectory(prefix="naome-auto-") as tmp:
        for case in (first_use, parallel, replacement_contention, routing, recovery, queued_records, boundaries, existing_profile,
                     legacy_managed, interrupted_readiness, interrupted_setup, incompatible_runtime,
                     interrupted_reservation, distinct_studies, method_identity):
            case(Profile(Path(tmp).resolve() / case.__name__))
            print("PASS:", case.__name__)


if __name__ == "__main__":
    main()
