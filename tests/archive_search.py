"""Exercise the released native search worker through the normal plugin MCP server."""

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path

from integration import ENTRY, NAO, RELEASE, cli, initialize, instrument_cli, prompt, value


def scoped_link_reads(env, token, lab, head, approved, control):
    source = Path(env["NAOME_CODEX_CONFIG"])
    config = source.with_name("counted-search.json")
    settings = json.loads(source.read_text())
    settings["nao"] = str(NAO)
    config.write_text(json.dumps(settings))
    script = """
import json
import sys
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
from archive_search import SearchSession
from mcp_server import dispatch

token, approved = sys.argv[2:]
with SearchSession() as session, patch.object(session, 'find', wraps=session.find) as calls:
    def lookup(**options):
        reply = dispatch({'method': 'tools/call', 'params': {'name': 'lookup_research',
                          'arguments': {'binding_token': token, 'query': approved, **options}}}, session)
        assert not reply['isError'], reply
        return json.loads(reply['content'][0]['text'])['hits'][0]
    compact = lookup()
    short_count = calls.call_count
    calls.reset_mock()
    full = lookup(detail='full')
    print(json.dumps([short_count, calls.call_count, compact, full]))
"""
    raw = subprocess.check_output([sys.executable, "-c", script, str(ENTRY.parent), token, approved],
                                  env={**env, "NAOME_CODEX_CONFIG": str(config)}, encoding="utf-8", timeout=30)
    short_count, full_count, compact, full = json.loads(raw)
    native = cli(lab, "find", approved, "--head", head, "--scope", "calibration", "--mode", "lexical")
    assert short_count == 1
    assert full_count == (1 if native.get("links_scope") == "calibration" else 3), (native, full_count)
    assert all(full[key] == value for key, value in compact.items()) and "links" not in compact
    assert full["links"] == [{"role": "references", "target": control}]


def journal_keywords():
    with tempfile.TemporaryDirectory(prefix="naome-codex-journal-search-") as directory:
        root = Path(directory).resolve()
        lab, workspace, foreign_workspace = (root / name for name in ("lab", "workspace", "foreign"))
        workspace.mkdir()
        foreign_workspace.mkdir()
        initialize(lab)
        config = root / "config.json"
        config.write_text(json.dumps({"nao": str(NAO), "projects": {
            "study": {"workspace": str(workspace), "lab": str(lab)},
            "foreign": {"workspace": str(foreign_workspace), "lab": str(lab)},
        }}), encoding="utf-8")
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(root / "journal.sqlite"))
        token, _ = prompt(env, workspace, "journal-keywords", "first")
        other, _ = prompt(env, foreign_workspace, "foreign-keywords", "first")

        def capture(title, summary, binding=token):
            return value(env, "capture_research", binding_token=binding, category="method",
                         title=title, summary=summary, sources=[])["local_record"]

        original = capture("Stra\u00dfe under investigation", "Thermal conditions and \u00d6l.")
        isolated = capture("Independent control", "The study used a different fixture.")
        foreign = capture("Stra\u00dfe from another project", "Thermal data from \u00d6l.", binding=other)
        # Older receipts may outnumber an indexing batch. A match after that batch is still visible.
        with closing(sqlite3.connect(env["NAOME_CODEX_STATE"])) as db, db:
            session, offset, document = db.execute(
                "SELECT session,offset,document FROM entry WHERE record=?", (isolated,),
            ).fetchone()
            db.executemany("INSERT INTO entry(session,offset,event,document,record) VALUES(?,?,?,?,?)",
                           ((session, offset + i, f"research:background-{i}", document, f"1:0:{i:064x}")
                            for i in range(1, 2100)))
        last_batch = capture("Quartz confirmation", "A later receipt.")
        legacy = root / "legacy.sqlite"
        with closing(sqlite3.connect(env["NAOME_CODEX_STATE"])) as source, closing(sqlite3.connect(legacy)) as dest:
            source.backup(dest)
            dest.execute("DROP INDEX entry_research_receipts")

        def ids(query, binding=token):
            report = value(env, "lookup_research", binding_token=binding, query=query)
            assert report["source"] == "codex_archive_receipts" and report["limited_coverage"]
            return [hit["record_id"] for hit in report["hits"]]

        old_report = value({**env, "NAOME_CODEX_STATE": str(legacy)}, "lookup_research", binding_token=token, query="quartz")
        assert [hit["record_id"] for hit in old_report["hits"]] == ids("quartz") == [last_batch]
        assert ids("STRASSE") == [original]
        assert ids("THERM") == [original]          # Phrase fragments retain their previous matches.
        assert ids("o\u0308l") == [original]        # Short, canonically equivalent text uses the same ranking.
        assert ids("\u00d6L", other) == [foreign]
        assert ids('\"...\"') == []                # Punctuation is quoted before reaching MATCH.
        assert ids("STRASSE", other) == [foreign]
        later = capture("Another Stra\u00dfe", "Recorded after the first search.")
        assert ids("Stra\u00dfe") == [later, original]
        whole = capture("Ring sample", "A complete token.")
        fragment = capture("Ringed sample", "A phrase fragment.")
        assert ids("ring") == [whole, fragment]
        assert ids(isolated) == [isolated]
        with closing(sqlite3.connect(env["NAOME_CODEX_STATE"])) as db, db:
            db.execute("UPDATE entry SET document=json_set(document,'$.subject','Sapphire confirmation') WHERE record=?",
                       (last_batch,))
            db.execute("DELETE FROM entry WHERE record=?", (later,))
        assert ids("sapphire") == [last_batch] and ids("quartz") == []
        assert ids("Stra\u00dfe") == [original]
    print("PASS: confirmed journal search preserves Unicode, phrase fragments, project isolation, and new writes.")


def main():
    with tempfile.TemporaryDirectory(prefix="naome-codex-search-") as scratch:
        root = Path(scratch)
        lab_a, lab_b, workspace = (root / name for name in ("lab-a", "lab-b", "work"))
        workspace.mkdir()
        for lab in (lab_a, lab_b):
            initialize(lab)

        def put(lab, scope, title, summary, links=()):
            document = root / "record.json"
            document.write_text(json.dumps({"kind": "claim", "scope": scope, "subject": title,
                                            "fields": {"summary": summary}, "inputs": [
                                                {"role": "references", "target": value} for value in links
                                            ]}))
            return cli(lab, "put", document)

        control = put(lab_a, "calibration", "Daily calibration log", "The equipment was calibrated before collection.")
        foreign = put(lab_a, "another-project", "Foreign private log", "External evidence from another project.")
        approved = put(lab_a, "calibration", "Detector drift over time",
                       "Detector readings slowly drifted. The instrument was recalibrated every morning.",
                       [control, foreign])
        head_a = cli(lab_a, "snapshot", "Approved project A", "--root", approved)
        newer = put(lab_a, "calibration", "Unapproved newer record", "Later evidence received after approval.")
        newer_head = cli(lab_a, "snapshot", "Unapproved newer inventory")
        cli(lab_a, "search-head", newer_head)
        study_scope = "oscillator-study"
        only_b = put(lab_b, study_scope, "Oscillator thermal run", "Temperatures stayed inside the expected range.")
        head_b = cli(lab_b, "snapshot", "Approved project B", "--root", only_b)

        config = root / "config.json"
        launches = root / "launches"
        revoke = root / "revoke"
        wrapper = instrument_cli(root / "native.py",
            "import json, os, sys\nfrom pathlib import Path\n"
            "if sys.argv[-1:] == ['search-session']:\n"
            "    assert Path.cwd() == Path(sys.argv[sys.argv.index('--db') + 1]).parent\n"
            f"    with Path({str(launches)!r}).open('a') as log: log.write(str(os.getpid()) + '\\n')\n"
            f"    if Path({str(revoke)!r}).exists():\n"
            f"        config = Path({str(config)!r})\n"
            "        data = json.loads(config.read_text())\n"
            f"        setting = Path({str(revoke)!r}).read_text()\n"
            "        data['projects']['calibration']['labs']['B'].pop(setting)\n"
            "        config.write_text(json.dumps(data))\n"
        )
        old_cli = instrument_cli(root / "old-native.py",
            "import os, sys\n"
            "if 'search-session' in sys.argv:\n"
            "    sys.exit(\"error: unrecognized subcommand 'search-session'\")\n"
        )
        settings = {"nao": str(wrapper), "projects": {"calibration": {"workspace": str(workspace),
                    "default_lab": "A", "labs": {"A": {"directory": str(lab_a), "search_head": head_a},
                                                   "B": {"directory": str(lab_b)}}}}}

        def configure():
            config.write_text(json.dumps(settings))

        configure()
        env = dict(os.environ, NAOME_CODEX_CONFIG=str(config), NAOME_CODEX_STATE=str(root / "journal.sqlite"))

        def bind(turn, prompt):
            response = subprocess.check_output([sys.executable, ENTRY, "hook"], encoding="utf-8", env=env,
                input=json.dumps({"hook_event_name": "UserPromptSubmit", "session_id": "search-fixture",
                                  "turn_id": turn, "prompt": prompt, "cwd": str(workspace)}))
            token = re.search(r"binding_token ([A-Za-z0-9_-]+)", response)
            assert token, response
            return token.group(1)

        launch_dir = root / "plugin-cache"
        launch_dir.mkdir()
        with subprocess.Popen([sys.executable, ENTRY, "mcp"], encoding="utf-8", env=env, cwd=launch_dir,
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as server:
            server.stdin.write('{"jsonrpc":"2.0","id":0,"method":"initialize"}\n')
            server.stdin.flush()
            assert "tools" in json.loads(server.stdout.readline())["result"]["capabilities"]
            # Reinstalling the plugin can remove a live server's original working directory.
            if os.name != "nt":  # Windows itself pins the cwd of a running process.
                launch_dir.rmdir()
            def call(token, query, **extra):
                server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                    "name": "lookup_research", "arguments": {"binding_token": token, "query": query,
                                                               "display": True, "detail": "full", **extra},
                }}) + "\n")
                server.stdin.flush()
                return json.loads(server.stdout.readline())["result"]

            def result(token, query, **extra):
                reply = call(token, query, **extra)
                assert not reply["isError"], reply
                report = json.loads(reply["content"][0]["text"])
                if report["hits"] or report["coverage"] != "complete":
                    assert reply["structuredContent"] == report and "_meta" not in reply
                else:
                    assert "structuredContent" not in reply
                return report

            try:
                token = bind("a", "Find previous calibration work.")
                settings["nao"] = str(old_cli)
                configure()
                outdated = call(token, approved)
                message = outdated["content"][0]["text"]
                assert outdated["isError"] and all(part in message for part in (
                    str(old_cli), "standalone NAOME Protocol CLI", f"v{RELEASE['protocol_version']}",
                )), message
                settings["nao"] = str(wrapper)
                configure()
                assert call(token, "detector", head=newer_head)["isError"]
                assert call(token, "detector", mode="semantic")["isError"]
                no_pin = result(token, only_b, lab="B", mode="semantic")
                assert no_pin["mode"] == "lexical" and no_pin["hits"] == []
                assert not launches.exists()
                exact = result(token, approved, mode="semantic")
                assert exact["head"] == head_a and exact["mode"] == "exact_id" and exact["scope"] == "calibration"
                assert exact["coverage"] == "complete" and "index_complete" not in exact
                assert exact["hits"][0]["record_id"] == approved and exact["hits"][0]["exact_id"]
                assert exact["hits"][0]["links"] == [{"role": "references", "target": control}]
                assert foreign not in json.dumps(exact)
                scoped_link_reads(env, token, lab_a, head_a, approved, control)
                assert result(token, foreign)["hits"] == []
                assert result(token, newer)["hits"] == []
                assert call(token, foreign, scope="another-project")["isError"]
                lab_a_settings = settings["projects"]["calibration"]["labs"]["A"]
                worker = launches.read_text()
                lab_a_settings["search_head"] = newer_head
                configure()
                assert result(token, newer)["hits"][0]["record_id"] == newer
                lab_a_settings["search_head"] = head_a
                configure()
                assert result(token, newer)["hits"] == [] and launches.read_text() == worker
                lab_a_settings["search_scope"] = "another-project"
                configure()
                scoped = result(token, foreign)
                assert scoped["scope"] == "another-project" and scoped["hits"][0]["record_id"] == foreign
                assert result(token, approved)["hits"] == []
                lab_a_settings["search_scope"] = ""
                configure()
                assert "search_scope" in call(token, approved)["content"][0]["text"]
                del lab_a_settings["search_scope"]
                configure()
                preview = value(env, "inspect_research", binding_token=token, record_id=approved)
                assert preview["summary"].startswith("Detector readings") and "fields" not in preview
                assert "summary" in preview["available_fields"] and foreign not in json.dumps(preview)
                peer = value(env, "inspect_research", binding_token=token, record_id=approved, view="record")
                assert peer["source"] == "protocol_snapshot" and (peer["scope"], peer["head"]) == ("calibration", head_a)
                assert peer["fields"]["summary"].startswith("Detector readings") and peer["linked_records"] == [control]
                assert peer["limited_coverage"] and foreign not in json.dumps(peer)
                for invisible in (foreign, newer):
                    assert value(env, "inspect_research", binding_token=token, record_id=invisible, error=True)
                lexical = result(token, "detector")
                assert lexical["head"] == head_a and lexical["mode"] == "lexical" and lexical["index_complete"]
                assert lexical["hits"][0]["record_id"] == approved
                assert len(launches.read_text().splitlines()) == 1

                settings["search"] = {"model": str(root / "absent-checkpoint")}
                configure()
                fallback = result(token, "detector")
                assert fallback["mode"] == "lexical" and fallback["fallback_reason"] == "model_unavailable"
                assert fallback["head"] == head_a and fallback["hits"] == lexical["hits"]
                compact = value(env, "lookup_research", binding_token=token, query="detector")
                assert compact["mode"] == "lexical" and compact["fallback_reason"] == "model_unavailable"
                exact_without_model = result(token, approved)
                assert exact_without_model["mode"] == "exact_id" and "fallback_reason" not in exact_without_model
                assert call(token, "detector", mode="semantic")["isError"]

                # The paths exist, but the released CLI cannot start this as a Python executable.
                checkpoint = root / "checkpoint"
                checkpoint.mkdir()
                python = root / "unusable.exe"
                python.write_bytes(b"not an executable")
                settings["search"] = {"model": str(checkpoint), "python": str(python)}
                configure()
                fallback = result(token, "detector")
                assert fallback["hits"] == lexical["hits"] and fallback["fallback_reason"] == "model_unavailable"
                worker = launches.read_text()
                explicit = call(token, "detector", mode="hybrid")
                assert explicit["isError"] and "search model or its Python runtime" in explicit["content"][0]["text"]
                assert "structuredContent" not in explicit
                assert launches.read_text() == worker
                # An unavailable approved head stays an error even when the model also fails.
                lab_a_settings["search_head"] = "1:0:" + "f" * 64
                configure()
                rejected = call(token, "detector")
                assert rejected["isError"] and "structuredContent" not in rejected
                assert approved not in json.dumps(rejected)
                lab_a_settings["search_head"] = head_a
                del settings["search"]
                configure()

                model = os.environ.get("NAOME_TEST_SEARCH_MODEL")
                if model:
                    settings["search"] = {"model": model}
                    if os.environ.get("NAOME_TEST_SEARCH_PYTHON"):
                        settings["search"]["python"] = os.environ["NAOME_TEST_SEARCH_PYTHON"]
                    configure()
                    semantic = result(token, "Welche Wartung glich die langsame Veränderung der Messwerte aus?",
                                      mode="semantic")
                    assert semantic["semantic_index_complete"] and semantic["mode"] == "semantic"
                    assert semantic["hits"][0]["record_id"] == approved
                    assert semantic["hits"][0]["links"] == [{"role": "references", "target": control}]
                    native_worker = launches.read_text()
                    hybrid = result(token, "detector drift")
                    assert hybrid["mode"] == "hybrid" and hybrid["hits"][0]["record_id"] == approved
                    assert "fallback_reason" not in hybrid
                    assert launches.read_text() == native_worker
                    print("PASS: an offline German paraphrase and hybrid query found the approved result.")
                    del settings["search"]

                lab_settings = settings["projects"]["calibration"]["labs"]["B"]
                lab_settings["search_head"] = ""
                configure()
                assert "search_head" in call(token, only_b, lab="B")["content"][0]["text"]
                assert call(token, only_b, lab="B")["isError"]
                lab_settings.update(search_head=head_b, search_scope=study_scope)
                for setting in ("search_head", "search_scope"):
                    configure()
                    revoke.write_text(setting)
                    rejected = call(token, only_b, lab="B")
                    assert rejected["isError"] and only_b not in json.dumps(rejected)
                    assert "structuredContent" not in rejected
                    assert "changed while the query was running" in rejected["content"][0]["text"]
                    revoke.unlink()
                assert result(token, only_b, lab="B")["hits"] == []
                configure()
                response = result(token, only_b, lab="B")
                assert response["lab"] == "B" and response["head"] == head_b and response["scope"] == study_scope
                assert response["hits"][0]["record_id"] == only_b
                assert result(token, approved, lab="B")["hits"] == []
                assert result(token, approved)["lab"] == "A"
                next_token = bind("b", "/lab B\nLook up the thermal run.")
                assert call(token, approved)["isError"]
                assert result(next_token, approved)["lab"] == "A"

                for index in range(33):
                    put(lab_b, study_scope, f"Cold index record {index}", "Additional calibration evidence.")
                lab_settings["search_head"] = cli(lab_b, "snapshot", "Fresh search inventory")
                configure()
                partial = result(next_token, "nonexistentkeyword", lab="B", mode="lexical")
                assert partial["hits"] == [] and partial["coverage"] == "index_incomplete", partial
                complete = result(next_token, "oscillator", lab="B", mode="lexical")
                assert complete["coverage"] == "complete" and complete["hits"][0]["record_id"] == only_b, complete
            finally:
                server.stdin.close()
                assert server.wait(timeout=5) == 0
    print("PASS: approved offline snapshots, project and link filtering, native worker reuse, and live revocation.")


if __name__ == "__main__":
    main()
    journal_keywords()
