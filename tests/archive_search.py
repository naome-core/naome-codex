"""Exercise scoped Protocol search and receipt visibility via MCP."""

import json
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from integration import NAO, call, cli, environment, initialize, instrument_cli, start_turn, value


def journal_keywords():
    with tempfile.TemporaryDirectory(prefix="naome-codex-journal-search-") as directory:
        root = Path(directory).resolve()
        lab, workspace, foreign_workspace = (root / name for name in ("lab", "workspace", "foreign"))
        workspace.mkdir()
        foreign_workspace.mkdir()
        initialize(lab)
        config = root / "config.json"
        config.write_text(json.dumps({"nao": str(NAO), "projects": {
            "study": {"workspace": str(workspace), "lab": str(lab), "shared_research": True},
            "foreign": {"workspace": str(foreign_workspace), "lab": str(lab), "shared_research": True},
        }}), encoding="utf-8")
        env = environment(config)
        meta, _ = start_turn(env, workspace, "journal-keywords", "first")
        other, _ = start_turn(env, foreign_workspace, "foreign-keywords", "first")

        def capture(title, summary, binding=meta):
            return value(env, "capture_research", meta=binding, category="method",
                         title=title, summary=summary, sources=[])["local_record"]

        original = capture("Stra\u00dfe under investigation", "Thermal conditions and \u00d6l.")
        isolated = capture("Independent control", "The study used a different fixture.")
        foreign = capture("Stra\u00dfe from another project", "Thermal data from \u00d6l.", binding=other)
        def ids(query, binding=meta):
            result = value(env, "lookup_research", meta=binding, query=query)
            assert result["source"] == "codex_archive_receipts" and result["mode"] == "protocol_search"
            return [hit["record_id"] for hit in result["hits"]]

        with closing(sqlite3.connect(env["NAOME_CODEX_STATE"])) as writer:
            writer.execute("BEGIN IMMEDIATE")
            hits = value(env, "lookup_research", meta=meta, topic="STRASSE", alternatives=["Straße"])["hits"]
            assert {hit["record_id"] for hit in hits} == {original, foreign}
            writer.rollback()
        assert ids("STRASSE") == []  # Protocol does not fold sharp S to double S.
        assert ids("Straße") == [original]
        assert ids("THERM") == [original]
        assert ids("o\u0308l") == [original]
        assert ids("ÖL", other) == [foreign]
        assert ids('"..."') == []
        assert ids(isolated) == [isolated]
        later = capture("Another Straße", "Recorded after the first search.")
        assert ids("Straße") == [later, original]
        # An entry edited outside the protocol cannot manufacture a match.
        with closing(sqlite3.connect(env["NAOME_CODEX_STATE"])) as db, db:
            db.execute("UPDATE entry SET document=json_set(document,'$.subject','Fabricated title') WHERE record=?",
                       (later,))
            assert not db.execute("SELECT 1 FROM sqlite_master WHERE sql LIKE '%USING fts%'").fetchone()
        assert not ids("Fabricated")
        assert ids("Straße", other) == [foreign]


def long_history():
    from native_lab import Lab
    with tempfile.TemporaryDirectory(prefix="naome-codex-groups-") as directory:
        lab = Lab(Path(directory), "survey")
        first = lab.capture("method", title="First pass", summary="Stratified fluorometry.", sources=[])
        record = first["local_record"]
        # The search optimization seals selected roots, never a full working tip.
        titles = {record: "First pass"}
        for n in range(129):
            title = f"Later control {n}"
            latest = lab.capture("method", title=title, summary="Repeated observation. See First pass.", sources=[])
            titles[latest["local_record"]] = title
        assert not lab.cli("status")["archive"].get("full_snapshot")
        lab.start("independent-reader")
        assert lab.tool("lookup_research", topic="fluorometry")["hits"][0]["record_id"] == record
        assert lab.tool("lookup_research", topic=record)["hits"][0]["record_id"] == record
        assert lab.tool("lookup_research", query=record)["hits"][0]["record_id"] == record
        # A broad alternative matches more than the retrieval budget, including in the oldest group.
        for options in ({}, {"methods_only": True}, {"source": "codex_archive_receipts"}):
            exact = lab.tool("lookup_research", topic=record, alternatives=["Repeated"], limit=1, **options)
            assert [r["record_id"] for r in exact["hits"]] == [record]
        pair = lab.tool("lookup_research", topic=record, alternatives=["Repeated", latest["local_record"]], limit=2)
        assert [r["record_id"] for r in pair["hits"]] == [record, latest["local_record"]]
        assert lab.tool("lookup_research", topic="First pass", limit=1)["hits"][0]["record_id"] == record
        with closing(sqlite3.connect(lab.env["NAOME_CODEX_STATE"])) as db:
            grouped = db.execute("SELECT COUNT(DISTINCT search_group) FROM entry").fetchone()[0]
            assert grouped == 4, grouped
            assert db.execute("SELECT evidence_head FROM entry WHERE record=?", (record,)).fetchone()[0] == first["evidence_head"]
        # A subsequently pinned inventory overrides all grouped searches.
        lab.project["search_head"] = lab.snapshot()
        lab.save()
        # A matching title can fall after the first page of full-text matches.
        last = max(titles)
        broad = lab.tool("lookup_research", topic=titles[last], alternatives=["First pass"], limit=1)
        assert [r["record_id"] for r in broad["hits"]] == [last]
        lab.project["search_head"] = latest["evidence_head"]
        lab.save()
        assert not lab.tool("lookup_research", query=record, source="codex_archive_receipts")["hits"]
        assert not lab.tool("lookup_research", topic="fluorometry")["hits"]
        allowed = lab.tool("lookup_research", topic=record, alternatives=["Repeated"], limit=1)
        assert [r["record_id"] for r in allowed["hits"]] == [latest["local_record"]]
        assert lab.tool("lookup_research", query=latest["local_record"])["hits"]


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

        only_b = put(lab_b, "study", "Thermal run", "Temperatures stayed within the expected range.")
        head_b = cli(lab_b, "snapshot", "Approved project B", "--root", only_b)
        config = root / "config.json"
        a = {"directory": str(lab_a), "search_head": head_a, "search_scope": "calibration"}
        b = {"directory": str(lab_b), "search_head": head_b}
        project = {"workspace": str(workspace), "labs": {"A": a, "B": b}, "default_lab": "A"}
        env = environment(config)

        def save(executable=NAO):
            config.write_text(json.dumps({"nao": str(executable), "projects": {"study": project}}), encoding="utf-8")

        save()
        meta, _ = start_turn(env, workspace, "search", "one")
        value(env, "select_lab", meta=meta, lab="A")

        def search(query=None, **kw):
            return value(env, "lookup_research", meta=meta, **({"query": query} if query else {}), **kw)

        exact = search(approved, detail="full")
        assert exact["head"] == head_a and exact["mode"] == "exact_id" and exact["scope"] == "calibration"
        assert exact["hits"][0]["links"] == [{"role": "references", "target": control}]
        assert foreign not in json.dumps(exact)
        assert not search(foreign)["hits"] and not search(newer)["hits"]
        assert not search("drift")["hits"]  # An exact subject is not a keyword match.
        assert search("Detector drift over time")["hits"][0]["record_id"] == approved
        assert search(approved, scope="another-project", error=True)
        assert search(newer, head=newer_head, error=True)
        assert search("detector", mode="semantic", error=True)
        assert search(only_b, lab="B")["hits"][0]["record_id"] == only_b
        assert not search(approved, lab="B")["hits"]
        assert search(approved, source="codex_archive_receipts")["hits"] == []
        preview = value(env, "inspect_research", meta=meta, record_id=approved)
        assert preview["summary"].startswith("Detector readings") and "fields" not in preview
        assert "summary" in preview["available_fields"] and foreign not in json.dumps(preview)
        peer = value(env, "inspect_research", meta=meta, record_id=approved, view="record")
        assert peer["source"] == "protocol_snapshot" and peer["linked_records"] == [control]
        assert peer["limited_coverage"] and foreign not in json.dumps(peer)
        for invisible in (foreign, newer):
            assert value(env, "inspect_research", meta=meta, record_id=invisible, error=True)
        first = search(kind="claim", limit=1)
        assert first["limited_coverage"] and first["after"]
        second = search(kind="claim", after=first["after"], limit=1)
        assert {r["record_id"] for r in first["hits"] + second["hits"]} == {control, approved}
        assert second["after"] is None
        assert search(kind="claim", after=newer_head + "/" + approved, error=True)
        assert search(kind="claim", after="--db", error=True)
        assert search(approved, after=first["after"], error=True)
        a["search_scope"] = "another-project"
        save()
        assert search(foreign)["hits"][0]["record_id"] == foreign and not search(approved)["hits"]
        assert search(kind="claim", after=first["after"], error=True)
        a["search_scope"] = ""
        save()
        assert "search_scope" in search(approved, error=True)
        a.update(search_scope="calibration", protocol={"archive_access": True})
        save()
        assert search(newer, head=newer_head)["hits"][0]["record_id"] == newer
        # Cross the native scan boundary and then stop inside a second page.
        # Keep the new inventory separate from both previously pinned views.
        large = {put(lab_a, "calibration", f"Station {n}", "Archive paging fixture.") for n in range(142)}
        large_head = cli(lab_a, "snapshot", "Many calibrated stations")
        page = search(kind="claim", head=large_head, limit=8)
        seen = []
        for _ in range(24):
            seen.extend(row["record_id"] for row in page["hits"])
            if not page["after"]:
                break
            page = search(kind="claim", head=large_head, after=page["after"], limit=8)
        assert not page["after"] and seen == sorted(large | {control, approved, newer})
        assert search(kind="claim", head=large_head, after=first["after"], error=True)
        assert not search(newer)["hits"]
        assert search(newer, lab="B", head=newer_head, error=True)
        card = call(env, "show_research", meta=meta, head=newer_head, query=newer)
        assert card["structuredContent"]["record_id"] == newer
        # The agent may lose its approved pin between the native read and delivery.
        revoke = instrument_cli(root / "revoke.py",
            "import json, sys, os\nfrom pathlib import Path\n"
            "if 'search' in sys.argv:\n"
            "    p = Path(os.environ['NAOME_CODEX_CONFIG'])\n"
            "    config = json.loads(p.read_bytes())\n"
            "    config['projects']['study']['labs']['A']['search_head'] = None\n"
            "    p.write_text(json.dumps(config))\n")
        save(revoke)
        assert "changed" in search(kind="claim", error=True)
        save()
        next_context, _ = start_turn(env, workspace, "search", "two")
        value(env, "select_lab", meta=next_context, lab="A")
        assert search(approved, error=True)
        assert value(env, "lookup_research", meta=next_context, query=approved)["lab"] == "A"


if __name__ == "__main__":
    journal_keywords()
    long_history()
    main()
    print("PASS: receipt keywords, exact discovery, scoped links, pagination and revocation.")
