"""Check research evidence against local corrections and the approved archive inventory."""

import json
import time

import wire_json
from evidence import ID, reading_value, scalar_agrees
from native_checks import NativeChecks
from protocol_cli import DeliveryError

LIMIT = 128
# A cited method can itself be corrected. Sharing a question, on its own,
# does not make two conclusions dependent on the same method.
DEPENDENCIES = ("reading", "source-input", "occurrence", "evidence", "references", "payload", "plan")
LOCAL = ("entry e ON e.record={} AND e.event NOT GLOB 'protocol:*' "
         "JOIN binding b ON b.session=e.session AND b.project=? AND b.lab=?")


def linked(document, role):
    return [edge["target"] for edge in document["inputs"] if edge["role"] == role]


def initial_readings(document):
    return [edge["target"] for edge in document["inputs"] if edge["role"] == "reading" or
            (edge["role"] == "occurrence" and edge.get("qualifier") == "initial-reading")]


def assessment_conflict(outcome, report):
    """Compare explicit stances only. A citation alone does not assert agreement."""
    return outcome in ("supported", "refuted") and report.get("reported_standing") != outcome


def check_standing(status, evaluation, cited):
    if not cited or cited.get("report_unavailable"):
        status["limited_coverage"] = True
        if status["state"] == "no_known_correction":
            status["state"] = "incomplete"
    elif assessment_conflict(evaluation.get("outcome"), cited):
        status.update(state="needs_review", conflicting_assessment=evaluation["assessment"])
    elif cited.get("visible_reassessments") or cited.get("reassessment_omitted"):
        status.update(state="needs_review", newer_assessment=True)


def document_at(db, binding, identifier):
    row = db.execute("SELECT e.document FROM entry e JOIN binding b USING(session) "
                     "WHERE e.record=? AND b.project=? AND b.lab=? AND e.event NOT GLOB 'protocol:*' LIMIT 1",
                     (identifier, binding["project"], binding["lab"])).fetchone()
    return wire_json.loads(row[0]) if row else None


def documents_at(db, binding, records):
    rows = db.execute("SELECT e.record,e.document FROM entry e JOIN binding b USING(session) "
                      "WHERE b.project=? AND b.lab=? AND e.event NOT GLOB 'protocol:*' "
                      "AND e.record IN (SELECT value FROM json_each(?))",
                      (binding["project"], binding["lab"], json.dumps(records)))
    return {ref: wire_json.loads(payload) for ref, payload in rows}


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
        sources += (f" UNION SELECT l.owner FROM journal_link l JOIN {LOCAL.format('l.owner')} "
                    f"WHERE l.role IN ({roles}) AND l.target GLOB '1:0:*' AND NOT EXISTS "
                    "(SELECT 1 FROM entry other JOIN binding dst USING(session) "
                    "WHERE other.record=l.target AND dst.project=b.project AND dst.lab=b.lab)")
        params.extend((*scope, *DEPENDENCIES))
    rows = db.execute(f"""
        WITH RECURSIVE roots(id) AS ({sources}), walk(id) AS (SELECT id FROM roots
            UNION SELECT l.owner FROM walk w JOIN journal_link l ON l.target=w.id
                JOIN {LOCAL.format("l.owner")} WHERE l.role IN ({roles},'replacement-reading')
            UNION SELECT old.target FROM walk w JOIN journal_link old ON old.owner=w.id
                JOIN {LOCAL.format("old.owner")} WHERE old.role='source-version')
        SELECT DISTINCT w.id FROM walk w JOIN {LOCAL.format("w.id")}
        WHERE json_extract(e.document,'$.kind')='claim' ORDER BY w.id""", (*params, *scope, *DEPENDENCIES, *scope, *scope))
    return [row[0] for row in rows]


class ReviewGraph:
    def __init__(self, bridge, db, binding, snapshot, historical=False, shared=None):
        self.bridge = bridge
        self.db = db
        self.binding = binding
        self.snapshot = snapshot
        self.historical = historical
        self.shared = shared
        self.documents = {}
        self.cited = {}

    def document(self, identifier):
        if identifier not in self.documents:
            doc = None if self.historical else document_at(self.db, self.binding, identifier)
            if doc is None and self.snapshot:
                doc = self.snapshot.document(identifier)
            self.documents[identifier] = doc
        return self.documents[identifier]

    def finding(self, identifier, document):
        # A document received from another writer can declare arbitrary fields.
        # Only the local receipt authenticates this adapter's retrospective links.
        return (not self.historical and document["fields"].get("retrospective") is True
                and self.db.execute("SELECT 1 FROM entry e JOIN binding b USING(session) WHERE e.record=? "
                                    "AND (e.event GLOB 'research:finding:*:result' OR e.event GLOB 'research:finding:*:checkpoint') "
                                    "AND b.project=? AND b.lab=? LIMIT 1",
                                    (identifier, self.binding["project"], self.binding["lab"])).fetchone() is not None)

    def notices(self, root):
        # Only the retrospective references created through record_finding
        # can lead to another project's journal. Check its current enrollment
        # and pin again before following it. Share one traversal limit.
        pending, seen, limited = [(self, root)], set(), False
        graphs = {self.binding["project"]: self}
        targets = {self: {root}}
        roots = {self: {root}}
        while pending and len(seen) < LIMIT:
            graph, current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            doc = graph.document(current)
            if doc is None:
                limited = True
                continue
            retrospective = graph.finding(current, doc)
            for edge in doc["inputs"]:
                role, target = edge["role"], edge["target"]
                if role not in DEPENDENCIES:
                    continue
                owner = graph
                if role == "references" and retrospective:
                    # Keep the initiating reader's permissions and snapshot
                    # through the whole chain, including intermediate scopes.
                    shared = self.shared or self.bridge.shared_lab(self.binding)
                    dest = shared.reference(self.db, target)
                    if not dest or dest["project"] not in self.bridge.shared_lab(graph.binding).targets:
                        limited = True
                        continue
                    scope = dest["project"]
                    if graph is self and current == root:
                        receipt = shared.cited_assessment(self.db, dest, target)
                        if receipt:
                            self.cited[target] = receipt
                    project = shared.targets[scope]
                    if scope not in graphs:
                        graphs[scope] = ReviewGraph(self.bridge, self.db, project, shared.snapshot(project))
                    owner = graphs[scope]
                    if not owner.snapshot:
                        owner.snapshot = shared.snapshot(project)
                    roots.setdefault(owner, set()).add(target)
                    if "citation_pin" in dest:
                        # A native citation can have notices in either inventory.
                        # Never follow it into a peer's programs or private inputs.
                        targets.setdefault(owner, set()).add(target)
                        definition = shared.definition_view(project)
                        if definition:
                            key = (scope, definition)
                            if key not in graphs:
                                graphs[key] = ReviewGraph(self.bridge, self.db, project, definition, historical=True)
                            targets.setdefault(graphs[key], set()).add(target)
                            roots.setdefault(graphs[key], set()).add(target)
                        continue
                targets.setdefault(owner, set()).add(target)
                # A verified descriptor terminates acquisition at its payload.
                if role != "payload" and target.startswith("1:0:") and target not in seen:
                    pending.append((owner, target))
        limited |= any(record not in seen for _, record in pending)
        notices = {}
        visible = self.shared.notice_filter(self.db) if self.shared else None
        for graph, used in targets.items():
            found, partial = graph.scoped_notices(roots[graph], used)
            if visible and graph.snapshot:
                allowed = {ref: doc for ref, doc in found.items() if visible(graph.snapshot, ref)}
                limited |= len(allowed) != len(found)
                found = allowed
            notices.update(found)
            limited |= partial
        return notices, limited

    def scoped_notices(self, roots, targets):
        limited = False
        candidates = set()
        if not self.historical:
            # Start at the affected links even without planner statistics. A large
            # document still needs just one parameter for all its dependencies.
            rows = self.db.execute(f"""
                SELECT DISTINCT l.owner FROM journal_link l CROSS JOIN {LOCAL.format("l.owner")}
                WHERE l.target IN (SELECT value FROM json_each(?)) AND l.role IN ('target','source-version')
                AND json_extract(e.document,'$.kind')='notice' ORDER BY l.owner LIMIT ?""",
                (self.binding["project"], self.binding["lab"], json.dumps(sorted(targets)), LIMIT + 1))
            candidates.update(row[0] for row in rows)
        native = set()
        if self.snapshot:
            self.snapshot.load_notices()
            limited |= self.snapshot.limited
            for root in roots:
                native.update(self.snapshot.by_record.get(root, ()))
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
                # Never evaluate a selector in the host or construct a
                # substitute policy. Only an admitted Protocol impact report
                # can exempt an input from a regional correction.
                notices[identifier] = doc
            elif identifier in native and not linked(doc, "replacement-reading"):
                notices[identifier] = doc
        return notices, limited


def resolve_reading(graph, reading, notices, result):
    """Follow a single complete replacement chain. A disputed step invalidates the entire selection."""
    history = []
    visited = {reading}
    while notices:
        result["notices"] = history + sorted(notices)
        if len(notices) != 1 or len(history) >= 16:
            result["limited_coverage"] |= len(history) >= 16
            if len({ref for item in notices.values() if linked(item, "source-version") == [reading]
                    for ref in linked(item, "replacement-reading")}) > 1:
                result["competing_replacements"] = True
            return None
        notice_id, notice = next(iter(notices.items()))
        replacements = linked(notice, "replacement-reading")
        if (notice["fields"].get("action") != "correct-input" or reading in linked(notice, "evidence")
                or linked(notice, "source-version") != [reading] or len(replacements) != 1 or replacements[0] in visited
                or notice["fields"].get("coverage") or len(linked(notice, "evidence")) != 1):
            return None
        disputed, partial = graph.notices(notice_id)
        disputed.pop(notice_id, None)
        if disputed or partial:
            result["notices"] = list(dict.fromkeys([*result["notices"], *sorted(disputed)]))
            if disputed:
                result["disputed_by"] = sorted(disputed)
            result["limited_coverage"] |= partial
            return None
        old, new = graph.document(reading), graph.document(replacements[0])
        if not old or not new:
            result["limited_coverage"] = True
            return None
        try:
            validate_replacement(old, new)
        except ValueError:
            return None
        history.append(notice_id)
        reading = replacements[0]
        visited.add(reading)
        notices, partial = graph.notices(reading)
        if partial:
            result["notices"] = history + sorted(notices)
            result["limited_coverage"] = True
            return None
    return reading


def review(bridge, db, binding, claim, document, snapshot=None, *, historical=False, checks=None, deposit=False, shared=None):
    graph = ReviewGraph(bridge, db, binding, snapshot, historical, shared)
    notices, limited = graph.notices(claim)
    result = {"state": "needs_review" if notices else "no_known_correction",
              "notices": sorted(notices), "limited_coverage": limited,
              "basis": "approved_snapshot" if historical else "journal_and_snapshot" if snapshot else "journal"}
    if snapshot:
        result.update(head=snapshot.head, scope=snapshot.scope)
    if not historical and document.get("kind") == "derivation":
        if graph.cited:
            result["cited_assessments"] = list(graph.cited.values())
            for citation in graph.cited.values():
                warning = citation.get("review")
                if warning:
                    result["notices"] = sorted(set(result["notices"]).union(warning["notices"]))
                    result["limited_coverage"] |= warning["limited_coverage"]
                    if result["notices"] or result["state"] == "no_known_correction":
                        result["state"] = warning["state"] if not result["notices"] else "needs_review"
        evaluation = document["fields"].get("evaluation")
        if isinstance(evaluation, dict) and graph.finding(claim, document) and "assessment" in evaluation:
            check_standing(result, evaluation, graph.cited.get(evaluation["assessment"]))
        # A check may still be queued after the authored result was delivered.
        # Never pass off an uncompleted check as an unchallenged conclusion.
        if db.execute("""SELECT 1 FROM entry e JOIN binding b USING(session)
                WHERE e.record IS NULL AND e.event GLOB 'research:finding:*:check-*'
                AND b.project=? AND b.lab=? AND EXISTS (
                    SELECT 1 FROM json_each(e.document,'$.inputs') i
                    WHERE json_extract(i.value,'$.role')='target' AND json_extract(i.value,'$.target')=?
                ) LIMIT 1""", (binding["project"], binding["lab"], claim)).fetchone():
            result["check_pending"] = True
            result["limited_coverage"] = limited = True
        # Only the local queue can authenticate a refusal issued by this adapter.
        failures = []
        for identifier, notice in notices.items():
            if (claim in linked(notice, "target") and "failed_check" in notice["fields"]
                    and db.execute("SELECT 1 FROM entry e JOIN binding b USING(session) WHERE e.record=? "
                                   "AND e.event GLOB 'research:finding:*:check-*' AND b.project=? AND b.lab=?",
                                   (identifier, binding["project"], binding["lab"])).fetchone()):
                failures.append({"notice": identifier, "reason": notice["fields"]["reason"],
                                 **notice["fields"]["failed_check"]})
        if failures:
            result["failed_checks"] = failures
    assertion = document["fields"].get("assertion")
    readings = initial_readings(document)
    if limited or not assertion or len(readings) != 1:
        if limited and result["state"] == "no_known_correction":
            result["state"] = "incomplete"
        return result
    reading = resolve_reading(graph, readings[0], notices, result)
    if reading is None:
        return result
    history = result["notices"]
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
            NativeChecks.require_paired(assertion, measured)
            if saved:
                result["assessment"] = dict(saved)
                standing = saved["standing"]
                if standing not in ("supported", "refuted"):
                    raise ValueError("The recorded assessment is unresolved.")
                agrees = standing == "supported"
            elif deposit:
                return {**result, "reading": reading}
            else:
                if checks is None:
                    checks = NativeChecks(bridge, binding)
                agrees = checks.difference(assertion, measured)
        else:
            agrees = scalar_agrees(assertion, measured)
    except (DeliveryError, KeyError, TypeError, ValueError) as error:
        # Other measurement profiles can be present in approved Protocol archives.
        if isinstance(error, DeliveryError) and checks is not None:
            checks.retry = True
        result.update(limited_coverage=True, state="needs_review" if history else "incomplete")
        return result
    return {**result, "state": "supported_by_reading" if agrees else "refuted_by_reading", "reading": reading}


def reuse_review(bridge, db, binding, record, document, snapshot=None, *, historical=False, shared=None):
    """Attach correction warnings even when the first hit is a measurement or a report."""
    kind = document["kind"]
    if kind not in ("claim", "occurrence", "derivation", "assessment", "decision", "argument", "plan", "question"):
        return {}
    history = snapshot.claim_history(record, document) if snapshot and kind == "claim" else {}
    if historical and kind == "assessment":
        history["assessment"] = snapshot.assessment_report(record, document)
    if historical and (snapshot.policy or kind != "claim" or document["fields"].get("recorded_by") != "Codex MCP"):
        # Arbitrary native methods and links have no host interpretation.
        # Protocol impact is advisory and does not change a historical verdict.
        snapshot.load_notices()
        notices = snapshot.by_record[record] | snapshot.by_target[record]
        evaluation = document["fields"].get("evaluation")
        bound = (kind == "derivation" and document["fields"].get("retrospective") is True
                 and isinstance(evaluation, dict) and isinstance(evaluation.get("assessment"), str)
                 and evaluation["assessment"] in linked(document, "references"))
        if not notices and not snapshot.limited and not bound:
            return history
        status = {"basis": "approved_snapshot", "scope": snapshot.scope, "head": snapshot.head,
                  "notices": sorted(notices), "limited_coverage": snapshot.limited,
                  "state": "needs_review" if notices else "incomplete" if snapshot.limited else "no_known_correction",
                  "advisory": True}
        if bound:
            # Only inspect the receipt visible at this pin. Never import later journal updates.
            cited = snapshot.cited_assessment(evaluation["assessment"])
            if cited:
                status["cited_assessments"] = [cited]
            check_standing(status, evaluation, cited)
    else:
        status = review(bridge, db, binding, record, document, snapshot, historical=historical, shared=shared)
    if "cited_assessments" in status:
        history["cited_assessments"] = status.pop("cited_assessments")
    if kind == "claim" or status["state"] != "no_known_correction":
        history["review"] = status
    return history


def validate_replacement(old, new):
    before, after = reading_value(old), reading_value(new)
    if (any(before.get(k) != after.get(k) for k in ("quantity", "unit", "gauge", "mode", "event"))
            or old["subject"] != new["subject"] or old["scope"] != new["scope"]):
        raise ValueError("The replacement must measure the same quantity, unit and instrument coordinates.")


def assess(bridge, db, binding, claim, *, replay_existing=False, deadline=None):
    """Deposit and replay a bounded Protocol assessment, retaining the original receipt."""
    lab = bridge.configured_lab(binding)
    if not lab:
        raise ValueError("The selected lab is unavailable.")
    checks = NativeChecks(bridge, binding, deadline)
    with db:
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
        if "assessment" not in result:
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

    previous = []
    for reading, notice in steps:
        if notice in saved:
            previous = [saved[notice]]
            continue
        argument, policy = checks.difference_query(lab["path"], claim, reading, rules=bridge.difference_rules,
                                                   subject=document["subject"], scope=document["scope"])
        roots = [argument, policy, *previous, *([notice] if notice else [])]
        horizon = call("snapshot", "Codex recorded arithmetic", *(part for rid in roots for part in ("--root", rid)))
        query = {"target": claim, "arguments": [argument], "policy": policy, "budget": 1024, "previous_receipts": previous}
        output = call("assess", horizon, data=query)
        receipt = output["id"]
        if not ID.fullmatch(receipt) or not call("replay", receipt, "--require-match")["matches"]:
            raise ValueError("The native assessment could not be replayed.")
        with db:
            db.execute("INSERT OR IGNORE INTO native_review VALUES(?,?,?,?,?,?,?,?)",
                       (binding["project"], binding["lab"], claim, reading, notice, receipt, horizon, output["receipt"]["result"]))
        previous = [receipt]
    with db:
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


def finish_review(bridge, db, binding, identifier, category, deadline=None):
    if category == "correction":
        return review_correction(bridge, db, binding, identifier, deadline)
    work = db.execute("SELECT generation FROM pending_review WHERE session=? AND record=?",
                      (binding["session"], identifier)).fetchone()
    result = assess(bridge, db, binding, identifier, deadline=deadline)
    snapshot = bridge.pinned_evidence(binding)
    if work and not (snapshot and snapshot.retry):
        # A concurrent correction can schedule this claim again during its assessment.
        with db:
            db.execute("DELETE FROM pending_review WHERE session=? AND record=? AND generation IS ?",
                       (binding["session"], identifier, work[0]))
    return {"review": result}


def review_correction(bridge, db, binding, notice, deadline):
    session = binding["session"]
    snapshot = bridge.pinned_evidence(binding)
    if snapshot:
        snapshot.load_notices()
    with db:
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
        status = finish_review(bridge, db, binding, claim, "claim", deadline)["review"]
        limited |= status["limited_coverage"]
        if notice in status["notices"]:
            affected.append({"record_id": claim, **status})
    queued = {row[0] for row in db.execute("SELECT record FROM pending_review WHERE session=?", (session,))}
    return {"affected_claims": affected, "limited_coverage": limited or len(candidates) > 16, "advisory": True,
            "queued_claims": len(queued.intersection(candidates))}
