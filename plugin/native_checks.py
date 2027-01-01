"""Use the local Protocol executable for checks that must not write evidence."""

import json
import tempfile
import time

from protocol_capture import check_configuration
from protocol_cli import DeliveryError, archive_file


class NativeChecks:
    def __init__(self, bridge, binding, deadline=None):
        self.bridge = bridge
        lab = bridge.configured_lab(binding)
        self.executable = lab["nao"] if lab else bridge.nao
        self.deadline = deadline if deadline is not None else time.monotonic() + 6
        self.retry = False

    def call(self, directory, *args, document=None, payload=None):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise DeliveryError("The local Protocol check reached its time limit.")
        return self.bridge.call(directory, *args, executable=self.executable,
                                data=document, input_bytes=payload, timeout=min(remaining, 2))

    def put(self, directory, kind, fields, inputs=(), *, scope="codex-check", subject="Local evidence check"):
        return self.call(directory, "put", document={
            "kind": kind, "subject": subject, "scope": scope, "fields": fields, "inputs": list(inputs),
        })

    def difference_rule(self, directory):
        capabilities = self.bridge.capabilities(directory, self.executable)
        if "difference" not in capabilities.get("science", {}).get("observation_tests", ()):
            raise DeliveryError("Protocol does not support a recorded difference in this lab.")
        # The assertion names the comparison. Protocol owns endpoint selection,
        # arithmetic, unit checks, interpretation and the resulting receipt.
        definition = {"type": "rule", "predicate": "raw-change-above", "parameters": [], "recorded": ["reading"],
                      "steps": [{"op": "observe", "test": "difference", "role": "reading", "field": "positions",
                                 "matching": ["gauge", "event", "mode"], "unit": "unit", "compare": {"above": "threshold"}}]}
        source = self.call(directory, "blob", payload=json.dumps(definition, sort_keys=True).encode())["id"]
        author = self.call(directory, "blob", payload=b"NAOME Codex paired reading adapter")["id"]
        return self.put(directory, "profile", {"domain": "*", "version": "1", "definition": definition},
                        [{"role": "source-input", "target": source}, {"role": "responsible", "target": author}],
                        scope="science-definition/1", subject="Recorded paired reading")

    def difference_query(self, directory, claim, reading, *, rules=None, **context):
        # Only the immutable definition can be shared within one request.
        # Temporary checks always publish it to their own isolated archive.
        if rules is None:
            rule = self.difference_rule(directory)
        else:
            check_configuration(self.bridge)
            archive = archive_file(directory).stat()
            key = directory, archive.st_dev, archive.st_ino, self.executable, context["scope"]
            if key not in rules:
                rules[key] = self.difference_rule(directory)
            rule = rules[key]
        inputs = [{"role": "claim", "target": claim}, {"role": "reading", "target": reading},
                  {"role": "science-rule", "target": rule}]
        argument = self.put(directory, "argument", {"method": "defined-rule"}, inputs, **context)
        grants = [{"role": "admit-definition", "target": rule}, {"role": "admit-argument", "target": argument}]
        policy = self.put(directory, "policy", {"keys": {}}, grants, scope="research-policy",
                          subject="Codex recorded arithmetic only")
        return argument, policy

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
            argument, policy = self.difference_query(directory, claim, observed)
            head = self.call(directory, "snapshot", "Check the proposed reading", "--root", argument, "--root", policy)
            result = self.call(directory, "assess", head, document={
                "target": claim, "arguments": [argument], "policy": policy, "budget": 128,
            })["receipt"]["result"]
        if result not in ("supported", "refuted"):
            raise DeliveryError("Protocol could not settle the recorded difference.")
        return result == "supported"
