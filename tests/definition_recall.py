"""Only offer native definitions actually visible to the requesting lab and project."""

import json
import tempfile
from pathlib import Path

from integration import metadata, value
from native_lab import Lab, link


def author(lab, title):
    # A domain is an applicability label. It cannot grant a different reader access.
    definition = {"type": "method", "parameters": ["sample"], "steps": [{"op": "input", "name": "sample"}]}
    unit = lab.define({"type": "vocabulary", "terms": ["dark", "light"]})
    return lab.put("profile", {"domain": "optics", "version": "2", "definition": definition},
                   [link("parameter", unit, "sample"), link("result-type", unit),
                    link("source-input", lab.blob(json.dumps(definition))), link("responsible", lab.blob("Fixture"))],
                   subject=title, scope="science-definition/1")


def scenario(root):
    lab = Lab(root / "primary", scope="writers")
    initial = lab.snapshot()
    title = "Optical state method"
    method = author(lab, title)
    head = lab.seal()
    lab.start("later-author")
    def lookup(query=title, **args):
        return lab.tool("lookup_research", topic=query, **args)
    result = lookup()
    assert [r["record_id"] for r in result["hits"]] == [method], result
    hit, = result["hits"]
    assert hit["kind"] == "profile" and hit["definition_type"] == "method" and hit["head"] == head
    assert hit["scope"] == "science-definition/1" and hit["inspect_before_reuse"]
    assert lookup(method)["hits"] == [hit]
    profile = lab.cli("show", head, method)
    source, = [e["target"] for e in profile["inputs"] if e["role"] == "source-input"]
    def original(pin=head, **args):
        return lab.tool("inspect_research", view="artifact", record_id=source, head=pin, **args)
    assert original(initial, error=True)
    body = original(project_only=True)
    assert body["payload_sha256_verified"] and json.loads(body["content"]) == profile["fields"]["definition"]
    assert original(byte_range=[0, 3])["content"] == body["content"][:3]
    assert "content" not in original(encoding="digest")
    assert original(byte_range=[0, len(body["content"]) + 1], error=True)
    assert lookup("Different wording", alternatives=[title])["hits"] == [hit]
    assert not lookup(source="codex_archive_receipts")["hits"]
    assert method in json.dumps(lookup("optical classification")["science"])
    report = lab.tool("record_finding", title="Profile inspection", question="Which type did the function require?",
                      method="Read the parameter edge.", observation="A controlled vocabulary.",
                      sources=["Local method"], summary="The input is categorical.", limits="One profile.",
                      references=[{"record_id": method, "relation": "method inspected"}])
    doc = lab.tool("inspect_research", view="record", record_id=report["local_record"])
    assert doc["fields"]["reference_heads"] == {method: head}
    assert "review" not in lookup(report["local_record"])["hits"][0]
    lab.project["search_head"] = initial
    lab.save()
    assert method not in json.dumps(lookup())
    assert original(error=True)
    lab.project.pop("search_head")
    lab.save()
    peer = root / "reader"
    peer.mkdir()
    lab.project["shared_research"] = True

    def configure(**fields):
        data = {"nao": json.loads(lab.config.read_text())["nao"], "projects": {
            lab.scope: lab.project, "readers": {"workspace": str(peer), "lab": str(lab.path), "shared_research": True,
                                              "protocol": {"archive_access": True}, **fields}}}
        lab.config.write_text(json.dumps(data))
    def read(**args):
        return value(lab.env, "lookup_research", meta=metadata(peer, "new-reader"), topic=title, **args)
    configure()
    assert read()["hits"][0]["record_id"] == method
    def from_peer(**args):
        return value(lab.env, "inspect_research", meta=metadata(peer, "new-reader"), view="artifact",
                     head=head, record_id=source, **args)
    assert from_peer()["content"] == body["content"]
    assert from_peer(project_only=True, error=True)
    assert from_peer(project="readers", error=True)
    assert method not in json.dumps(read(project_only=True))
    assert method not in json.dumps(read(project="readers"))
    configure(protocol={})
    assert method not in json.dumps(read())
    assert from_peer(error=True)
    configure(automatic_research=False)
    assert method not in json.dumps(read())
    configure()
    lab.project["automatic_research"] = False
    configure()
    assert method not in json.dumps(read())
    assert from_peer(error=True)
    lab.project.pop("automatic_research")
    lab.save()
    correction = lab.put("notice", {"reason": "The input vocabulary is too narrow."}, [link("target", method)],
                         subject="Optical revision")
    latest = lab.seal()
    hit = lookup()["hits"][0]
    assert hit["record_id"] == method
    assert hit["head"] == latest and hit["review"]["notices"] == [correction]
    assert lookup(report["local_record"])["hits"][0]["inspect_before_reuse"]
    global_notice = lab.put("notice", {"reason": "The original profile was discontinued."}, [link("target", method)],
                            subject="Retired profile", scope="science-definition/1")
    lab.seal()
    for query in (method, report["local_record"]):
        flagged = lookup(query)["hits"][0]
        assert set(flagged["review"]["notices"]) == {global_notice, correction}, flagged
    configure()
    peer_meta = metadata(peer, "new-reader")
    inspection = value(lab.env, "inspect_research", meta=peer_meta, view="study", head=latest, record_id=method)
    assert inspection["notices"] == [correction], inspection
    assert value(lab.env, "inspect_research", meta=peer_meta, view="study", head=latest, record_id=method,
                 project_only=True, error=True)
    peer_notice = value(lab.env, "capture_research", meta=peer_meta, category="document",
                        document={"kind": "notice", "scope": "science-definition/1", "subject": "Reader revision",
                                  "fields": {"reason": "Another domain."}, "inputs": [link("target", method)]})
    latest = lab.seal()
    assert peer_notice["local_record"] in lookup()["hits"][0]["review"]["notices"]
    own = lookup(project_only=True)["hits"][0]
    assert set(own["review"]["notices"]) == {global_notice, correction} and own["review"]["limited_coverage"]
    own = lookup(report["local_record"], project_only=True)["hits"][0]
    assert set(own["review"]["notices"]) == {global_notice, correction} and own["review"]["limited_coverage"]
    own = lab.tool("inspect_research", view="study", head=latest, record_id=method, project_only=True)
    assert set(own["notices"]) == {global_notice, correction} and own["limited"]


def past_first_page(root):
    lab = Lab(root)
    pin = lab.snapshot()
    title = "Lattice surface phase"
    records = []
    for i in range(10):
        result = lab.capture("study", study={
            "subject": title, "responsible": "Local study",
            "definitions": {"phase": {"title": f"{title} {i}",
                                      "definition": {"type": "datatype", "constructors": {"amber": [], "lime": []}}}}
        })
        records.append(result["ids"]["phase"])
    lab.start("later")
    for query in (records[0], title + " 0", title + " 9"):
        hit, = lab.tool("lookup_research", topic=query)["hits"]
        assert hit["record_id"] == (records[-1] if query.endswith(" 9") else records[0])
    for query, options in ((records[0], [records[1], title]), (title, records[:2])):
        page = lab.tool("lookup_research", topic=query, alternatives=options, limit=2)
        assert [hit["record_id"] for hit in page["hits"]] == records[:2]
    assert lab.tool("lookup_research", topic="unrelated")["science"]["limited"]
    lab.project["search_head"] = pin
    lab.save()
    assert records[0] not in json.dumps(lab.tool("lookup_research", topic=title + " 0"))
    assert not lab.tool("lookup_research", topic=records[0], alternatives=[title])["hits"]


def crowded_methods(root):
    lab = Lab(root)
    title = "Optical state method"
    first = author(lab, title)
    doc = lab.cli("show", lab.snapshot(), first)
    methods = [first] + [lab.put("profile", doc["fields"], doc["inputs"], subject=f"{title} {i}",
                                 scope=doc["scope"]) for i in range(34)]
    head = lab.snapshot()
    lab.start("later")
    # Both selected methods lie past the first 32 broad matches in ID order.
    selected = sorted(methods, reverse=True)[:2]
    result = lab.tool("lookup_research", topic="optical", alternatives=selected, methods_only=True, limit=2)
    assert [hit["record_id"] for hit in result["hits"]] == selected
    assert all(hit["head"] == head for hit in result["hits"]) and result["science"]["limited"]


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        scenario(Path(temp))
        past_first_page(Path(temp) / "many")
        crowded_methods(Path(temp) / "methods")
    print("PASS: authorized definition discovery, citations, pins, corrections and isolated readers")
