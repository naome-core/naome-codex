"""Exercise bounded search and selected evidence at the public MCP entry point."""

import json
import tempfile
from pathlib import Path

from integration import NAO, cli_output, instrument_cli
from native_lab import Lab, link


def put(lab, i, *flags):
    doc = dict(kind="occurrence", scope=lab.scope, subject=f"Field sheet {i}", fields={"n": i}, inputs=[])
    return cli_output(lab.path, "put", "-", *flags, data=doc)["data"]


def indexed(root):
    lab = Lab(root)
    n = lab.cli("describe", "--capabilities")["search"]["index_block_records"] + 3
    grant = lab.blob('{"purposes":["read","inspect","audit"],"version":1}')
    records = [put(lab, i, "--access", grant) if i == 2 else put(lab, i) for i in range(n)]
    head = lab.snapshot()
    query = {"filter": {"subject": "Field sheet 2"}, "budget": 512, "byte_limit": 1024**2}

    def search(**kwargs):
        return lab.tool("lookup_research", head=head, search=query, **kwargs)

    def strict_missing():
        error = json.loads(search(require_index=True, error=True))
        assert error["code"] == "missing_search_index" and error["effect"] == "none"

    strict_missing()
    scan = search(scan=True)
    assert [r["id"] for r in scan["hits"]] == [records[2]] and scan["examined"] == n
    for bad in (0, -1, True):
        assert lab.capture("index", head=head, blocks=bad, error=True)
    assert search(scan=True, require_index=True, error=True)
    assert lab.tool("lookup_research", head=head, search={**query, "scan": True}, require_index=True, error=True)
    first = lab.capture("index", head=head, blocks=1)
    assert first["head"] == head and not first["complete"] and first["records"] < n
    assert first["cli"][-1]["next_action"] == "continue_index"
    strict_missing()
    lab.start("fresh-reader")
    for _ in range(8):
        progress = lab.capture("index", head=head, blocks=1)
        if progress["complete"]:
            break
    assert progress["complete"] and not progress["limited"] and progress["records"] == n
    result = search(require_index=True)
    assert result["hits"] == scan["hits"] and result["query"] == scan["query"]
    assert result["index"] == "ready" and result["candidates"] == "filtered" and result["examined"] < n
    assert lab.capture("index", head=head)["indexed"] == 0
    assert not lab.capture("index", head=head, blocks=1, rebuild=True)["complete"]
    assert search(require_index=True)["hits"] == scan["hits"]  # An unfinished rebuild stays private.
    assert lab.capture("index", head=head)["complete"]
    lab.cli("withdraw", grant)
    strict_missing()  # The same head no longer has the same readable members.
    restricted = lab.capture("index", head=head)
    assert restricted["complete"] and restricted["limited"] and restricted["records"] == n - 1
    withheld = search(require_index=True)
    assert not withheld["hits"] and withheld["limited_coverage"]


def late_match(root):
    """A long, shared catalogue prefix puts the sole hit past a full index probe."""
    lab = Lab(root)
    caps = lab.cli("describe", "--capabilities")["search"]
    prefix = "station" * (1 + caps["index_prefix_bytes"] // 7)
    records = {}
    for i in range(caps["max_probe"] + 24):
        token = f"{prefix}{i:04d}"
        doc = dict(kind="occurrence", scope=lab.scope, subject=f"Observation {i:04d}", fields={"description": token}, inputs=[])
        records[cli_output(lab.path, "put", "-", data=doc)["data"]] = token
    last = max(records)
    token = records[last]
    head = lab.snapshot()
    lab.project.update(search_head=head)
    lab.save()
    # A broad alternative fills the first page before the exact title on an unindexed snapshot.
    title = f"Observation {token[-4:]}"
    hit, = lab.tool("lookup_research", topic=title, alternatives=["Observation"], project_only=True, limit=1)["hits"]
    assert hit["record_id"] == last and hit["title"] == title
    # Reach the automatic cap on a small fixture. Protocol still issues and validates every cursor.
    narrow = instrument_cli(root / "small_pages.py",
        "import json, subprocess\n"
        "if sys.argv[4] == 'search' and '--inventory' not in sys.argv:\n"
        "    query = dict(json.load(sys.stdin), budget=64)\n"
        f"    sys.exit(subprocess.run([{str(NAO)!r}, *sys.argv[1:]], input=json.dumps(query).encode()).returncode)\n")
    lab.save(executable=narrow)
    options = dict(topic=last, limit=1, project_only=True)
    miss = lab.tool("lookup_research", **options)
    assert not miss["hits"] and miss["native_incomplete"] and miss["resume_head"] == head
    assert "resume_search" not in lab.tool("lookup_research", **options, methods_only=True)
    assert "resume_search" not in lab.tool("lookup_research", **options, source="codex_archive_receipts")
    resume = miss["resume_search"]
    assert resume["project"] == lab.scope and resume["lab"] == "default" and "head" not in resume
    # A match early in the scan must not hide a second one beyond the automatic budget.
    first = min(records)
    mixed = lab.tool("lookup_research", topic=records[first], alternatives=[token], limit=2, project_only=True)
    assert [r["record_id"] for r in mixed["hits"]] == [first] and mixed["native_incomplete"]
    follow = lab.tool("lookup_research", **mixed["resume_search"])
    assert follow["head"] == head and follow["limited_coverage"] and [r["id"] for r in follow["hits"]] == [last]
    found = lab.tool("lookup_research", **resume)
    assert found["limited_coverage"] and found["head"] == head and not found["after"]
    assert [r["id"] for r in found["hits"]] == [last] and found["examined"] == 24
    lab.options["archive_access"] = False
    lab.save()
    assert lab.tool("lookup_research", **resume, error=True)
    lab.options["archive_access"] = True
    lab.save()
    lab.cli("index", "--head", head)
    query = {"filter": {"all": [{"scope": lab.scope}, {"any": [
        {"text": {"all": token}}, {"text": {"prefix": token}}]}]}, "limit": 1}
    request = {"head": head, "search": query, "require_index": True}
    page = lab.tool("lookup_research", **request)
    assert not page["hits"] and page["after"] and page["limited_coverage"]
    result = lab.tool("lookup_research", **request, after=page["after"])
    assert [r["id"] for r in result["hits"]] == [last]

    def find(pin):
        lab.project.update(search_head=pin)
        lab.save()
        match, = lab.tool("lookup_research", topic=token, project_only=True, limit=1)["hits"]
        assert match["record_id"] == last and match["head"] == pin
        return match

    assert "review" not in find(head)
    correction = lab.put("notice", {"reason": "Recheck the original."}, [link("target", last)])
    revised = lab.seal()
    lab.cli("index", "--head", revised)
    flagged = find(revised)
    assert flagged["review"]["notices"] == [correction] and flagged["inspect_before_reuse"]
    assert json.loads(lab.tool("lookup_research", **resume, error=True))["code"] == "invalid_search_cursor"


def gaps(root):
    lab = Lab(root)
    grant = lab.blob('{"purposes":["audit"],"version":1}')
    hidden = [put(lab, -i, "--access", grant) for i in range(1, 7)]
    visible = sorted(put(lab, i) for i in range(12))
    head = lab.snapshot()
    predicate = {"id": visible[-1]}
    selected, flags, cursor = [], [], {}
    for _ in range(len(visible)):
        page = lab.tool("inspect_research", view="inventory", head=head, budget=1, filter=predicate, **cursor)
        assert "excluded" not in page and type(page["limited"]) is bool
        assert page["limited_coverage"] and not any(i in json.dumps(page) for i in hidden)
        flags.append(page["limited"])
        selected.extend(page["ids"])
        if not page["after"]:
            break
        assert not page["ids"] and page["cli"][-1]["resume"]["value"] == page["after"]
        cursor = {"after": page["after"]}
    assert len(flags) == len(visible) and any(flags[:-1]) and selected == [visible[-1]]
    assert not page["after"] and not flags[-1]  # The final clean page cannot clear earlier gaps.
    page = lab.tool("inspect_research", view="custody_inventory", head=head)
    assert page["limited"] and set(visible) <= set(page["ids"]) and grant in page["ids"]
    assert not set(hidden).intersection(page["ids"])
    # A selected member can be verified without disclosing costs on a restricted inventory.
    proof = lab.tool("inspect_research", view="custody_verify", head=head, request={"members": visible[:1]})
    assert proof["verified"][0]["id"] == visible[0] and not proof["unavailable"]
    assert proof["used"] is None and proof["limited_coverage"]
    build = lab.capture("index", head=head)
    assert build["limited"] and build["complete"] and build["cli"][0]["status"] == "partial"


def mixed_inventory(root):
    """The receipt filter is an optimization only. It must include all records or be omitted."""
    lab = Lab(root)
    receipts = []
    native = put(lab, 72)
    for i in range(33):
        title = f"Ledger revision {i:03d}"
        receipts.append(lab.capture("method", title=title, summary="Check samples.", sources=[])["local_record"])
        if i not in (0, 31, 32):
            continue
        head = lab.snapshot() if not i else lab.seal()
        lab.project.update(search_head=head)
        lab.save()
        lab.cli("index", "--head", head)

        def find(topic):
            return lab.tool("lookup_research", topic=topic, limit=1, source="codex_archive_receipts",
                            alternatives=["variant", "control", "notation"], project_only=True)["hits"]

        assert find(title)[0]["record_id"] == receipts[-1]
        assert find("Ledger revision 000")[0]["record_id"] == receipts[0]
        assert not find("Field sheet 72")
        hit, = lab.tool("lookup_research", topic="Field sheet 72", project_only=True)["hits"]
        assert hit["record_id"] == native and hit["source"] == "protocol_snapshot"


def verification(root):
    lab = Lab(root)
    blob = lab.blob("Original sample")
    obs = lab.put("occurrence", {}, [link("source-input", blob)])
    second = lab.put("question", {"text": "How did this change?"})
    head = lab.snapshot()
    members = [blob, second, obs]

    def inspect(view, **kwargs):
        return lab.tool("inspect_research", view=view, head=head, **kwargs)

    def verify(ids=members, after=None, **kwargs):
        req = {"members": ids}
        if after is not None:
            req["after"] = after
        return inspect("custody_verify", request=req, **kwargs)

    one = verify([obs])
    assert one["limited_coverage"] and one["verified"][0]["inputs_selected"] is False
    all_three = verify()
    assert all_three["head"] == head and not all_three["limited_coverage"] and not all_three["unavailable"]
    read = {v["id"]: v for v in all_three["verified"]}
    assert sorted(read) == sorted(members) and read[obs]["inputs_selected"] and read[obs]["interpreted"]
    assert read[blob]["bytes"] == len(b"Original sample") and read[blob]["inputs_selected"] is None
    assert inspect("artifact", record_id=blob)["content"] == "Original sample"
    # A clean last page cannot make a missing first-page input disappear.
    absent = "1:0:" + "0" * 64
    gap = verify([absent, blob], limit=1)
    assert gap["unavailable"] == [absent] and gap["used"] is None
    clean = verify([absent, blob], after=gap["after"])
    assert clean["verified"][0]["id"] == blob and clean["limited_coverage"] and not clean["unavailable"]
    for limits in ({"max_steps": 1}, {"max_bytes": 1}):
        assert json.loads(verify(error=True, **limits))["effect"] == "none"
    for invalid in ([], [blob, blob], ["short"]):
        assert verify(invalid, error=True)
    first = verify(limit=1)
    assert first["after"] == {"request": first["request"], "offset": 1}
    assert first["limited_coverage"] and first["cli"][0]["next_action"] == "continue_verification"
    assert verify([obs, blob], after=first["after"], error=True)
    # End the page inside the second proof, then resume at the first undecided member.
    capped = verify(max_steps=first["used"]["steps"] + 1)
    assert capped["after"] == first["after"] and capped["verified"] == first["verified"]
    rest = verify(list(reversed(members)), after=first["after"])
    assert not rest["after"] and rest["limited_coverage"] and rest["request"] == first["request"]
    assert first["verified"] + rest["verified"] == all_three["verified"]
    listing = inspect("custody_inventory", limit=1)
    assert listing["ids"] == [min(members)] and listing["after"] and listing["limited_coverage"]
    last = inspect("custody_inventory", after=listing["after"])
    assert not last["after"] and last["limited_coverage"] and blob in last["ids"]
    inventory = inspect("inventory", budget=1)
    search = {"head": head, "search": {"filter": {"all": []}, "limit": 1}}
    previous = lab.tool("lookup_research", **search)
    lab.cli("withdraw", blob)
    assert inspect("inventory", budget=1, after=inventory["after"], error=True)
    assert lab.tool("lookup_research", **search, after=previous["after"], error=True)
    assert inspect("custody_inventory", after=listing["after"], error=True)
    assert verify(after=first["after"], error=True)
    missing = verify()
    assert missing["limited_coverage"] and missing["unavailable"] == [blob] and missing["used"] is None
    assert next(row for row in missing["verified"] if row["id"] == obs)["inputs_selected"]
    assert inspect("artifact", record_id=blob, error=True)
    lab.options["archive_access"] = False
    lab.save()
    assert verify(error=True) and inspect("custody_inventory", error=True)


def unconfirmed_pages(root):
    lab = Lab(root)
    left = lab.blob("sheet one")
    right = lab.blob("sheet two")
    head = lab.snapshot()
    request = {"members": [left, right]}
    full = cli_output(lab.path, "custody", "verify", head, "-", "--limit", "1", data=request)
    original = full["data"]
    response = root / "report.json"
    fixture = instrument_cli(root / "pages.py",
        "from pathlib import Path\n"
        "if sys.argv[4:6] == ['custody', 'verify'] or sys.argv[4] in ('index', 'search'):\n"
        f"    print(Path({str(response)!r}).read_text())\n"
        "    sys.exit(0)\n")
    lab.save(executable=fixture)
    for fields in ({"head": left}, {"verified": []}, {"unavailable": [right]},
                   {"after": {"request": right, "offset": 1}}, {"after": None},
                   *({"verified": [{**original["verified"][0], **patch}]} for patch in (
                       {"interpreted": True}, {"verified_profile": head}, {"inputs_selected": "yes"})),
                   {"used": {"steps": 50001, "bytes": 0}}):
        response.write_text(json.dumps({**full, "data": {**original, **fields}}))
        assert lab.tool("inspect_research", view="custody_verify", head=head, request=request, limit=1, error=True)
    for fields in ({"complete": True}, {"head": left}, {"limited": 0}):
        response.write_text(json.dumps({"status": "partial", "effect": "indexed", "next_action": "continue_index",
                                        "data": {"head": head, "complete": False, "records": 0,
                                                 "indexed": 0, "limited": False, **fields}}))
        assert lab.capture("index", head=head, blocks=1, error=True)
    query = {"filter": {"all": []}, "budget": 1, "limit": 1}
    search = cli_output(lab.path, "search", "-", "--head", head, data=query)
    assert search["status"] == "complete" and not search["data"]["hits"]
    for fields in ({"limited": True}, {"stop": False}, {"examined": 2}, {"index": "ready"}):
        response.write_text(json.dumps({**search, "data": {**search["data"], **fields}}))
        assert lab.tool("lookup_research", head=head, search=query, error=True)
    inventory = cli_output(lab.path, "search", "--head", head, "--inventory", "1")
    response.write_text(json.dumps({**inventory, "status": "partial", "next_action": "obtain_readable_input"}))
    assert lab.tool("inspect_research", view="inventory", head=head, budget=1, error=True)
    change = instrument_cli(root / "changed.py",
        "import json\nfrom pathlib import Path\n"
        "if sys.argv[4:6] == ['custody', 'verify']:\n"
        f"    path = Path({str(lab.config)!r})\n"
        "    conf = json.loads(path.read_bytes())\n"
        f"    conf['projects'][{lab.scope!r}]['protocol']['archive_access'] = False\n"
        "    path.write_text(json.dumps(conf))\n")
    lab.save(executable=change)
    error = lab.tool("inspect_research", view="custody_verify", head=head, request=request, error=True)
    assert "configuration changed" in error and left not in error


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as scratch:
        root = Path(scratch).resolve()
        indexed(root / "index")
        late_match(root / "late")
        gaps(root / "gaps")
        mixed_inventory(root / "mixed")
        verification(root / "proofs")
        unconfirmed_pages(root / "unconfirmed")
        print("PASS: bounded publication, empty pages, restricted inventory, pinned proofs and changed access")
