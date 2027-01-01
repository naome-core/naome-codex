"""Read scoped evidence at one approved Protocol snapshot for one request."""

import time
from collections import defaultdict

from protocol_cli import DeliveryError, search_page
from question_view import question_view

# Bound automatic discovery per inventory, including when a projection is absent.
SAMPLE_PAGES = 8
PAGE_STEPS = 512


def notice_review(pins, records, *, visible=None):
    """Project Protocol's impact reports for these IDs without changing any saved verdict."""
    notices, limited = set(), False
    for pin in set(pins) - {None}:
        pin.load_notices()
        limited |= pin.limited
        for ref in records:
            for notice in pin.by_target.get(ref, set()) | pin.by_record.get(ref, set()):
                if visible and not visible(pin, notice):
                    limited = True
                else:
                    notices.add(notice)
    if notices or limited:
        return {"state": "needs_review" if notices else "incomplete", "notices": sorted(notices),
                "limited_coverage": limited, "advisory": True}


class PinnedEvidence:
    def __init__(self, bridge, lab, snapshot, policy=None):
        self.bridge = bridge
        self.lab = lab
        self.head, self.scope, self.executable = snapshot
        self.policy = policy
        self.documents = {}
        self.questions = {}
        self.by_record = defaultdict(set)
        self.by_target = defaultdict(set)
        self.replaced_readings = set()
        self.limited = False
        self.retry = False
        self.loaded = False
        self.deadline = time.monotonic() + 6

    def call(self, *args, data=None, tail=()):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            self.retry = True
            raise DeliveryError("The approved evidence review reached its time limit.")
        return self.bridge.call(self.lab, *args, executable=self.executable, timeout=remaining,
                                data=data, after_input=tail)

    def search(self, predicate, limit, after=None, *, methods=False, kind=None, budget=None):
        clauses = [{"scope": self.scope}, predicate]
        if kind:
            clauses.append({"kind": kind})
        if methods:
            clauses.append({"any": [{"kind": "plan"}, {"kind": "decision"},
                                     {"field": {"path": ["category"], "test": {"eq": "method"}}}]})
        request = {"filter": {"all": clauses}, "limit": limit}
        if budget:
            request["budget"] = budget
        return search_page(self.call, self.head, request, after, selector=predicate)

    def sample(self, predicate, limit, *, methods=False, kind=None):
        """An empty candidate window can precede a match. Keep every visibility gap."""
        hits, after, limited = [], None, False
        for _ in range(SAMPLE_PAGES):
            page = self.search(predicate, limit - len(hits), after, methods=methods, kind=kind, budget=PAGE_STEPS)
            hits.extend(page["hits"])
            limited |= page["limited"]
            after = page.get("after")
            if not after or len(hits) >= limit:
                break
        return {"hits": hits, "after": after, "limited": limited or bool(after or page.get("stop"))}

    def document(self, identifier):
        if identifier not in self.documents:
            try:
                raw = self.call("show", self.head, identifier)
            except DeliveryError:
                raw = None
            self.documents[identifier] = raw if isinstance(raw, dict) and raw.get("scope") == self.scope else None
        return self.documents[identifier]

    def question_records(self, question):
        """Only visible records from the same authorized question and horizon."""
        if question not in self.questions:
            policy = ["--policy", self.policy] if self.policy else []
            try:
                report = self.call("question", question, "--head", self.head, "--budget", "512", *policy)
                self.questions[question] = question_view(report, question, self.head, self.scope)
            except (DeliveryError, ValueError):
                self.questions[question] = {"records": [], "limited_coverage": True,
                                            "coverage_reasons": ["question_unavailable"]}
        return self.questions[question]

    def claim_history(self, claim, document):
        """Return reported assessments and their actual successors at this pin."""
        questions = {edge["target"] for edge in document["inputs"] if edge["role"] == "question"}
        if len(questions) != 1 or document["scope"] != self.scope or not self.document(claim):
            return {}
        question, = questions
        if not self.document(question):
            return {}
        view = self.question_records(question)
        reports = [row for row in view["records"] if row["kind"] == "assessment"
                   and row.get("assessment_scope", {}).get("target") == claim]
        if not reports and not view["limited_coverage"]:
            return {}
        return {"assessment_history": {"question": question, "head": self.head, "records": reports,
                                       "limited_coverage": view["limited_coverage"],
                                       "coverage_reasons": view["coverage_reasons"]}}

    def assessment_report(self, identifier, document):
        # A document can carry arbitrary fields. Only Protocol can recognize
        # the report and its links as a native assessment at this horizon.
        claims = [edge["target"] for edge in document["inputs"] if edge["role"] == "claim"]
        if len(claims) == 1:
            claim = self.document(claims[0])
            if claim and claim["kind"] == "claim":
                history = self.claim_history(claims[0], claim).get("assessment_history", {})
                for row in history.get("records", ()):
                    if row["record_id"] == identifier:
                        return row
        return {"report_unavailable": True}

    def cited_assessment(self, identifier):
        """Report only a checked native receipt. An authored result field is never enough."""
        doc = self.document(identifier)
        if not doc or doc["kind"] != "assessment":
            return None
        report = self.assessment_report(identifier, doc)
        item = {"record_id": identifier, "head": self.head}
        if report.get("assessment_status") != "native":
            return {**item, "report_unavailable": True}
        item.update({k: report[k] for k in ("reported_standing", "open_checks", "visible_reassessments",
                                            "reassessment_omitted") if k in report})
        typed = [k for k in ("judgment", "synthesis", "interpretations") if k in report]
        if typed:
            item["typed_outputs"] = typed
        return item

    def load_notices(self):
        if self.loaded:
            return
        self.loaded = True
        try:
            sample = self.sample({"kind": "notice"}, 64)
            self.limited |= sample["limited"]
            for hit in sample["hits"]:
                notice = hit["id"]
                doc = self.document(notice)
                if not doc or doc["kind"] != "notice":
                    self.retry = True
                    self.limited = True
                    continue
                replacement = any(edge["role"] == "replacement-reading" for edge in doc["inputs"])
                for edge in doc["inputs"]:
                    if replacement and edge["role"] == "source-version":
                        self.replaced_readings.add(edge["target"])
                    if edge["role"] in ("target", "source-version"):
                        self.by_target[edge["target"]].add(notice)
                try:
                    policy = ["--policy", self.policy] if self.policy else []
                    impact = self.call("impact", self.head, notice, "--budget", "4096", *policy)
                except DeliveryError:
                    self.limited = True
                    self.retry = True
                    continue
                self.limited |= bool(impact["frontier"] or impact.get("unscanned"))
                for group in ("by_kind", "needs_reassessment"):
                    for records in impact.get(group, {}).values():
                        for record in records:
                            self.by_record[record].add(notice)
        except DeliveryError:
            self.limited = True
            self.retry = True
