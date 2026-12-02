"""Check research evidence against local corrections and the approved archive inventory."""

import json
import time
from collections import defaultdict

from evidence import ID, reading_value, scalar_agrees
from native_checks import NativeChecks
from protocol_cli import DeliveryError

LIMIT = 128
DEPENDENCIES = ("reading", "source-input", "occurrence", "evidence", "references", "payload")
LOCAL = " JOIN entry e ON e.record={} JOIN binding b ON b.session=e.session AND b.project=? AND b.lab=? "


def linked(document, role):
    return [edge["target"] for edge in document["inputs"] if edge["role"] == role]


def initial_readings(document):
    return [edge["target"] for edge in document["inputs"] if edge["role"] == "reading" or
            (edge["role"] == "occurrence" and edge.get("qualifier") == "initial-reading")]


def document_at(db, binding, identifier):
    row = db.execute("SELECT e.document FROM entry e JOIN binding b USING(session) "
                     "WHERE e.record=? AND b.project=? AND b.lab=? LIMIT 1",
                     (identifier, binding["project"], binding["lab"])).fetchone()
    return json.loads(row[0]) if row else None


def dependent_claims(db, binding, roots, include_external):
    # UNION removes cycles. Follow a replacement or its justification back to the original
    # reading, since the immutable claim still cites that reading.
    scope = (binding["project"], binding["lab"])
    roles = ",".join("?" for _ in DEPENDENCIES)
    sources = "SELECT value FROM json_each(?)"
    params = [json.dumps(sorted(roots))]
    if include_external:
        # A native intermediate has no journal backlink. Include its local consumers as
        # candidates, then check their actual ancestry and extents against the pinned evidence.
        sources += (f" UNION SELECT l.owner FROM journal_link l {LOCAL.format('l.owner')} "
                    f"WHERE l.role IN ({roles}) AND l.target GLOB '1:0:*' AND NOT EXISTS "
                    "(SELECT 1 FROM entry other JOIN binding dst USING(session) "
                    "WHERE other.record=l.target AND dst.project=b.project AND dst.lab=b.lab)")
        params.extend((*scope, *DEPENDENCIES))
    rows = db.execute(f"""
        WITH RECURSIVE roots(id) AS ({sources}), walk(id) AS (SELECT id FROM roots
            UNION SELECT l.owner FROM walk w JOIN journal_link l ON l.target=w.id
                {LOCAL.format("l.owner")} WHERE l.role IN ({roles},'replacement-reading')
            UNION SELECT old.target FROM walk w JOIN journal_link old ON old.owner=w.id
                {LOCAL.format("old.owner")} WHERE old.role='source-version')
        SELECT DISTINCT w.id FROM walk w {LOCAL.format("w.id")}
        WHERE json_extract(e.document,'$.kind')='claim' ORDER BY w.id""", (*params, *scope, *DEPENDENCIES, *scope, *scope))
    return [row[0] for row in rows]


class ReviewGraph:
    def __init__(self, db, binding, snapshot, checks, historical=False):
        self.db = db
        self.binding = binding
        self.snapshot = snapshot
        self.historical = historical
        self.checks = checks
        self.documents = {}

    def document(self, identifier):
        if identifier not in self.documents:
            doc = None if self.historical else document_at(self.db, self.binding, identifier)
            if doc is None and self.snapshot:
                doc = self.snapshot.document(identifier)
            self.documents[identifier] = doc
        return self.documents[identifier]

    def trace(self, root):
        # Keep the selector of each use. One overlapping path is enough to require review.
        pending, seen, uses = [root], set(), defaultdict(list)
        limited = False
        while pending and len(seen) < LIMIT:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            doc = self.document(current)
            if doc is None:
                limited = True
                continue
            for edge in doc["inputs"]:
                if edge["role"] not in DEPENDENCIES:
                    continue
                target = edge["target"]
                qualifier = edge.get("qualifier") if edge["role"] == "source-input" else None
                uses[target].append(qualifier)
                # Captured payload descriptors terminate acquisition at the verified bytes.
                # Keep the descriptor in uses so a notice against it still reaches the claim.
                if edge["role"] != "payload" and target.startswith("1:0:") and target not in seen:
                    pending.append(target)
        return seen, uses, limited or bool(set(pending) - seen)

    def notices(self, root):
        seen, uses, limited = self.trace(root)
        targets = seen | uses.keys()
        candidates = set()
        if not self.historical:
            # Bound the SQL parameter list even for a single external document with many inputs.
            ordered = sorted(targets)
            for start in range(0, len(ordered), LIMIT):
                batch = ordered[start:start + LIMIT]
                placeholders = ",".join("?" for _ in batch)
                rows = self.db.execute("SELECT DISTINCT l.owner FROM journal_link l " + LOCAL.format("l.owner")
                                       + f"WHERE l.target IN ({placeholders}) AND l.role IN ('target','source-version') "
                                         "AND json_extract(e.document,'$.kind')='notice' LIMIT ?",
                                       (self.binding["project"], self.binding["lab"], *batch, LIMIT + 1)).fetchall()
                candidates.update(row[0] for row in rows)
        native = set()
        if self.snapshot:
            self.snapshot.load_notices()
            limited |= self.snapshot.limited
            native = self.snapshot.by_record.get(root, set())
            for target in targets:
                candidates.update(self.snapshot.by_target.get(target, ()))
            candidates.update(native)
        limited |= len(candidates) > LIMIT
        notices = {}
        for identifier in sorted(candidates)[:LIMIT]:
            doc = self.document(identifier)
            if not doc:
                limited = True
                continue
            original = linked(doc, "source-version")
            if targets.intersection(linked(doc, "target")):
                notices[identifier] = doc
            elif original and original[0] in targets:
                target = original[0]
                changed = doc["fields"].get("coverage")
                if target == root:
                    notices[identifier] = doc
                    continue
                try:
                    applies = self.checks.correction_may_apply(changed, uses[target])
                except DeliveryError:
                    self.checks.retry = True
                    limited = applies = True
                if applies:
                    notices[identifier] = doc
            elif identifier in native and not linked(doc, "replacement-reading"):
                notices[identifier] = doc
        return notices, limited


def review(bridge, db, binding, claim, document, snapshot=None, *, historical=False, checks=None, deposit=False):
    checks = checks if checks is not None else NativeChecks(bridge, binding)
    graph = ReviewGraph(db, binding, snapshot, checks, historical)
    notices, limited = graph.notices(claim)
    result = {"state": "needs_review" if notices else "no_known_correction",
              "notices": sorted(notices), "limited_coverage": limited,
              "basis": "approved_snapshot" if historical else "journal_and_snapshot" if snapshot else "journal"}
    if snapshot:
        result.update(head=snapshot.head, scope=snapshot.scope)
    assertion = document["fields"].get("assertion")
    readings = initial_readings(document)
    if limited or not assertion or len(readings) != 1:
        if limited and not notices:
            result["state"] = "incomplete"
        return result
    reading = readings[0]
    history = []
    visited = {reading}
    while notices:
        result["notices"] = history + sorted(notices)
        if len(notices) != 1 or len(history) >= 16:
            result["limited_coverage"] |= len(history) >= 16
            return result
        notice_id, notice = next(iter(notices.items()))
        replacements = linked(notice, "replacement-reading")
        if (notice["fields"].get("action") != "correct-input" or reading in linked(notice, "evidence")
                or linked(notice, "source-version") != [reading] or len(replacements) != 1 or replacements[0] in visited
                or notice["fields"].get("coverage") or len(linked(notice, "evidence")) != 1):
            return result
        disputed, partial = graph.notices(notice_id)
        disputed.pop(notice_id, None)
        if disputed or partial:
            result["notices"] = list(dict.fromkeys([*result["notices"], *sorted(disputed)]))
            result["limited_coverage"] |= partial
            return result
        old, new = graph.document(reading), graph.document(replacements[0])
        if not old or not new:
            result["limited_coverage"] = True
            return result
        try:
            validate_replacement(old, new)
        except ValueError:
            return result
        history.append(notice_id)
        reading = replacements[0]
        visited.add(reading)
        notices, partial = graph.notices(reading)
        if partial:
            result["notices"] = history + sorted(notices)
            result["limited_coverage"] = True
            return result
    observed = graph.document(reading)
    if not observed:
        result.update(limited_coverage=True, state="needs_review")
        return result
    saved = None
    paired = "difference_above" in assertion
    if paired and not historical:
        saved = db.execute("SELECT receipt,horizon,standing FROM native_review WHERE project=? AND lab=? AND claim=? "
                           "AND reading=? AND notice=?", (binding["project"], binding["lab"], claim, reading,
                                                        history[-1] if history else "")).fetchone()
    try:
        measured = reading_value(observed)
        if paired:
            checks.require_paired(assertion, measured)
            if saved:
                result["assessment"] = dict(saved)
                standing = saved["standing"]
                if standing not in ("supported", "refuted"):
                    raise ValueError("The recorded assessment is unresolved.")
                agrees = standing == "supported"
            elif deposit:
                return {**result, "reading": reading}
            else:
                agrees = checks.difference(assertion, measured)
        else:
            agrees = scalar_agrees(assertion, measured)
    except DeliveryError:
        checks.retry = True
        result.update(limited_coverage=True, state="needs_review" if history else "incomplete")
        return result
    except (KeyError, TypeError, ValueError):
        # Other measurement profiles can be present in approved Protocol archives.
        result.update(limited_coverage=True, state="needs_review" if history else "incomplete")
        return result
    return {**result, "state": "supported_by_reading" if agrees else "refuted_by_reading", "reading": reading}


def validate_replacement(old, new):
    before, after = reading_value(old), reading_value(new)
    if (any(before.get(k) != after.get(k) for k in ("quantity", "unit", "gauge", "mode", "event"))
            or old["subject"] != new["subject"] or old["scope"] != new["scope"]):
        raise ValueError("The replacement must measure the same quantity, unit and instrument coordinates.")


def assess(bridge, binding, claim, *, replay_existing=False, deadline=None):
    """Deposit and replay a bounded recorded-difference assessment, retaining the original receipt."""
    lab = bridge.configured_lab(binding)
    if not lab:
        raise ValueError("The selected lab is unavailable.")
    checks = NativeChecks(bridge, binding, deadline)
    with bridge.open() as db:
        db.execute("BEGIN")
        document = document_at(db, binding, claim)
        if not document or document["kind"] != "claim":
            raise ValueError("A confirmed claim in the selected lab is required.")
        snapshot = bridge.pinned_evidence(binding)
        result = review(bridge, db, binding, claim, document, snapshot, checks=checks, deposit=True)
        if checks.retry:
            raise DeliveryError("A local Protocol check is waiting for retry.")
        if "difference_above" not in document["fields"].get("assertion", {}) or "reading" not in result:
            return result
        steps = [(initial_readings(document)[0], "")]
        for notice in result["notices"]:
            correction = document_at(db, binding, notice) or snapshot.document(notice)
            replacement, = linked(correction, "replacement-reading")
            steps.append((replacement, notice))
        saved = dict(db.execute("SELECT notice,receipt FROM native_review WHERE project=? AND lab=? AND claim=?",
                                (binding["project"], binding["lab"], claim)))

    def call(*args, **kwargs):
        remaining = deadline - time.monotonic() if deadline is not None else 8
        if remaining <= 0:
            raise DeliveryError("The local Protocol assessment reached its time limit.")
        return bridge.call(lab["path"], *args, executable=lab["nao"], timeout=min(remaining, 8), **kwargs)

    if "assessment" in result:
        if replay_existing:
            call("replay", result["assessment"]["receipt"], "--require-match")
        return result

    def put(kind, subject, scope, fields, inputs):
        return call("put", input_text=json.dumps(dict(
            kind=kind, subject=subject, scope=scope, fields=fields, inputs=inputs)))

    policy = put("policy", "Codex recorded arithmetic only", "research-policy", {"keys": {}}, [])
    previous = []
    for reading, notice in steps:
        if notice in saved:
            previous = [saved[notice]]
            continue
        inputs = [{"role": "claim", "target": claim}, {"role": "reading", "target": reading}]
        if notice:
            inputs.append({"role": "evidence", "target": notice})
        argument = put("argument", document["subject"], document["scope"], {"method": "recorded-difference"}, inputs)
        roots = [argument, policy, *previous]
        horizon = call("snapshot", "Codex recorded arithmetic", *(part for rid in roots for part in ("--root", rid)))
        query = {"target": claim, "arguments": [argument], "policy": policy, "budget": 1024, "previous_receipts": previous}
        output = call("assess", horizon, input_text=json.dumps(query))
        receipt = output["id"]
        if not ID.fullmatch(receipt) or not call("replay", receipt, "--require-match")["matches"]:
            raise ValueError("The native assessment could not be replayed.")
        with bridge.open() as db:
            db.execute("INSERT OR IGNORE INTO native_review VALUES(?,?,?,?,?,?,?,?)",
                       (binding["project"], binding["lab"], claim, reading, notice, receipt, horizon, output["receipt"]["result"]))
        previous = [receipt]
    with bridge.open() as db:
        db.execute("BEGIN")
        result = review(bridge, db, binding, claim, document, snapshot, checks=checks)
        if checks.retry:
            raise DeliveryError("A local Protocol check is waiting for retry.")
        return result


def correction_candidates(db, binding, identifier, snapshot):
    notice = document_at(db, binding, identifier)
    if not notice and snapshot:
        notice = snapshot.document(identifier)
    if not notice or notice["kind"] != "notice":
        raise ValueError("A confirmed or approved correction notice in the selected lab is required.")
    roots = set(linked(notice, "source-version") + linked(notice, "target"))
    if snapshot:
        roots.update(record for record, notices in snapshot.by_record.items() if identifier in notices)
        # An archived replacement may connect a newly disputed proof to an old local reading.
        roots.update(snapshot.replaced_readings)
    return dependent_claims(db, binding, roots, snapshot is not None)


def live_impact(bridge, binding, identifier):
    snapshot = bridge.pinned_evidence(binding)
    if snapshot:
        snapshot.load_notices()
    with bridge.open() as db:
        db.execute("BEGIN")
        candidates = correction_candidates(db, binding, identifier, snapshot)
        claims = []
        checks = NativeChecks(bridge, binding)
        limited = len(candidates) > LIMIT or bool(snapshot and snapshot.limited)
        for claim in candidates[:LIMIT]:
            status = review(bridge, db, binding, claim, document_at(db, binding, claim), snapshot, checks=checks)
            limited |= status["limited_coverage"]
            if identifier in status["notices"]:
                claims.append(claim)
    return {"affected_claims": claims, "limited_coverage": limited, "advisory": True,
            **({"head": snapshot.head, "scope": snapshot.scope} if snapshot else {})}


def review_correction(bridge, binding, notice, deadline=None):
    session = binding["session"]
    snapshot = bridge.pinned_evidence(binding)
    if snapshot:
        snapshot.load_notices()
    with bridge.open() as db:
        db.execute("BEGIN IMMEDIATE")
        candidates = correction_candidates(db, binding, notice, snapshot)
        if snapshot and snapshot.retry:
            waiting = db.execute("SELECT 1 FROM pending_review WHERE session=? AND record=?", (session, notice)).fetchone()
            return {"affected_claims": [], "limited_coverage": True, "advisory": True, "review_pending": bool(waiting)}
        dispatched = db.execute("DELETE FROM pending_review WHERE session=? AND record=?", (session, notice)).rowcount
        if dispatched:
            # Transfer the notice to durable claim work before computing any receipts.
            db.executemany("""INSERT INTO pending_review(session,record,category,generation)
                VALUES(?,?,'claim',randomblob(16)) ON CONFLICT(session,record)
                DO UPDATE SET generation=excluded.generation""", ((session, claim) for claim in candidates))
    affected = []
    limited = bool(snapshot and snapshot.limited)
    for claim in candidates[:16]:
        if deadline is not None and time.monotonic() >= deadline:
            limited = True
            break
        status = bridge.finish_review(binding, claim, "claim", deadline)["review"]
        limited |= status["limited_coverage"]
        if notice in status["notices"]:
            affected.append({"record_id": claim, **status})
    with bridge.open() as db:
        queued = {row[0] for row in db.execute("SELECT record FROM pending_review WHERE session=?", (session,))}
    return {"affected_claims": affected, "limited_coverage": limited or len(candidates) > 16, "advisory": True,
            "queued_claims": len(queued.intersection(candidates))}
