"""Use the local Protocol executable for checks that must not write evidence."""

import json
import tempfile
import time

from protocol_cli import DeliveryError


class NativeChecks:
    def __init__(self, bridge, binding, deadline=None):
        self.bridge = bridge
        lab = bridge.configured_lab(binding)
        self.executable = lab["nao"] if lab else bridge.nao
        self.deadline = deadline if deadline is not None else time.monotonic() + 6
        self.corrections = {}
        self.retry = False

    def call(self, directory, *args, document=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise DeliveryError("The local Protocol check reached its time limit.")
        return self.bridge.call(directory, *args, executable=self.executable,
                                input_text=json.dumps(document) if document is not None else None,
                                timeout=min(remaining, 2))

    def put(self, directory, kind, fields, inputs=(), *, scope="codex-check"):
        return self.call(directory, "put", document={
            "kind": kind, "subject": "Local evidence check", "scope": scope, "fields": fields, "inputs": list(inputs),
        })

    @staticmethod
    def require_paired(assertion, reading):
        if "positions" not in reading:
            raise ValueError("A difference threshold requires paired instrument positions.")
        if assertion["unit"] != reading["unit"]:
            raise ValueError("The claimed unit differs from the reading.")

    def difference(self, assertion, reading):
        self.require_paired(assertion, reading)
        fields = {key: reading[key] for key in ("gauge", "mode", "event", "unit")}
        # An unchecked statement must not enter the selected lab. Run the same registered
        # warrant used for a durable assessment in an isolated Protocol archive.
        with tempfile.TemporaryDirectory(prefix="naome-reading-check-") as directory:
            self.call(directory, "init")
            observed = self.put(directory, "occurrence", {**fields, "positions": reading["positions"]})
            claim = self.put(directory, "claim", {
                **fields, "predicate": "raw-change-above", "threshold": assertion["difference_above"],
            })
            argument = self.put(directory, "argument", {"method": "recorded-difference"}, [
                {"role": "claim", "target": claim}, {"role": "reading", "target": observed},
            ])
            policy = self.put(directory, "policy", {"keys": {}}, scope="research-policy")
            head = self.call(directory, "snapshot", "Check the proposed reading", "--root", argument, "--root", policy)
            result = self.call(directory, "assess", head, document={
                "target": claim, "arguments": [argument], "policy": policy, "budget": 128,
            })["receipt"]["result"]
        if result not in ("supported", "refuted"):
            raise DeliveryError("Protocol could not settle the recorded difference.")
        return result == "supported"

    def correction_may_apply(self, changed, qualifiers):
        if not changed or not qualifiers or any(not qualifier for qualifier in qualifiers):
            return True
        key = (json.dumps(changed, sort_keys=True), tuple(sorted(set(qualifiers))))
        if key not in self.corrections:
            self.corrections[key] = self.check_correction(changed, key[1])
        return self.corrections[key]

    def check_correction(self, changed, qualifiers):
        # The host selects the readable uses. Protocol decides whether each use is
        # outside the correction, using the original qualifiers and selector rules.
        with tempfile.TemporaryDirectory(prefix="naome-correction-check-") as directory:
            self.call(directory, "init")
            source = self.put(directory, "occurrence", {})
            evidence = self.put(directory, "occurrence", {"role": "correction evidence"})
            notice = self.put(directory, "notice", {
                "action": "correct-input", "reason": "Trace the declared correction", "coverage": changed,
            }, [{"role": "source-version", "target": source}, {"role": "evidence", "target": evidence}])
            uses = {self.put(directory, "derivation", {}, [
                {"role": "source-input", "target": source, "qualifier": qualifier},
            ]) for qualifier in qualifiers}
            head = self.call(directory, "snapshot", "Check the recorded input scopes")
            report = self.call(directory, "impact", head, notice, "--compact", "--budget", "512")
        if report["notice"] != notice or report["snapshot"] != head:
            raise DeliveryError("Protocol returned an unexpected correction check.")
        outside = report.get("outside_scope", {}).get("derivation", [])
        return bool(report["frontier"] or report.get("unscanned") or not uses.issubset(outside))
