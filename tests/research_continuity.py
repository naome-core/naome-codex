"""Exercise incremental research, continued questions and source attribution through MCP."""

import json
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path

from integration import ENTRY, metadata, value
from native_lab import Lab

OBSERVATION = dict(title="Lumina aperture", question="How much light was recorded?",
                   method="Subtract aperture sky counts and divide by exposure.",
                   observation="1300 gross ADU, 100 sky ADU in 30 s.", sources=["counts.csv, row 2"],
                   artifacts=["counts.csv"])
RESULT = dict(summary="The rate was 40 ADU/s.", limits="No transparency model.",
              next_check="Obtain a comparison star.")
DATA = "seconds,gross,sky\n30,1300,100\n"


def targets(document, role):
    return [edge["target"] for edge in document["inputs"] if edge["role"] == role]


def incremental(lab):
    (lab.workspace / "counts.csv").write_bytes(DATA.encode("utf-8"))
    def save(**fields):
        return lab.tool("record_finding", **fields)

    def lookup(topic, **extra):
        return lab.tool("lookup_research", topic=topic, **extra)["hits"]

    def show(record, head):
        return lab.cli("show", head, record)

    first = save(stage="observation", **OBSERVATION)
    assert first["local_record"] and first["source_count"] == 1 and not first["pending_local"]
    assert "artifacts" not in first and "records" not in first
    assert save(stage="observation", **OBSERVATION, detail="full")["local_record"] == first["local_record"]
    (lab.workspace / "counts.csv").unlink()
    lab.start("fresh")
    item, = lookup("Lumina")
    assert item["stage"] == "observation" and "outcome" not in item
    assert item["record_id"] == first["local_record"]
    attachment, = item["artifacts"]
    assert attachment["file"] == "counts.csv" and "descriptor" not in attachment and "sha256" not in attachment
    assert lab.tool("inspect_research", view="artifact", record_id=attachment["record_id"],
                    head=item["evidence_head"])["content"] == DATA
    context = show(item["record_id"], first["evidence_head"])
    assert context["kind"] == "occurrence" and "evaluation" not in context["fields"]
    args = dict(title="Lumina rate", continue_from=item["record_id"], **RESULT)
    result = save(**args)
    assert result["source_count"] == 1
    full = save(**args, detail="full")
    assert full["local_record"] == result["local_record"]
    assert full["records"]["evidence"] == first["local_record"]
    head = result["evidence_head"]
    doc = show(result["local_record"], head)
    for role in ("question", "plan"):
        assert targets(context, role) == targets(doc, role) == [full["records"][role]]
    assert targets(doc, "evidence") == [item["record_id"]]
    for phrase in ("transparency", "comparison star"):
        hit, = lookup(phrase)
        assert hit["summary"] == RESULT["summary"] and hit["next_check"] == RESULT["next_check"]
        assert hit["artifacts"] == [attachment] and hit["evidence_head"] == head
        assert "plan" not in hit and "question" not in hit
        detailed, = lookup(phrase, detail="full")
        assert detailed["question"] == full["records"]["question"]
        assert detailed["artifacts"][0]["descriptor"]
    assert lookup("transparencia", alternatives=["transparency"])[0]["record_id"] == result["local_record"]
    updated = save(continue_from=result["local_record"], title="Second exposure", observation="Clouds intervened.",
                   sources=["Camera log 9"], aliases=["Wolkendecke", "ciel couvert"], outcome="inconclusive",
                   summary="Conditions differed.", limits="No calibrated comparison.", detail="full")
    new = show(updated["local_record"], updated["evidence_head"])
    assert targets(new, "references") == [result["local_record"]]
    for role in ("question", "plan"):
        assert targets(doc, role) == targets(new, role)
    assert lookup("Wolkendecke")[0]["record_id"] == updated["local_record"]
    assert lookup("ciel couvert")[0]["record_id"] == updated["local_record"]
    later = save(continue_from=updated["local_record"], title="Third exposure", observation="No clouds.",
                 sources=["Camera log 10"], method="Compare a new reference star.", **RESULT, detail="full")
    assert later["records"]["question"] == full["records"]["question"]
    assert later["records"]["plan"] != full["records"]["plan"]
    preferred, = lookup(result["local_record"], alternatives=["Third exposure"], limit=1)
    assert preferred["record_id"] == result["local_record"]
    citation = {"record_id": updated["local_record"], "relation": "cloud report"}
    partial = save(stage="observation", title="Weather check", continue_from=later["records"]["plan"],
                   observation="Cirrus observed.", sources=["Sky log"], references=[citation])
    closed = save(title="Weather check completed", continue_from=partial["local_record"], **RESULT)
    conclusion, = lookup(closed["local_record"])
    assert not conclusion["references"]
    assert conclusion["evidence_references"] == [{"target": updated["local_record"], "qualifier": "cloud report"}]
    for bad in (dict(question="Other problem"), dict(continue_from=attachment["record_id"]),
                dict(continue_from=result["local_record"]), dict(method="Wrong method"),
                dict(stage="observation"), dict(aliases=[""]), dict(detail="extra")):
        assert save(error=True, **{**args, **bad})
    assert lab.tool("lookup_research", topic="Lumina", alternatives="x", error=True)
    alert = lab.capture("correction", title="Recheck the sky value", summary="Camera profile changed.",
                        sources=["Camera log 11"], inputs=[{"role": "target", "target": attachment["record_id"]}])
    for key in (first["local_record"], result["local_record"], updated["local_record"], later["local_record"]):
        warning, = lookup(key)
        assert warning["inspect_before_reuse"] and "summary" not in warning and "artifacts" not in warning
        assert alert["local_record"] in warning["review"]["notices"]



def supplements(lab):
    csv = DATA.replace("\n", "\r\n")
    (lab.workspace / "counts.csv").write_bytes(csv.encode("utf-8"))
    first = lab.tool("record_finding", stage="observation", detail="full", **OBSERVATION)
    reading = first["local_record"]
    original = lab.cli("show", first["evidence_head"], reading)
    (lab.workspace / "counts.csv").unlink()
    lab.start("conclusion")
    notes = "No further observations were made.\n"
    (lab.workspace / "handover.txt").write_bytes(notes.encode("utf-8"))
    finish = dict(title="Rate after handover", continue_from=reading, artifacts=["handover.txt"], **RESULT)
    report = lab.tool("record_finding", detail="full", **finish)
    assert lab.tool("record_finding", **finish)["local_record"] == report["local_record"]
    assert report["source_count"] == 2 and report["records"]["evidence"] == reading
    files = {f["file"]: f["record_id"] for f in report["artifacts"]}
    assert {report["records"]["source_1"], report["records"]["source_2"]} == set(files.values())
    head = report["evidence_head"]
    result = report["local_record"]
    assert lab.cli("show", head, reading) == original
    assert targets(lab.cli("show", head, result), "source-input") == [files["handover.txt"]]
    (lab.workspace / "handover.txt").unlink()
    found, = lab.tool("lookup_research", topic="handover.txt")["hits"]
    assert found["record_id"] == result
    for item in found["artifacts"]:
        assert item["record_id"] == files[item["file"]]
        assert (item.get("attached_to") == "result") == (item["file"] == "handover.txt")
        restored = lab.tool("inspect_research", view="artifact", record_id=item["record_id"], head=head)
        assert restored["content"] == (notes if item["file"] == "handover.txt" else csv)
    assert len(found["artifacts"]) == 2
    lab.capture("correction", title="Wrong handover", summary="Another observation is available.",
                sources=["Observer log"], inputs=[{"role": "target", "target": files["handover.txt"]}])
    assert lab.tool("lookup_research", topic=result)["hits"][0]["inspect_before_reuse"]
    assert "review" not in lab.tool("lookup_research", topic=reading)["hits"][0]


def sources(lab):
    config = json.loads(lab.config.read_bytes())
    config["projects"][lab.scope]["shared_research"] = True
    for name in ("repeat", "citing", "other", "different", "outside"):
        path = lab.root / name
        path.mkdir()
        (path / "counts.csv").write_text(DATA if name != "different" else DATA + "30,1400,99\n")
        config["projects"][name] = dict(lab.project, workspace=str(path), shared_research=True)
    config["projects"]["outside"]["automatic_research"] = False
    lab.config.write_text(json.dumps(config))
    (lab.workspace / "counts.csv").write_text(DATA)

    def call(origin, tool, **args):
        return value(lab.env, tool, meta=metadata(lab.root / origin, origin), **args)

    def sample(project, lines, **args):
        fields = {**OBSERVATION, **RESULT, "artifacts": [{"file": "counts.csv", "lines": lines}],
                  "title": project + " observation", **args}
        return call(project, "record_finding", **fields)

    first = sample("work", [2, 2], detail="full")
    rid = first["local_record"]
    primary = first["artifacts"][0]["record_id"]
    repeated = sample("repeat", [2, 2])["local_record"]
    other = sample("other", [1, 1])["local_record"]
    different = sample("different", [2, 2])["local_record"]
    citation = {"record_id": rid, "relation": "counterevidence"}
    cited = sample("citing", [2, 2], references=[citation])["local_record"]
    assert sample("citing", [2, 2], references=[citation, rid], error=True)
    assert sample("citing", [2, 2], references=[dict(citation, relation="")], error=True)
    assert call("outside", "inspect_research", view="related", record_id=rid, error=True)
    assert call("repeat", "inspect_research", view="related", project="other", record_id=rid, error=True)
    selected = call("repeat", "lookup_research", topic="counts.csv", project=lab.scope,
                    source="codex_archive_receipts")
    assert selected["search_project"] == lab.scope and [r["record_id"] for r in selected["hits"]] == [rid]
    assert not call("repeat", "lookup_research", topic=rid, project="other")["hits"]
    assert call("repeat", "lookup_research", topic=rid, project="outside", error=True)
    unknown = call("repeat", "lookup_research", topic=rid, project="folder-only", error=True)
    assert "research_status" in unknown and rid not in unknown
    assert call("repeat", "lookup_research", topic=rid, source="unknown", error=True)

    def lookup(identifier):
        one, = call("repeat", "lookup_research", topic=identifier)["hits"]
        return one

    def links():
        return call("repeat", "inspect_research", view="related", record_id=rid)

    assert "shared_sources" not in lookup(different)
    assert lookup(cited)["reference_labels"] == {rid: "counterevidence"}
    assert lookup("counterevidence")["record_id"] == cited
    before = links()
    assert any(edge["direction"] == "used_by" and edge["record_id"] == cited
               and edge["qualifier"] == "counterevidence" for edge in before["links"])
    assert {h["project"]: h["same_extent"] for h in before["shared_sources"]} == {
        "repeat": True, "other": False, "citing": True}
    assert not lookup(repeated)["references"]
    assert not lookup(other).get("inspect_related_source")
    alert = call("work", "capture_research", category="correction", title="Wrong clock",
                 summary="Recheck exposure timing.", sources=["Clock log"], inputs=[{"role": "target", "target": primary}])
    for key in (cited, rid):
        hit = lookup(key)
        assert hit["inspect_before_reuse"] and "summary" not in hit
    assert hit["review_sources"] == [{"record_id": primary, "file": "counts.csv"}]
    assert "artifacts" not in hit and "observation" not in hit and "outcome" not in hit
    source = call("repeat", "inspect_research", view="artifact", project=lab.scope,
                  head=hit["evidence_head"], record_id=hit["review_sources"][0]["record_id"])
    assert source["payload_sha256_verified"] and source["content"].strip() == DATA.splitlines()[1]
    hint = lookup(repeated)
    assert call("other", "lookup_research", topic=repeated, project="repeat")["hits"] == [hint]
    assert hint["inspect_related_source"] and "review" not in hint and hint["summary"] == RESULT["summary"]
    assert any(row["record_id"] == primary and row["review"]["notices"] == [alert["local_record"]]
               for row in hint["shared_sources"])
    assert alert["local_record"] in links()["review"]["notices"]
    historical = dict(view="related", project=lab.scope, head=first["evidence_head"], record_id=rid)
    past = call("repeat", "inspect_research", **historical)
    assert past["head"] == historical["head"] and past["historical"]
    assert {edge["role"] for edge in past["links"]} == {"plan", "question", "evidence"}
    assert "shared_sources" not in past and "review" not in past
    for unseen in (cited, alert["local_record"], repeated):
        assert unseen not in json.dumps(past)
        assert call("repeat", "inspect_research", view="related", head=historical["head"],
                    record_id=unseen, error=True)
    assert call("repeat", "inspect_research", error=True, **dict(historical, head=rid))
    config["projects"]["repeat"]["protocol"] = {"archive_access": False}
    lab.config.write_text(json.dumps(config))
    assert call("repeat", "inspect_research", error=True, **historical)
    restricted = lookup(rid)
    assert restricted["inspect_before_reuse"] and "evidence_head" not in restricted and "review_sources" not in restricted
    config["projects"]["repeat"]["protocol"] = {"archive_access": True}
    config["projects"][lab.scope]["automatic_research"] = False
    lab.config.write_text(json.dumps(config))
    assert call("repeat", "inspect_research", error=True, **historical)
    assert primary not in json.dumps(lookup(repeated))
    assert not call("repeat", "lookup_research", topic=rid)["hits"]
    assert call("repeat", "inspect_research", view="related", record_id=rid, error=True)
    assert call("repeat", "record_finding", title="Invalid", continue_from=rid, error=True, **RESULT)


def repeated_source(lab):
    """Keep an older correction visible when only three source matches fit in a hit."""
    (lab.workspace / "counts.csv").write_text(DATA)
    findings = [
        lab.tool("record_finding", **{**OBSERVATION, **RESULT, "title": f"Rate estimate {index}"},
                 detail="full")
        for index in range(10)
    ]
    primary = findings[0]["artifacts"][0]["record_id"]
    latest = findings[-1]["local_record"]
    clean, = lab.tool("lookup_research", topic=latest)["hits"]
    assert clean["shared_source_count"] == 9 and clean["shared_source_warnings"] == 0
    assert clean["shared_sources_limited"] and "shared_sources" not in clean
    expanded, = lab.tool("lookup_research", topic=latest, detail="full")["hits"]
    assert len(expanded["shared_sources"]) == 9 and not expanded.get("shared_sources_limited")
    notice = repeated_pages(lab, latest, primary)
    hit, = lab.tool("lookup_research", topic=latest)["hits"]
    assert hit["shared_source_count"] == 9 and hit["shared_sources_limited"]
    assert hit["shared_source_warnings"] == 1
    assert len(hit["shared_sources"]) == 3 and hit["inspect_related_source"]
    oldest = hit["shared_sources"][0]
    assert oldest["record_id"] == primary and oldest["review"]["notices"] == [notice]
    assert not hit["references"] and "review" not in hit
    related = lab.tool("inspect_research", view="related", record_id=latest)
    assert len(related["shared_sources"]) == 9 and not related.get("shared_sources_limited")
    assert related["shared_sources"][0] == oldest
    # One audit can cite a full discovery page, its original and a notice.
    references = [row["local_record"] for row in findings] + [primary, notice]
    audit = {**OBSERVATION, **RESULT, "title": "Source audit", "references": references}
    assert lab.tool("record_finding", error=True, **{**audit, "references": references + [findings[1]["records"]["plan"]]})
    receipt = lab.tool("record_finding", **audit)
    doc = lab.cli("show", receipt["evidence_head"], receipt["local_record"])
    assert sorted(targets(doc, "references")) == sorted(references)
    checked, = lab.tool("lookup_research", topic=receipt["local_record"])["hits"]
    assert notice in checked["review"]["notices"] and checked["inspect_before_reuse"]


def repeated_pages(lab, latest, primary):
    """A real persistent MCP connection sees changes even for a repeated query."""
    assert lab.tool("lookup_research", topic="Rate estimate", expand=1, error=True)
    with subprocess.Popen([sys.executable, ENTRY, "mcp"], env=lab.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          encoding="utf-8") as server:
        def request(name, args, context=None):
            params = {"name": name, "arguments": args, "_meta": context or lab.meta}
            server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}) + "\n")
            server.stdin.flush()
            reply = json.loads(server.stdout.readline())["result"]
            assert not reply["isError"] and not {"_meta", "structuredContent"} & reply.keys()
            return json.loads(reply["content"][0]["text"])

        def page(topic="Rate estimate", context=None, **options):
            return request("lookup_research", {"topic": topic, "limit": 10, "detail": "full", **options}, context)

        def peers(record, **options):
            return request("inspect_research", {"view": "related", "record_id": record, **options})

        def unpack(result):
            table = result.pop("shared_source_table")
            for hit in result["hits"]:
                if "shared_source_links" in hit:
                    links = hit.pop("shared_source_links")
                    hit.setdefault("shared_sources", []).extend(
                        {"source": links["source"], **table[i]} for i in links["rows"])
            return result

        first = page()
        inline = page(expand=True)
        assert len(inline["hits"]) == 10 and len(first["shared_source_table"]) == 10
        assert len(json.dumps(first)) < 0.6 * len(json.dumps(inline))
        repeat = page("gross ADU")
        assert repeat["repeated"] and repeat["coverage"] == first["coverage"]
        assert [h["record_id"] for h in repeat["hits"]] == [h["record_id"] for h in first["hits"]]
        assert len(json.dumps(repeat)) < 0.25 * len(json.dumps(inline))
        assert page(expand=True) == inline
        assert page(latest) == page(latest, expand=True)
        assert "repeated" not in page(context=metadata(lab.workspace, "second"))
        assert "repeated" not in page(context=metadata(lab.workspace, "second", "later"))
        readonly = metadata(lab.workspace, "read-only")
        readonly["x-codex-turn-metadata"]["sandbox_mode"] = "read-only"
        initial = page(context=readonly)
        again = page(context=readonly)
        assert not initial.get("repeated") and again["repeated"]
        for result in (initial, again, page(context=readonly, expand=True)):
            assert not result["automatic_research"] and result["reason"] == "read_only"
            assert "without recording" in result["next_action"] and "record_finding" not in result["next_action"]
        assert unpack(first) == inline
        group = peers(latest)
        assert len(group["shared_sources"]) == 9
        repeated = peers(primary)
        assert repeated["repeated_source_set"] and repeated["source_occurrence"] == primary
        assert "shared_sources" not in repeated and repeated["shared_source_warnings"] == 0
        restored = peers(primary, expand=True)
        assert len(restored["shared_sources"]) == 9 and repeated["links"] == restored["links"]
        assert peers(primary, project_only=True)["shared_sources"] == restored["shared_sources"]
        lab.project["automatic_research"] = False
        lab.save()
        denied = page()
        assert not denied["automatic_research"] and not denied["hits"] and primary not in json.dumps(denied)
        del lab.project["automatic_research"]
        lab.save()
        alert = lab.capture("correction", title="Wrong clock", summary="Check the exposure times.",
                            sources=["Clock log"], inputs=[{"role": "target", "target": primary}])
        changed = page()
        assert not changed.get("repeated")
        for result in (changed, page()):
            hit = next(h for h in result["hits"] if h["record_id"] == latest)
            assert hit["inspect_related_source"]
            assert hit["shared_sources"][0]["review"]["notices"] == [alert["local_record"]]
            assert any(h.get("inspect_before_reuse") and "summary" not in h for h in result["hits"])
        assert unpack(changed) == page(expand=True)
        assert peers(latest)["shared_sources"][0]["review"]["notices"] == [alert["local_record"]]
        server.stdin.close()
        return alert["local_record"]



def method_notice(lab):
    (lab.workspace / "counts.csv").write_text(DATA)
    original = lab.tool("record_finding", **OBSERVATION, **RESULT, detail="full")
    plan = original["records"]["plan"]
    question = original["records"]["question"]
    repeat = dict(observation="Second exposure, 50 ADU.", sources=["Screen log"], summary="Low signal.",
                  limits="Uncalibrated.")
    same = lab.tool("record_finding", title="Repeat exposure", continue_from=plan, **repeat)
    other = lab.tool("record_finding", title="Dark reading", continue_from=question,
                     method="Read the dark count without sky subtraction.", **repeat)
    alert = lab.capture("correction", title="Sky subtraction error", summary="Wrong area in the plan.",
                        sources=["Aperture log"], inputs=[{"role": "target", "target": plan}])
    for key in (plan, original["local_record"], same["local_record"]):
        hit, = lab.tool("lookup_research", topic=key)["hits"]
        assert hit["inspect_before_reuse"] and hit["review"]["notices"] == [alert["local_record"]]
    method, = lab.tool("lookup_research", topic="exposure", methods_only=True)["hits"]
    assert method["record_id"] == plan and method["review"]["notices"] == [alert["local_record"]]
    assert method["inspect_before_reuse"] and "summary" not in method
    answer, = lab.tool("lookup_research", topic=other["local_record"])["hits"]
    assert "review" not in answer and answer["summary"] == repeat["summary"]


def measurement_checks(lab):
    raw = {"gauge": "counter B", "event": 3, "unit": "ticks", "positions": [113, 129],
           "source": "counter B trace", "mode": "integrating"}
    (lab.workspace / "reading.json").write_text(json.dumps(raw))
    request = dict(title="Counter change", question="Did the counter increase by over 15 ticks?",
                   method="Compare the two recorded endpoints.", observation="Endpoints are 113 and 129 ticks.",
                   sources=["reading.json"], summary="Change was 16 ticks.", limits="One recorded cycle.",
                   measurement_file="reading.json")
    assertion = {"difference_above": 15, "unit": "ticks"}
    reply = lab.tool("record_finding", assertion=assertion, **request)
    assert reply["local_record"] and "records" not in reply
    check = reply["reading_check"]
    assert check["local_record"] and check["review"]["state"] == "supported_by_reading"
    assessment = check["review"]["assessment"]
    assert assessment["standing"] == "supported"
    assert lab.cli("replay", assessment["receipt"], "--require-match")["matches"]
    hit, = lab.tool("lookup_research", topic=reply["local_record"])["hits"]
    assert hit["evaluation_by"] == "author" and hit["outcome"] == "descriptive"
    one, = hit["reading_checks"]
    assert one["assertion"] == assertion and one["review"]["assessment"] == assessment
    matches = lab.tool("lookup_research", topic="integrating")["hits"]
    assert {row["record_id"] for row in matches} == {check["local_record"], reply["local_record"]}
    paired, = lab.tool("lookup_research", topic="[113,129]")["hits"]
    assert paired["record_id"] == reply["local_record"]
    for other in ({"difference_above": 16, "unit": "ticks"}, {"difference_above": 15, "unit": "mm"}):
        rejected = lab.tool("record_finding", assertion=other, **request)
        assert rejected["local_record"] == reply["local_record"]
        assert rejected["reading_check"]["state"] == "not_confirmed"
        assert "assessment" not in rejected["reading_check"]
    assert lab.tool("record_finding", assertion=assertion, error=True, **OBSERVATION, **RESULT)
    # A previous session may only have recorded the reading. Complete the
    # assessment from its immutable occurrence when the file is gone.
    initial = {k: v for k, v in request.items() if k not in ("summary", "limits")}
    checkpoint = lab.tool("record_finding", stage="observation", **initial)
    (lab.workspace / "reading.json").unlink()
    lab.start("independent-review")
    saved, = lab.tool("lookup_research", topic=checkpoint["local_record"])["hits"]
    identifier = saved["measurement_artifact"]["record_id"]
    assert identifier == checkpoint["local_record"]
    actual = lab.tool("inspect_research", view="artifact", record_id=identifier, head=saved["evidence_head"])
    assert actual["payload_sha256_verified"] and json.loads(actual["content"]) == raw
    (lab.workspace / "handover.txt").write_text("The counter was retired.\n")
    finished = lab.tool("record_finding", title="Rechecked counter", continue_from=checkpoint["local_record"],
                        summary=request["summary"], limits=request["limits"], assertion=assertion,
                        artifacts=["handover.txt"], detail="full")
    assert finished["records"]["evidence"] == checkpoint["local_record"] and finished["source_count"] == 2
    result, = lab.tool("lookup_research", topic=finished["local_record"])["hits"]
    assert result["measurement_artifact"]["record_id"] == identifier
    assert result["artifacts"][0]["attached_to"] == "result"
    verified = finished["reading_check"]["review"]
    assert verified["reading"] == checkpoint["local_record"] and verified["assessment"]["standing"] == "supported"
    assert lab.cli("replay", verified["assessment"]["receipt"], "--require-match")["matches"]



def recover(lab):
    (lab.workspace / "counts.csv").write_bytes(DATA.encode("utf-8"))
    lab.path.rename(lab.root / "offline")
    pending = lab.tool("record_finding", stage="observation", **OBSERVATION)
    assert not pending["local_record"] and pending["pending_local"] == 4 and pending["local_retry"]
    assert lab.tool("record_finding", stage="observation", **OBSERVATION) == pending
    (lab.workspace / "counts.csv").unlink()
    (lab.root / "offline").rename(lab.path)
    lab.start("later")
    flushed = lab.tool("retry_research_delivery", findings_only=True)
    assert flushed["pending_findings"] == 0
    one, = lab.tool("lookup_research", topic="Lumina")["hits"]
    assert one["stage"] == "observation"
    record = one["record_id"]
    reply = lab.tool("record_finding", title="Recovered rate", continue_from=record, **RESULT)
    assert reply["local_record"]
    assert lab.tool("lookup_research", topic=record)["hits"][0]["completed_by"] == [reply["local_record"]]
    state = lab.env["NAOME_CODEX_STATE"]
    with sqlite3.connect(state) as db:
        assert not db.execute("SELECT COUNT(*) FROM queued_payload").fetchone()[0]
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='entry_source'").fetchone()
        assert not db.execute("SELECT 1 FROM sqlite_master WHERE sql LIKE '%USING fts%'").fetchone()
    db.close()
    assert lab.tool("lookup_research", topic="transparency")["hits"][0]["record_id"] == reply["local_record"]
    assert lab.tool("inspect_research", view="artifact", head=one["evidence_head"],
                    record_id=one["artifacts"][0]["record_id"])["content"] == DATA


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        incremental(Lab(Path(root) / "observations"))
        supplements(Lab(Path(root) / "supplements"))
        sources(Lab(Path(root) / "identity"))
        repeated_source(Lab(Path(root) / "repeated"))
        method_notice(Lab(Path(root) / "method"))
        measurement_checks(Lab(Path(root) / "checks"))
        recover(Lab(Path(root) / "recover"))
    print("PASS: confirmed observations, linked continuations, source access, cross-language retrieval and corrections.")
