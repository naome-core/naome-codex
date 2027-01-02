"""Verify scientific decisions through the installed Protocol, including transfer and revision."""

import json
import tempfile
from pathlib import Path

from integration import cli_output, instrument_cli, invoke
from native_lab import Lab, link


def trust_scope(root):
    lab = Lab(root)
    schema = lab.tool("inspect_research", view="specification", definition="PublicKey")["schema"]
    tools = invoke(lab.env, "mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    inputs = {tool["name"]: tool["inputSchema"]["properties"] for tool in tools}
    for key in (inputs["assess_research"]["public_key"], inputs["compare_research"]["controller_key"],
                inputs["inspect_research"]["readback_keys"]["items"]):
        assert key["pattern"] == schema["pattern"]
    # The published historical vector must retain its exact identity even though its key is not current.
    case = lab.cli("specification", "--module", "evidence")["vectors"]["historical_attestation"]
    doc = case["document"]
    saved = lab.capture("document", document=doc, access=case["access"])
    assert saved["local_record"] == case["id"]
    head = lab.snapshot()
    assert lab.cli("show", head, case["id"]) == doc
    fields = doc["fields"]
    assert lab.assess("verify_signature", head=head, role=fields["role"], scope=doc["scope"],
                      signature=case["id"], public_key=doc["subject"], record_id=doc["inputs"][0]["target"],
                      error=True).startswith("Expected a current")
    assert lab.tool("inspect_research", view="question", record_id=case["id"], head=head,
                    readback_keys=[doc["subject"]], error=True).startswith("Expected a current")
    assert lab.capture("policy", receiver="recipient", definitions=[], permissions={"readback_keys": [doc["subject"]]},
                       error=True)


def correction_and_transfer(root):
    lab = Lab(root / "source")
    q = lab.capture("question", title="Did the token increase exceed ten?", summary="Test strict increase.")["local_record"]
    rule = lab.define({"type": "rule", "predicate": "raw-change-above", "parameters": [], "recorded": ["reading"],
                       "steps": [{"op": "observe", "test": "difference", "role": "reading", "field": "positions",
                                  "unit": "unit", "matching": ["gauge", "event", "mode"], "compare": {"above": "threshold"}}]})
    issuer = lab.signer("curator", "notice")
    observer = lab.signer("observer", "data-origin")
    policy = lab.put("policy", {"keys": {"notice": [issuer], "data-origin": [observer]}},
                     [link("admit-definition", rule)], scope="research-policy")
    coords = {"unit": "tokens", "gauge": "counter", "mode": "demo", "event": 1}
    claim = lab.put("claim", {"predicate": "raw-change-above", "threshold": 10, **coords},
                    [link("science-rule", rule), link("question", q)])

    def reading(end):
        r = lab.capture("measurement", title="Test result", summary="Synthetic count.", sources=["Fixture"],
                        measurement={**coords, "positions": [100, end], "source": "fixture"})["local_record"]
        a = lab.put("argument", {"method": "defined-rule", "origin": "synthetic"}, [link("claim", claim), link("reading", r), link("science-rule", rule)])
        return r, a

    cutoff = lab.snapshot()
    original, argument = reading(111)
    origin = lab.sign(lab.seal(), argument, "observer")
    head = lab.seal()
    verify = dict(head=head, record_id=argument, role="data-origin", scope=lab.scope, signature=origin)
    proof = lab.assess("verify_signature", public_key=observer, **verify)
    assert proof["verification"] == "pass" and all(proof[k] == v for k, v in verify.items())
    assert "signing time" in proof["limits"] and "current authorization" in proof["limits"]
    assert lab.assess("verify_signature", public_key=issuer, **verify, error=True)
    for mismatch in ({"scope": "another"}, {"role": "notice"}, {"record_id": original}):
        assert lab.assess("verify_signature", public_key=observer, **{**verify, **mismatch}, error=True)
    request = {"target": claim, "arguments": [argument], "policy": policy, "budget": 4096}
    first = lab.assess("assess", head=head, request=request, explain_warrants=True)
    assert first["receipt"]["result"] == "supported" and argument in first["warrant_records"]
    published = lab.seal()

    def review(horizon, kind="synthetic", standing="current"):
        request = {"commitment": {"cutoff": cutoff}, "horizon": horizon, "policy": policy, "standing": standing,
                   "independent_roles": ["reading"], "cases": [
                       {"inputs": [q], "receipt": first["id"], "origin": kind, "group": "trial"}]}
        return lab.tool("review_research", request=request)["rows"][0]

    before = review(published)
    assert before.get("origin_attestations") == [origin] and "rejection" not in before, before
    assert review(published, "observed")["rejection"]["code"] == "origin_unverified"
    notice = lab.put("notice", {"action": "withdraw", "reason": "The original count omitted a correction."},
                     [link("target", original)])
    lab.sign(lab.seal(), notice, "curator")
    other = lab.put("occurrence", {"value": "Not selected for disclosure."}, subject="Other")
    corrected = lab.seal()
    assert review(corrected)["rejection"]["code"] == "reassessment_required"
    assert "rejection" not in review(corrected, standing="historical")
    impact = lab.tool("inspect_research", view="impact", head=corrected, record_id=notice, policy=policy)
    assert argument in impact["by_kind"]["argument"]
    second = lab.assess("reassess", head=corrected, record_id=first["id"])
    assert second["receipt"]["result"] == "unresolved" and notice in second["receipt"]["applicable_notices"]
    _, replacement = reading(110)
    third = lab.assess("reassess", head=lab.seal(), record_id=second["id"], arguments=[replacement])
    assert third["receipt"]["result"] == "refuted"
    final = lab.seal()
    records = [r["id"] for r in (first, second, third)]
    hit = lab.tool("lookup_research", head=final, query=claim)["hits"][0]
    sequence = {r["record_id"]: r for r in hit["assessment_history"]["records"]}
    assert set(sequence) == set(records), hit
    assert sequence[records[0]]["visible_reassessments"] == [records[1]]
    assert sequence[records[2]]["reported_standing"] == "refuted"
    first_hit = lab.tool("lookup_research", head=published, query=claim)["hits"][0]
    original_report, = first_hit["assessment_history"]["records"]
    assert original_report["reported_standing"] == "supported"
    assert "visible_reassessments" not in original_report
    assert lab.card(claim, final, view="record")["_meta"]["naome/research-block"]["assessment_history"]["records"]
    earlier = lab.card(first["id"], final, view="record")["_meta"]["naome/research-block"]["assessment"]
    assert earlier["reported_standing"] == "supported" and earlier["visible_reassessments"] == [second["id"]]
    for record in records:
        replay = lab.assess("replay", head=final, record_id=record)
        assert replay["matches"] and replay["id"] == record
    question = lab.tool("inspect_research", view="question", head=final, record_id=q)
    assert question == lab.report("question", q, "--head", final)
    card = lab.card(q, final)
    rows = {r["record_id"]: r for r in card["structuredContent"]["records"]}
    assert rows[records[0]]["visible_reassessments"] == [records[1]]
    assert rows[records[2]]["reassessed_from"] == records[1]
    assert rows[records[2]]["reported_standing"] == "refuted"
    assert card["_meta"]["naome/question-content"][notice]["summary"] == "The original count omitted a correction."
    block = lab.card(records[-1], final, view="record")["_meta"]["naome/research-block"]
    assert block["assessment"]["reported_standing"] == "refuted" and not block["summary"]
    assert {row["reported_standing"] for row in question["records"] if row["kind"] == "assessment"} == {
        "supported", "unresolved", "refuted"}
    assert lab.tool("inspect_research", view="explain", head=final, record_id=third["id"]) == lab.report("explain", final, third["id"])
    selected = dict(head=final, roots=[records[-1]], receipts=records)
    preview = lab.exchange("preview", **selected)
    assert preview["verification"]["omitted"] and other in preview["verification"]["gaps"]
    assert any("codex_turn" in row["fields"] for row in preview["disclosure"]["records"])
    failed = lab.exchange("extract", file="partial.nao", allow_partial=True, **selected)
    assert not failed["completed"] and failed["reason"] == "replay_not_verified"
    assert not (lab.path / "exchange" / "partial.nao").exists()
    assert [r["matches"] for r in failed["replays"]] == [True, False, False]
    original_only = dict(head=final, roots=[records[-1]], receipts=records[:1], file="original.nao")
    refused = lab.exchange("extract", **original_only)
    assert not refused["completed"] and refused["reason"] == "partial_archive"
    subset = lab.exchange("extract", **original_only, allow_partial=True)
    assert subset["completed"] and subset["replays"][0]["matches"] and not subset["verification"]["complete"]
    handoff = lab.exchange("extract", head=final, file="study.nao", full=True, receipts=records)
    assert handoff["completed"] and all(r["matches"] for r in handoff["replays"])
    assert lab.exchange("extract", head=final, file="study.nao", full=True, error=True)
    target = Lab(root / "target", scope="recipient")
    target.options.update(exchange_directory=str(lab.path / "exchange"))
    target.approve_opaque(*(lab.path / "exchange" / name for name in ("original.nao", "study.nao")))
    target.save()
    blocked = target.exchange("merge", sources=[dict(expected_head=final, file="original.nao", receipts=records)], allow_partial=True)
    assert not blocked["completed"] and blocked["reason"] == "replay_not_verified"
    # The package contains its ancestors. Each is a valid pin for that narrower inventory.
    assert target.exchange("open", expected_head=head, file="study.nao")["verification"]["head"] == head
    assert target.exchange("merge", sources=[dict(expected_head="1:1:" + "f" * 64, file="study.nao")], error=True)
    assert target.tool("inspect_research", view="record", head=final, record_id=q, error=True)
    incoming = dict(expected_head=final, file="study.nao", receipts=records)
    opened = target.exchange("open", **incoming)
    assert opened["verification"]["head"] == final and all(r["matches"] for r in opened["replays"])
    page = target.exchange("open", **incoming, budget=3)["disclosure"]
    assert page["after"] and page["limited_coverage"]
    seen = {row["id"] for row in page["records"]}
    while page["after"]:
        page = target.exchange("open", **incoming, after=page["after"])["disclosure"]
        added = {row["id"] for row in page["records"]}
        assert not seen.intersection(added)
        seen.update(added)
    assert {q, notice, original, other, *records} <= seen
    assert target.exchange("open", **incoming, after=head + "/" + q, error=True)
    assert target.exchange("merge", sources=[incoming])["completed"]
    assert target.exchange("merge", sources=[incoming])["completed"]
    assert target.assess("replay", record_id=records[-1], head=final)["matches"]
    assert target.tool("resume_research", question=q, head=final, error=True)
    assert not target.tool("lookup_research", query=q, head=final)["hits"]
    assert target.tool("lookup_research", query=q, head=final, scope=lab.scope)["hits"][0]["record_id"] == q
    resumed = target.tool("resume_research", head=final, question=q, scope=lab.scope, include_workflow=True)
    assert resumed["workflow"]["records"] == question["records"]
    assert target.card(q, final)["structuredContent"]["records"] == card["structuredContent"]["records"]
    joint = target.exchange("join", heads=[final, target.snapshot()])["head"]
    assert target.tool("inspect_research", view="record", head=joint, record_id=q)["kind"] == "question"

    # Only the named value should cross the disclosure boundary. The mapping remains private.
    key = lab.signer("publisher", "selected-fields")
    selection = {"subject": "Decision threshold", "scope": lab.scope,
                 "fields": {"limit": {"source": "claim", "path": ["threshold"]}}}
    disclosure = dict(head=published, record_id=first["id"], signer="publisher",
                      file="limit.nao", selection=selection)
    assert lab.exchange("project", **{**disclosure, "signer": "curator"}, error=True)
    assert lab.exchange("project", **{**disclosure, "selection": {**selection, "scope": "other"}}, error=True)
    assert lab.exchange("project", **disclosure, registered=True, error=True)
    assert not (lab.path / "exchange" / "limit.nao").exists()
    selected = lab.exchange("project", **disclosure)
    assert selected["cli"][-1]["effect"] == "projection_published"
    assert lab.exchange("project", **disclosure)["head"] == selected["head"]
    package_file = lab.path / "exchange" / "limit.nao"
    lab.approve_opaque(package_file)
    lab.save()
    package = lab.exchange("open", file="limit.nao", expected_head=selected["head"])
    assert selected["private_mapping"] not in str(package)
    recipient = Lab(root / "disclosed", scope="recipient")
    recipient.options["exchange_directory"] = str(lab.path / "exchange")
    recipient.approve_opaque(package_file)
    recipient.save()
    assert recipient.exchange("merge", sources=[dict(file="limit.nao", expected_head=selected["head"])])["completed"]
    out = recipient.cli("show", selected["head"], selected["projection"])
    assert out["fields"]["values"] == {"limit": 10}
    assert recipient.assess("verify_signature", head=selected["head"], record_id=selected["projection"],
                            signature=selected["attestation"], public_key=key, scope=lab.scope,
                            role="selected-fields")["verification"] == "pass"
    # A private mapping changes visibility at future full inventories. Retain the gap,
    # even with a known correction. Do not silently substitute historical standing.
    current = lab.seal()
    rejected = review(current)["rejection"]
    assert rejected["code"] == "input_unavailable", rejected
    assert "rejection" not in review(current, standing="historical")
    assert review(corrected)["rejection"]["code"] == "reassessment_required"


def multiple_methods(root):
    lab = Lab(root)
    question = lab.put("question", {"title": "Does the change save tokens?"}, subject="Does the change save tokens?")
    dimension = lab.define({"type": "base_dimension"})
    quantity = lab.define({"type": "quantity"}, [link("dimension", dimension)])
    unit = lab.define({"type": "unit", "symbol": "tokens", "factor": [1, 1]}, [link("quantity", quantity)])
    claim = lab.put("claim", {"predicate": "improved", "statement": "The change saves tokens."},
                    [link("question", question)], subject="token saving")

    def count(n, title):
        return lab.put("occurrence", {"value": [n, 1], "summary": title},
                       [link("unit", unit), link("source-input", lab.blob(str(n)))], subject="token saving")

    x, y = count(30, "First task."), count(-5, "Second task.")

    def application(extra):
        inputs = [{"op": "input", "name": "x"}, {"op": "input", "name": "y"}, {"op": "constant", "value": [0, 1]}]
        rule = lab.define({"type": "rule", "parameters": ["x", "y"], "steps": inputs + extra},
                          [link("parameter", quantity, "x"), link("parameter", quantity, "y"), link("unit", unit, "2")])
        return lab.put("argument", {"method": "defined-rule"},
                       [link("claim", claim), link("science-rule", rule), link("input", x, "x"), link("input", y, "y")],
                       subject="token saving")

    total = application([{"op": "add", "left": 0, "right": 1}, {"op": "greater", "left": 3, "right": 2}])
    both = application([{"op": "greater", "left": 0, "right": 2}, {"op": "greater", "left": 1, "right": 2},
                        {"op": "and", "left": 3, "right": 4}])
    label = lab.define({"type": "datatype", "constructors": {"supported": [], "refuted": [], "unresolved": []}})

    def interpret(side):
        method = lab.define({"type": "evaluator", "parameters": ["a", "b"], "cases": [{"when": ["left", "right"], "then": side}]},
                            [link("parameter", label, "a"), link("parameter", label, "b"), link("result-type", label)])
        return lab.put("derivation", {"facts": {"a": ["standing", "total"], "b": ["standing", "both"]}},
                       [link("method", method), link("argument", total, "total"), link("argument", both, "both")],
                       subject="token saving")

    policy = lab.policy(arguments=[total, both], judgment=interpret("left"), interpretations=[["both", interpret("right")]])
    head = lab.snapshot()
    result = lab.assess("compute", record_id=x, policy=policy, head=head)
    assert result == lab.report("science", "compute", head, policy, x)
    request = {"target": claim, "arguments": [total, both], "policy": policy, "budget": 4096}
    assessed = lab.assess("assess", head=head, request=request)
    receipt = assessed["receipt"]
    assert receipt.get("result") is None
    assert receipt["judgment"]["calculation"]["value"]["constructor"] == "supported"
    assert receipt["interpretations"]["both"]["calculation"]["value"]["constructor"] == "refuted"
    assert "compare-interpretations" in {task["key"]["code"] for task in receipt["open_tasks"]}
    assert lab.assess("replay", record_id=assessed["id"])["matches"]
    final = lab.seal()
    hit = lab.tool("lookup_research", head=final, query=claim, policy=policy)["hits"][0]
    report, = hit["assessment_history"]["records"]
    assert report["typed_outputs"] == ["judgment", "interpretations"] and "reported_standing" not in report
    native = lab.tool("inspect_research", view="question", head=final, record_id=question, policy=policy)
    row, = [r for r in native["records"] if r["id"] == assessed["id"]]
    assert row["judgment"] == receipt["judgment"] and row["interpretations"] == receipt["interpretations"]
    card = lab.card(question, final, policy=policy)
    item, = [r for r in card["structuredContent"]["records"] if r["record_id"] == assessed["id"]]
    assert item["judgment"]["calculation"]["value"]["constructor"] == "supported"
    assert item["interpretations"]["both"]["calculation"]["value"]["constructor"] == "refuted"
    assert "compare-interpretations" in {t["key"]["code"] for t in item["open_tasks"]}
    content = card["_meta"]["naome/question-content"]
    assert content[x]["measurement"] == {"quantity": "token saving", "value": "30", "unit": "tokens"}
    assert content[y]["measurement"]["value"] == "-5"
    single = lab.card(y, final, view="record")["_meta"]["naome/research-block"]
    assert single["measurement_display"] == content[y]["measurement"]
    assert lab.tool("inspect_research", view="summary", head=final, record_id=x)["measurement"] == content[x]["measurement"]
    assert lab.capture("snapshot", roots=[question], **{"continue": True}, error=True)
    lab.project["search_head"] = final
    lab.save()
    scoped = lab.tool("inspect_research", view="question", record_id=question)
    assert unit not in str(scoped) and policy not in str(scoped)
    assert any("judgment" in r for r in scoped["records"])


def native_selectors(root):
    lab = Lab(root)
    names = lab.define({"type": "vocabulary", "terms": ["red", "blue"]})
    same = lab.define({"type": "rule", "parameters": ["change", "use"], "steps": [
        {"op": "input", "name": "change"}, {"op": "input", "name": "use"}, {"op": "equal", "left": 0, "right": 1},
    ]}, [link("parameter", names, "change"), link("parameter", names, "use")])
    policy = lab.policy(selectors=[same])
    source = lab.capture("observation", title="Survey notes", summary="Two groups.", sources=["Fixture"])["local_record"]
    evidence = lab.capture("observation", title="Readback", summary="One group changed.", sources=["Fixture"])["local_record"]
    head = lab.snapshot()

    def region(name):
        return {"profile": same, "selector": name}

    def observe(name):
        return lab.capture("observation", input_head=head, title=f"Group {name}", summary="Reviewed the survey.",
                           inputs=[{"role": "source-input", "target": source, "coverage": region(name)}])["local_record"]

    affected, unaffected = observe("red"), observe("blue")
    notice = lab.capture("correction", input_head=head, title="Survey correction", summary="One answer was duplicated.",
                         coverage=region("red"), inputs=[{"role": "source-version", "target": source},
                                                        {"role": "evidence", "target": evidence}])["local_record"]
    final = lab.seal()
    args = {"view": "impact", "head": final, "record_id": notice}
    unknown = lab.tool("inspect_research", **args)
    assert {affected, unaffected} <= set(unknown["needs_reassessment"]["occurrence"])
    impact = lab.tool("inspect_research", **args, policy=policy)
    assert impact == {**lab.report("impact", final, notice, "--policy", policy),
                      "request": {**args, "policy": policy}, "advisory": True, "limited_coverage": False}
    assert impact["policy_applied"] and not impact["byte_limit_reached"]
    assert unknown["cli"][0]["status"] == "open" and not unknown["policy_applied"]
    assert "correction_authority" not in impact or impact["correction_authority"] is None
    size = impact["bytes_read"]
    for allowance in (0, size - 1, size):
        request = dict(args, byte_limit=allowance, policy=policy)
        reply = lab.tool("inspect_research", **request)
        expected = lab.report("impact", final, notice, "--policy", policy, "--byte-limit", str(allowance))
        limited = allowance < size
        assert reply == {**expected, "request": request, "advisory": True, "limited_coverage": limited}
        assert reply["byte_limit_reached"] == limited and reply["bytes_read"] <= allowance
        if limited:
            assert reply["frontier"] == [notice] and not reply["policy_applied"]
            assert reply["cli"][0]["next_action"] == "increase_byte_budget"
            assert not any(reply.get(k) for k in ("by_kind", "needs_reassessment", "outside_scope", "correction_authority"))
    one = lab.tool("inspect_research", **args, budget=1, policy=policy)
    assert one["unscanned"] and one["limited_coverage"] and not one["policy_applied"]
    assert one["cli"][0]["next_action"] == "increase_budget" and not one["byte_limit_reached"]
    maximum = lab.cli("describe", "--capabilities")["assessment_limits"]["max_bytes"]
    over = dict(args, byte_limit=maximum + 1)
    failure = json.loads(lab.tool("inspect_research", **over, error=True))
    assert failure["status"] == "failed" and failure["effect"] == "none"
    assert failure["next_action"] == "check_limits" and failure["request"] == over
    for bad in (False, -1, "100"):
        assert lab.tool("inspect_research", **args, byte_limit=bad, error=True)
    assert affected in impact["by_kind"]["occurrence"] and unaffected in impact["outside_scope"]["occurrence"], impact

    # Retain a classification only when the command, limits and exact subject agree.
    canned = root / "impact.json"
    real = cli_output(lab.path, "impact", final, notice, "--policy", policy)
    stopped = cli_output(lab.path, "impact", final, notice, "--policy", policy, "--byte-limit", "0")
    lab.save(executable=instrument_cli(root / "impact.py",
        "from pathlib import Path\nif sys.argv[4] == 'impact':\n"
        f"    print(Path({str(canned)!r}).read_text())\n    sys.exit(0)\n"))
    for data in ({"notice": source}, {"snapshot": head}, {"bytes_read": True}, {"byte_limit_reached": 0},
                 {"bytes_read": maximum + 1}, {"policy_applied": False}, {"frontier": [notice]}):
        canned.write_text(json.dumps({**real, "data": {**real["data"], **data}}))
        assert "correction" in lab.tool("inspect_research", **args, policy=policy, error=True)
    for data in ({"by_kind": real["data"]["by_kind"]}, {"frontier": []}, {"policy_applied": True},
                 {"correction_authority": source}):
        canned.write_text(json.dumps({**stopped, "data": {**stopped["data"], **data}}))
        assert "correction" in lab.tool("inspect_research", **args, byte_limit=0, policy=policy, error=True)
    lab.save()
    for target in (affected, unaffected):
        first = lab.tool("lookup_research", head=final, query=target)["hits"][0]
        assert first["review"]["notices"] == [notice]
        checked = lab.tool("lookup_research", head=final, query=target, policy=policy)
        assert checked["policy"] == policy
        assert ("review" in checked["hits"][0]) == (target == affected)
        card = lab.card(target, final, view="record", policy=policy)["_meta"]["naome/research-block"]
        assert ("review" in card) == (target == affected)


def point_reads(root):
    source, receiver = Lab(root / "source"), Lab(root / "receiver")
    q = source.put("question", {"probe": "Can the recipient read two selected records?"})
    item = source.put("occurrence", {"value": "Read this."})
    private = source.put("occurrence", {"private": "Withheld."}, subject="Do not disclose")
    head = source.snapshot()
    members = [q, item]
    first = source.exchange("preview", head=head, members=members, budget=1)
    assert first["verification"]["point_read"]
    disclosure = first["disclosure"]
    assert len(disclosure["records"]) == 1 and disclosure["after"] and disclosure["limited_coverage"]
    rest = source.exchange("preview", head=head, members=members, after=disclosure["after"])
    assert {r["id"] for r in disclosure["records"] + rest["disclosure"]["records"]} == set(members)
    assert "Do not disclose" not in str(first) + str(rest)
    published = source.exchange("extract", head=head, file="points.nao", members=members, allow_partial=True)
    assert published["completed"] and published["verification"]["point_read"]
    receiver.options.update(exchange_directory=str(source.path / "exchange"))
    receiver.approve_opaque(source.path / "exchange" / "points.nao")
    receiver.save()
    pin = dict(file="points.nao", expected_head=head)
    receiver.options["max_transfer_bytes"] = 1
    receiver.save()
    assert "transfer limit" in receiver.exchange("open", **pin, members=members, error=True)
    receiver.options.pop("max_transfer_bytes")
    receiver.save()
    assert receiver.exchange("open", **pin, members=[private], error=True)
    opened = receiver.exchange("open", **pin, members=members)
    assert {row["id"] for row in opened["disclosure"]["records"]} == set(members)
    assert receiver.exchange("merge", sources=[pin], members=members, allow_partial=True)["completed"]
    assert receiver.tool("inspect_research", view="record", head=head, record_id=q)["kind"] == "question"
    assert receiver.tool("inspect_research", view="record", head=head, record_id=private, error=True)


def local_controls(root):
    lab = Lab(root)
    assert lab.tool("inspect_research", view="capabilities")["protocol"] == lab.cli("describe", "--capabilities")
    for definition in ("Document", "ComparisonRequest", "ProposalRequest", "AssessmentQuery", "ReviewRequest"):
        assert lab.tool("inspect_research", view="specification", definition=definition)["schema"]["type"] == "object"
    payload = lab.workspace / "input.txt"
    payload.write_bytes(b"observations\n")
    lab.save(executable=root / "missing")
    queued = lab.capture("file", artifact_file={"file": "input.txt", "media_type": "text/plain"})
    assert queued["pending_local"] == 1 and not queued["local_record"]
    payload.write_bytes(b"later revision\n")
    revoked = instrument_cli(root / "revoke.py",
        "import json, os, sys\nfrom pathlib import Path\n"
        "if '--capabilities' in sys.argv:\n"
        "    config = Path(os.environ['NAOME_CODEX_CONFIG'])\n"
        "    data = json.loads(config.read_bytes())\n"
        "    data['projects']['trial']['protocol']['archive_access'] = False\n"
        "    config.write_text(json.dumps(data))\n"
        "if 'capture' in sys.argv:\n"
        "    Path(__file__).with_suffix('.attempt').touch()\n")
    lab.save(executable=revoked)
    delayed = lab.tool("retry_research_delivery")
    assert delayed["pending_local"] == 1 and "configuration changed" in delayed["local_retry"]
    assert not (root / "revoke.attempt").exists()
    lab.options["archive_access"] = False
    lab.save()
    assert lab.tool("retry_research_delivery")["pending_local"] == 1
    assert lab.capture("document", document={}, error=True)
    assert lab.tool("inspect_research", view="specification", definition="Document")["definition"] == "Document"
    assert lab.tool("inspect_research", view="archive", error=True)
    assert lab.capture("question", title="Offline note", summary="Codex keeps working.")["local_record"]
    lab.options["archive_access"] = True
    lab.save()
    done = lab.tool("retry_research_delivery")
    assert done["pending_local"] == 0
    descriptor = done["native_captures"][0]["record"]
    head = lab.snapshot()
    output = lab.exchange("recover", descriptor=descriptor, head=head, file="copy.txt", bytes=64)
    assert Path(output["file"]).read_bytes() == b"observations\n"
    assert lab.exchange("recover", descriptor=descriptor, head=head, file="copy.txt", bytes=64, error=True)
    raw = lab.blob("12.0 °C\n")
    selected = lab.capture("snapshot", source="Selected reading", roots=[raw], max_steps=512)["head"]
    assert lab.capture("snapshot", source="Selection budget", max_steps=512, error=True)
    resolved = lab.exchange("show", head=selected, record_id=raw, file="reading.txt")
    assert Path(resolved["file"]).read_bytes() == "12.0 °C\n".encode()
    assert lab.exchange("show", head=selected, record_id=raw, file="reading.txt", error=True)
    for filename in ("../outside.nao", "input/secret.nao", "--db", "a.txt", "C:\\file.nao"):
        assert lab.exchange("extract", file=filename, head=head, full=True, error=True)
    assert lab.exchange("extract", file="all.nao", roots=[], head=head, error=True)
    assert lab.capture("signature", head=head, record_id=descriptor, signer=str(root / "unknown.key"), error=True)
    assert lab.capture("policy", receiver="--db", definitions=[], error=True)
    declared = lab.put("assessment", {"original_transcript": {"result": "supported"}})
    unchecked = lab.card(declared, lab.snapshot(), view="record")["_meta"]["naome/research-block"]
    assert unchecked["assessment"] == {"report_unavailable": True}
    assert lab.capture("document", document={"kind": "invalid"}, error=True)
    assert lab.tool("research_status")["pending_local"] == 0


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        trust_scope(base / "trust")
        local_controls(base / "controls")
        point_reads(base / "point")
        multiple_methods(base / "methods")
        native_selectors(base / "selectors")
        correction_and_transfer(base / "corrections")
    print("PASS: native input custody, competing interpretations, corrections, replay, and local .nao transfer.")
