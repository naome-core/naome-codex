"""Exercise Codex MCP routing and stdio tools against the standalone Protocol release."""

import json
import os
import subprocess
import sys
import shutil
import tempfile
from functools import lru_cache
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENTRY = ROOT / "plugin" / "entry.py"
NAO = Path(os.environ.get("NAO_TEST_BINARY", shutil.which("nao") or str(Path.home() / ".cargo/bin" / ("nao.exe" if os.name == "nt" else "nao"))))
RELEASE = json.loads((ROOT / "plugin" / "protocol-release.json").read_text(encoding="utf-8"))
PROTOCOL_VERSION = RELEASE["protocol_version"]


def instrument_cli(script, code):
    """Intercept selected calls in a fixture, forwarding the rest to the real release."""
    script.write_text(f"#!{sys.executable}\nimport sys\nif len(sys.argv) == 1: sys.exit(0)\n"
                      + code + "\nimport subprocess\n"
                      + f"sys.exit(subprocess.call([{str(NAO)!r}, *sys.argv[1:]]))\n", encoding="utf-8")
    if os.name == "nt":
        launcher = script.with_suffix(".cmd")
        launcher.write_text(f'@"{sys.executable}" "%~dp0{script.name}" %*\n', encoding="utf-8")
        return launcher
    script.chmod(0o700)
    if sys.platform == "darwin":
        # A newly written executable's first launch can exceed the CLI deadline.
        # Start only the fixture here, without invoking its intercept or Protocol.
        subprocess.run([script], check=True, timeout=15)
    return script


@lru_cache(maxsize=1)
def version():
    return subprocess.check_output([NAO, "--version"], encoding="utf-8").strip()


def cli_output(lab, *args, data=None):
    raw = subprocess.check_output([NAO, "--db", lab / "evidence.nao", "--full-ids", *args],
                                  input=json.dumps(data) if data is not None else "", encoding="utf-8")
    report = json.loads(raw)
    assert {"status", "data", "next_action", "effect"} <= report.keys()
    return report


def cli(lab, *args):
    return cli_output(lab, *args)["data"]


def inventory(lab, head, **filters):
    return cli_output(lab, "search", "--head", head, "--inventory", "4096", "--filter", "-",
                      data={"all": [{k: v} for k, v in filters.items()]})["data"]


def initialize(lab):
    lab.mkdir(parents=True)
    cli(lab, "init")


def environment(config, journal=None):
    """Give each test process the selected config and its own journal."""
    state = journal or config.with_name("journal.sqlite")
    return dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(state))


def invoke(env, mode, payload):
    raw = subprocess.check_output([sys.executable, ENTRY, mode], input=json.dumps(payload) + "\n",
                                  encoding="utf-8", env=env, timeout=35)
    return json.loads(raw)


def call(env, name, meta=None, **arguments):
    return invoke(env, "mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
        "_meta": meta, "name": name, "arguments": arguments,
    }})["result"]


def value(env, name, error=False, **arguments):
    result = call(env, name, **arguments)
    assert result["isError"] == error, result
    text = result["content"][0]["text"]
    return text if error else json.loads(text)


def metadata(workspace, thread, turn="turn-one", started=None):
    context = {"thread_id": thread, "turn_id": turn, "workspaces": {str(workspace): {}}}
    if started is not None:
        context["turn_started_at_unix_ms"] = started
    return {"threadId": thread, "x-codex-turn-metadata": context}


def start_turn(env, workspace, session, turn="turn-one"):
    meta = metadata(workspace, session, turn)
    return meta, value(env, "research_status", meta=meta)


def main():
    expected_version = f"nao {PROTOCOL_VERSION}"
    installed_version = version()
    assert installed_version == expected_version, installed_version
    with tempfile.TemporaryDirectory(prefix="naome-codex-integration-") as scratch:
        temp = Path(scratch)
        lab = temp / "lab"
        initialize(lab)
        installed_protocol = cli(lab, "describe", "--capabilities")["version"]
        assert f"nao {installed_protocol}" == installed_version, installed_protocol
        work = temp / "work"
        work.mkdir()
        subprocess.run(["git", "init", "-q", str(work)], check=True)
        desk = temp / "desk"
        desk.mkdir()
        others = temp / "unrelated"
        others.mkdir()
        projects = {
            "repo-research": {"workspace": str(work), "lab": str(lab), "shared_research": True},
            "desk-research": {"workspace": str(desk), "lab": str(lab), "shared_research": True},
        }
        config = temp / "config.json"
        config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))
        env = environment(config, temp / "queue.sqlite")

        def mcp(messages):
            wire = "".join(json.dumps({"jsonrpc": "2.0", **item}) + "\n" for item in messages)
            output = subprocess.check_output([sys.executable, ENTRY, "mcp"], input=wire, encoding="utf-8", env=env)
            return [json.loads(line) for line in output.splitlines()]

        def call_tool(name, meta, **kwargs):
            return mcp([{"id": 5, "method": "tools/call", "params": {
                "_meta": meta, "name": name, "arguments": kwargs,
            }}])[0]["result"]

        def tool(name, meta, **kwargs):
            row = call_tool(name, meta, **kwargs)
            return row["isError"], row["content"][0]["text"]

        def context_for(workspace, session, turn="turn-one"):
            return start_turn(env, workspace, session, turn)[0]

        assert tool("lookup_research", metadata(others, "unrelated"))[0]
        assert not (temp / "queue.sqlite").exists()

        uri = "ui://naome/research-card-v8.html"
        unknown_uri = "ui://naome/research-card-v1.html"
        previous_uri = "ui://naome/research-card-v6.html"
        responses = mcp([{"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-11-25"}},
                         {"method": "notifications/initialized"}, {"id": 2, "method": "tools/list"},
                         {"id": 3, "method": "resources/list"},
                         {"id": 4, "method": "resources/read", "params": {"uri": uri}},
                         {"id": 5, "method": "resources/read", "params": {"uri": "ui://naome/unknown.html"}},
                         {"id": 6, "method": "resources/templates/list"},
                         {"id": 7, "method": "resources/read", "params": {"uri": unknown_uri}},
                         {"id": 8, "method": "resources/read", "params": {"uri": previous_uri}}])
        assert responses[0]["result"]["protocolVersion"] == "2025-11-25"
        assert "resources" in responses[0]["result"]["capabilities"]
        manifest = json.loads((ROOT / "plugin" / "plugin.json").read_text())
        assert responses[0]["result"]["serverInfo"]["version"] == manifest["version"]
        instructions = responses[0]["result"]["instructions"]
        assert len(instructions) <= 512 and "lookup_research" in instructions and "record_finding" in instructions
        assert "binding_token" not in json.dumps(responses[1])
        descriptors = {item["name"]: item for item in responses[1]["result"]["tools"]}
        assert descriptors.keys() == {
            "create_project", "research_status", "select_lab", "resume_research",
            "lookup_research", "show_research", "inspect_research", "assess_research", "capture_research", "retry_research_delivery",
            "record_finding", "propose_research", "investigate_research", "compare_research", "review_research", "exchange_research",
        }
        assert descriptors["lookup_research"]["annotations"]["readOnlyHint"] is True
        assert descriptors["capture_research"]["annotations"]["readOnlyHint"] is False
        for descriptor in descriptors.values():
            assert all(type(descriptor["annotations"][field]) is bool
                       for field in ("readOnlyHint", "destructiveHint", "openWorldHint"))
        assert "delivery" not in descriptors["capture_research"]["inputSchema"]["properties"]
        card_tools = {name: item["_meta"] for name, item in descriptors.items() if "_meta" in item}
        assert card_tools.keys() == {"show_research"}
        assert all(meta == {"ui": {"resourceUri": uri}, "openai/ui": {"preferredModelDisplayMode": "inline"}}
                   for meta in card_tools.values())
        mime = "text/html;profile=mcp-app"
        assert responses[2]["result"]["resources"] == [{"uri": uri, "name": "Naome research block", "mimeType": mime}]
        resource, = responses[3]["result"]["contents"]
        assert resource["uri"] == uri and resource["mimeType"] == mime
        assert resource["_meta"]["openai/ui"]["availableDisplayModes"] == ["inline"]
        assert resource["_meta"]["openai/widgetShowCodexWidgetInline"] is True
        assert resource["_meta"]["openai/widgetMinFrameHeight"] == 0
        assert resource["_meta"]["openai/widgetHeightHint"] == 104
        assert "__NAOME_CARD_" not in resource["text"]
        assert json.dumps(PROTOCOL_VERSION) in resource["text"]
        assert "ui/initialize" in resource["text"]
        assert responses[4]["error"]["code"] == -32002
        assert responses[5]["result"] == {"resourceTemplates": []}
        assert responses[6]["error"]["code"] == -32002
        assert responses[7]["error"]["code"] == -32002

        def show_local(node, identifier):
            snapshot = cli(node, "snapshot", "Integration local readback",
                           "--root", identifier)
            return cli(node, "show", snapshot, identifier)

        meta = context_for(work, "repository-session", "offline-capture")
        assert json.loads(tool("research_status", meta)[1])["pending_local"] == 0
        empty = call_tool("lookup_research", meta)
        assert json.loads(empty["content"][0]["text"])["records"] == []
        assert "structuredContent" not in empty
        assert call_tool("show_research", meta)["structuredContent"]["records"] == []
        bad_show = call_tool("show_research", meta, view="question")
        assert bad_show["isError"] and bad_show["structuredContent"] == {"display_error": True}
        first_lookup = call_tool("lookup_research", meta, query="calibration")
        assert not first_lookup["isError"] and "structuredContent" not in first_lookup
        fresh = json.loads(first_lookup["content"][0]["text"])
        assert fresh == {"project": "repo-research", "lab": "default", "scope": "repo-research",
                         "source": "codex_archive_receipts", "mode": "protocol_search", "hits": [],
                         "coverage": "limited", "limited_coverage": True}
        hypothesis = call_tool("capture_research", meta, category="hypothesis",
                               title="Offline hypothesis", summary="The archive is available locally.", sources=[], display=True)
        status = json.loads(hypothesis["content"][0]["text"])
        assert not hypothesis["isError"]
        assert status["pending_local"] == 0
        origin = status["local_record"]
        offline = show_local(lab, origin)
        assert offline["subject"] == "Offline hypothesis" and "naome_job" not in offline["fields"]
        assert hypothesis["structuredContent"]["record_id"] == origin
        failed, message = tool("capture_research", meta, category="hypothesis", title="Assigned",
                               summary="This call requests a removed destination.", sources=[], delivery="assigned")
        assert failed and "Invalid research record arguments" in message
        for retired in ("record_research", "search_research", "list_recent_research"):
            assert "Unknown NAOME tool" in tool(retired, meta)[1]

        summary = "The recovered archive contained the record and its references. " * 4
        sources = ["Synthetic fixture: <sample label>", "Synthetic fixture: archive readback"]
        citation = {"role": "references", "target": origin}
        retired, message = tool("capture_research", meta, category="result", title="Offline readback",
                                summary=summary, sources=sources, linked_records=[origin])
        assert retired and "Invalid research record arguments" in message
        recorded = call_tool("capture_research", meta, category="result", title="  Offline readback  ",
                             summary=summary, sources=sources, inputs=[citation, citation], display=True)
        assert not recorded["isError"]
        record = json.loads(recorded["content"][0]["text"])["local_record"]
        card = recorded["structuredContent"]
        assert card["record_id"] == record
        assert card["project"] == "repo-research"
        assert (card["title"], card["category"], card["lab"]) == ("Offline readback", "result", "default")
        assert len(card["summary"]) <= 160 and card["summary"].endswith("…")
        assert recorded["_meta"] == {"naome/research-block": {
            "record_id": record, "summary": summary.strip(), "sources": sources, "linked_records": [origin],
        }}
        assert "x-codex-turn-metadata" not in json.dumps(recorded) and sources[0] not in json.dumps(card)
        archived = show_local(lab, record)
        assert archived["subject"] == card["title"]
        assert archived["fields"]["summary"] == summary.strip() and archived["fields"]["sources"] == sources
        assert [(entry["role"], entry["target"]) for entry in archived["inputs"]] == [("references", origin)]
        short_receipt = call_tool("capture_research", meta, category="result", title=card["title"],
                                  summary=summary, sources=sources, inputs=[citation])
        assert set(short_receipt) == {"isError", "content"} and not short_receipt["isError"]
        assert json.loads(short_receipt["content"][0]["text"])["local_record"] == record
        shown = call_tool("show_research", meta, record_id=record)
        assert not shown["isError"] and shown["structuredContent"] == recorded["structuredContent"]
        assert shown["_meta"] == recorded["_meta"]

        # A newer receipt in a different project must stay separate even on a shared lab.
        other_context = context_for(desk, "other-project-receipts")
        other = call_tool("capture_research", other_context, category="hypothesis",
                          title="Other project's receipt", summary="This lab is shared by two projects.", sources=[], display=True)
        assert not other["isError"] and other["structuredContent"]["record_id"] != record
        reader = context_for(work, "reader-session")

        config.write_text(json.dumps({"nao": str(temp / "unavailable"), "projects": projects}))
        queued = call_tool("capture_research", meta, category="method",
                           title="Deferred locally", summary="Repeat the readback.", sources=[])
        status = json.loads(queued["content"][0]["text"])
        assert not queued["isError"] and status["pending_local"] == 1 and status["local_record"] is None
        assert "structuredContent" not in queued and "_meta" not in queued
        pending_receipt = call_tool("capture_research", meta, category="method",
                                    title="Deferred locally", summary="Repeat the readback.", sources=[])
        assert set(pending_receipt) == {"isError", "content"} and not pending_receipt["isError"]
        pending = json.loads(pending_receipt["content"][0]["text"])
        assert pending["local_record"] is None and pending["pending_local"] == 1 and pending["local_retry"]
        rejected_capture = call_tool("capture_research", meta, category="result",
                                     title="Missing evidence", summary="This result needs provenance.", sources=[])
        assert rejected_capture["isError"] and set(rejected_capture) == {"isError", "content"}
        assert "need evidence references" in rejected_capture["content"][0]["text"]
        recent_result = call_tool("lookup_research", reader, limit=10, detail="full", display=True)
        assert not recent_result["isError"], recent_result
        recent = recent_result["structuredContent"]
        displayed = call_tool("show_research", reader, limit=10)
        assert all(displayed[key] == recent_result[key] for key in ("structuredContent", "_meta"))
        assert recent_result["_meta"] == {"naome/research-details": {
            record: {"summary": summary.strip(), "sources": sources, "linked_records": [origin]},
            origin: {"summary": "The archive is available locally.", "sources": [], "linked_records": [],
                     "review": {"state": "no_known_correction", "basis": "journal", "notices": [], "limited_coverage": False}},
        }}
        assert (recent["project"], recent["lab"], recent["source"]) == (
            "repo-research", "default", "codex_archive_receipts")
        assert [item["record_id"] for item in recent["records"]] == [record, origin]
        assert recent["records"][0] == {
            "record_id": record, "title": "Offline readback", "category": "result",
            "captured_at": archived["fields"]["captured_at"],
            "preview": card["summary"],
        }
        assert summary.strip() not in json.dumps(recent)
        assert sources[0] not in json.dumps(recent)
        background = call_tool("lookup_research", reader, detail="full")
        assert set(background) == {"isError", "content"} and not background["isError"]
        lookup, = json.loads(background["content"][0]["text"])["records"]
        assert (lookup["record_id"], lookup["summary"], lookup["sources"], lookup["linked_records"]) == (
            record, summary.strip(), sources, [origin],
        )
        # Recent receipts survive an outage. Keyword search must be backed by Protocol.
        offline = call_tool("lookup_research", reader, query="REFERENCES READBACK")
        assert offline["isError"] and "unavailable" in offline["content"][0]["text"]
        config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))
        keyword = call_tool("lookup_research", reader, query="REFERENCES READBACK", limit=1)
        assert not keyword["isError"] and "structuredContent" not in keyword
        matches = json.loads(keyword["content"][0]["text"])
        assert matches["mode"] == "protocol_search" and matches["source"] == "codex_archive_receipts"
        assert matches["coverage"] == "limited" and matches["limited_coverage"] and "head" not in matches
        assert [hit["record_id"] for hit in matches["hits"]] == [record]
        assert not matches["hits"][0]["exact_id"]
        shown = call_tool("show_research", reader, query=record)
        assert not shown["isError"] and shown["structuredContent"]["record_id"] == record
        assert shown["_meta"]["naome/research-block"]["summary"] == summary.strip()
        pending_search = call_tool("lookup_research", reader, query="Deferred")
        assert not pending_search["isError"] and json.loads(pending_search["content"][0]["text"])["hits"] == []
        other_record = other["structuredContent"]["record_id"]
        foreign = call_tool("lookup_research", reader, query=other_record)
        assert not foreign["isError"] and json.loads(foreign["content"][0]["text"])["hits"] == []
        explicit = call_tool("lookup_research", reader, query=other_record, project="desk-research")
        assert not explicit["isError"] and json.loads(explicit["content"][0]["text"])["hits"][0]["record_id"] == other_record
        scoped_projects = {**projects, "repo-research": {**projects["repo-research"], "search_scope": "study"}}
        config.write_text(json.dumps({"nao": str(NAO), "projects": scoped_projects}))
        scoped = call_tool("lookup_research", reader, query=record)
        assert not scoped["isError"]
        report = json.loads(scoped["content"][0]["text"])
        assert report["scope"] == "study" and report["hits"] == []
        assert call_tool("show_research", reader)["structuredContent"]["records"] == recent["records"][:1]
        assert tool("show_research", reader, limit=True)[0]
        assert tool("show_research", reader, lab="other")[0]
        config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))
        expired = meta
        meta = context_for(work, "repository-session", "offline-retry")
        assert not call_tool("select_lab", meta, lab="default")["isError"]
        rejected = call_tool("capture_research", expired, category="method",
                             title="Expired", summary="A previous turn cannot write.", sources=[])
        assert rejected["isError"] and "structuredContent" not in rejected and "_meta" not in rejected
        assert tool("show_research", expired)[0]
        recovered = json.loads(tool("retry_research_delivery", meta)[1])
        assert recovered["pending_local"] == 0
        assert show_local(lab, recovered["local_record"])["subject"] == "Deferred locally"
        assert call_tool("show_research", reader)["structuredContent"]["records"][0]["record_id"] == (
            recovered["local_record"])

        # Rename the enrolled workspace and preserve its journal, then read a second
        # project in the same chat. Both projects use a lab named default.
        other_head = cli(lab, "snapshot", "Approved project switch fixture", "--root", other_record)
        own_head = cli(lab, "snapshot", "Approved renamed project fixture", "--root", record)
        renamed = {
            "repo": {**projects["repo-research"], "archive_scope": "repo-research", "search_head": own_head},
            "other-research": {**projects["desk-research"], "archive_scope": "desk-research", "search_head": other_head},
        }
        config.write_text(json.dumps({"nao": str(NAO), "projects": renamed}))
        assert not call_tool("select_lab", reader, lab="default")["isError"]
        for turn in ("renamed-project", "explicit-project"):
            previous = reader
            reader = context_for(work, "reader-session", turn)
            assert not call_tool("select_lab", reader, lab="default")["isError"]
            assert tool("show_research", previous)[0]
            own = call_tool("show_research", reader)["structuredContent"]
            assert own["project"] == "repo" and own["records"][0]["record_id"] == recovered["local_record"]

        other_target = {"project": "other-research", "lab": "default"}
        selected = call_tool("show_research", reader, **other_target)["structuredContent"]
        assert (selected["project"], selected["lab"]) == ("other-research", "default")
        assert [item["record_id"] for item in selected["records"]] == [other_record]
        search = call_tool("lookup_research", reader, query=other_record, display=True, detail="full", **other_target)["structuredContent"]
        pinned_card = call_tool("show_research", reader, query=other_record, **other_target)
        assert pinned_card["structuredContent"]["record_id"] == other_record
        pinned_card_details = json.loads(pinned_card["content"][0]["text"])
        assert (pinned_card_details["source"], pinned_card_details["head"], pinned_card_details["scope"]) == (
            "protocol_snapshot", other_head, "desk-research")
        assert search == call_tool("lookup_research", reader, query=other_record, display=True, detail="full", **other_target)["structuredContent"]
        assert search["project"] == "other-research" and search["hits"][0]["record_id"] == other_record
        background = call_tool("lookup_research", reader, query=other_record, detail="full", **other_target)
        assert set(background) == {"isError", "content"} and not background["isError"]
        assert json.loads(background["content"][0]["text"]) == search
        failed, body = tool("lookup_research", reader, query=record, **other_target)
        assert not failed and json.loads(body)["hits"] == []
        assert tool("show_research", reader, project="repo-research")[0]
        assert tool("show_research", reader, project="other research")[0]
        assert tool("show_research", reader, project="other-research", lab="unknown")[0]
        assert tool("capture_research", reader, category="method", title="Unexpected write",
                    summary="A read target cannot authorize a write.", sources=[], **other_target)[0]
        assert json.loads(tool("research_status", reader)[1])["project"] == "repo"
        search = call_tool("lookup_research", reader, query=record, display=True)["structuredContent"]
        assert search["project"] == "repo" and search["hits"][0]["record_id"] == record
        excluded = call_tool("lookup_research", reader, query=recovered["local_record"])
        assert not excluded["isError"]
        excluded_report = json.loads(excluded["content"][0]["text"])
        assert excluded_report["head"] == own_head and excluded_report["hits"] == []
        latest = recovered["local_record"]
        source = "codex_archive_receipts"
        for query in ("Deferred locally", latest):
            explicit = call_tool("lookup_research", reader, query=query, source=source)
            assert not explicit["isError"]
            report = json.loads(explicit["content"][0]["text"])
            assert report["source"] == source and "head" not in report and report["limited_coverage"]
            assert not report["hits"], "A receipt filter must not bypass the configured pin."
        selected_card = call_tool("show_research", reader, query=record, source=source)
        assert selected_card["structuredContent"]["record_id"] == record
        assert json.loads(selected_card["content"][0]["text"])["source"] == source
        foreign_receipt = call_tool("lookup_research", reader, query=other_record, source=source)
        assert json.loads(foreign_receipt["content"][0]["text"])["hits"] == []
        assert call_tool("lookup_research", reader, source="live_archive", query=latest)["isError"]
        renamed["repo"]["search_scope"] = "desk-research"
        config.write_text(json.dumps({"nao": str(NAO), "projects": renamed}))
        alternate_scope = call_tool("lookup_research", reader, query=latest, source=source)
        alternate_report = json.loads(alternate_scope["content"][0]["text"])
        assert not alternate_scope["isError"] and alternate_report["scope"] == "desk-research"
        assert alternate_report["hits"] == []
        del renamed["repo"]["search_scope"]
        assert archived["scope"] == "repo-research"

        invalid = {**renamed, "other-research": {**renamed["other-research"], "default_lab": "absent"}}
        config.write_text(json.dumps({"nao": str(NAO), "projects": invalid}))
        reader = context_for(work, "reader-session", "invalid-neighbor")
        assert call_tool("show_research", reader)["structuredContent"]["project"] == "repo"
        failed, error = tool("show_research", reader, **other_target)
        assert failed and "other-research" in error and "default_lab" in error, error
        own_config_error = tool("research_status", metadata(desk, "desk-session", "invalid-own"))[1]
        assert "other-research" in own_config_error and "default_lab" in own_config_error

        config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))

        def git(*args):
            subprocess.run(["git", "-C", work, *args], check=True, capture_output=True)

        git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "-c", "commit.gpgsign=false",
            "commit", "--allow-empty", "-m", "Fixture")
        linked, nested = temp / "linked-worktree", work / "nested-repo"
        git("worktree", "add", "--detach", str(linked))
        git("init", "-q", str(nested))
        ambiguous = {**projects, "linked-research": {"workspace": str(linked), "lab": str(lab)}}
        config.write_text(json.dumps({"nao": str(NAO), "projects": ambiguous}))
        for location in (work, linked):
            assert tool("lookup_research", metadata(location, "ambiguous-workspace"))[0]
        config.write_text(json.dumps({"nao": str(NAO), "projects": projects}))
        linked_context = context_for(linked, "reader-session", "worktree")
        assert json.loads(tool("research_status", linked_context)[1])["project"] == "repo-research"
        assert tool("lookup_research", metadata(nested, "nested"))[0]
        # An enrollment for a plain folder must not absorb new Git projects inside it.
        folder = desk / "notes"
        folder.mkdir()
        assert value(env, "research_status", meta=metadata(folder, "folder"))["project"] == "desk-research"
        git("init", "-q", str(folder))
        assert not value(env, "lookup_research", meta=metadata(folder, "unrelated-repo"),
                         topic="latency")["automatic_research"]
        assert tool("capture_research", metadata(desk, "reader-session", "other"),
                    category="method", title="Wrong lab", summary="Wrong workspace")[0]

        print("PASS: local archives, journal recovery, scoped reads, worktree routing and MCP cards.")


if __name__ == "__main__":
    main()
