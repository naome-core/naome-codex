"""Read correction evidence at one approved Protocol snapshot for one request."""

import time
from collections import defaultdict

from archive_search import approved_snapshot
from bridge import DeliveryError
from evidence import ID


class PinnedEvidence:
    def __init__(self, bridge, binding):
        self.bridge = bridge
        self.lab = binding["lab"]
        self.head, self.scope, self.executable = approved_snapshot(bridge, binding)
        self.documents = {}
        self.by_record = defaultdict(set)
        self.by_target = defaultdict(set)
        self.replaced_readings = set()
        self.limited = False
        self.retry = False
        self.loaded = False
        self.deadline = time.monotonic() + 6

    def call(self, *args):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            self.retry = True
            raise DeliveryError("The approved evidence review reached its time limit.")
        return self.bridge.call(self.lab, *args, executable=self.executable, timeout=remaining)

    def document(self, identifier):
        if identifier not in self.documents:
            try:
                raw = self.call("show", self.head, identifier)
            except DeliveryError:
                raw = None
            self.documents[identifier] = raw if isinstance(raw, dict) and raw.get("scope") == self.scope else None
        return self.documents[identifier]

    def load_notices(self):
        if self.loaded:
            return
        self.loaded = True
        try:
            after = []
            notices = []
            for _ in range(8):
                page = self.call("discover", self.head, "--scope", self.scope, "--kind", "notice",
                                 "--budget", "512", *after)
                if page["head"] != self.head:
                    raise DeliveryError("Unexpected correction inventory.")
                notices.extend(page["ids"])
                self.limited |= bool(page["excluded"])
                if not page["after"]:
                    break
                after = ["--after", page["after"]]
            self.limited |= bool(page["after"]) or len(notices) > 64
            for notice in notices[:64]:
                if not ID.fullmatch(notice):
                    raise DeliveryError("Unexpected correction identifier.")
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
                    impact = self.call("impact", self.head, notice, "--compact", "--budget", "4096")
                except DeliveryError:
                    self.limited = True
                    self.retry = True
                    continue
                if impact["snapshot"] != self.head or impact["notice"] != notice:
                    raise DeliveryError("Unexpected correction impact horizon.")
                self.limited |= bool(impact["frontier"] or impact.get("unscanned"))
                for group in ("by_kind", "needs_reassessment"):
                    for records in impact.get(group, {}).values():
                        for record in records:
                            self.by_record[record].add(notice)
        except DeliveryError:
            self.limited = True
            self.retry = True
