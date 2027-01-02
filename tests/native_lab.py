"""Disposable, enrolled workspaces using the public MCP and CLI entry points."""

import hashlib
import json
from pathlib import Path

from integration import NAO, call, cli, cli_output, environment, initialize, start_turn, value


def link(role, target, qualifier=""):
    return {"role": role, "target": target, "qualifier": qualifier}


def unadmitted_selector(lab):
    # A study may provide a selector without a receiver choosing to trust it.
    # Protocol must leave its effect open in the absence of a matching policy.
    path = lab.parent / "unapproved-selector.json"
    path.write_text(json.dumps({"kind": "profile", "subject": "Proposed regional selector",
                                "scope": "science-definition/1", "fields": {"version": "1"}, "inputs": []}))
    profile = cli(lab, "put", path)
    return profile, cli(lab, "snapshot", "Selector proposal", "--root", profile)


class Lab:
    def __init__(self, directory, scope="trial", *, chat="research", turn="turn", native=True):
        self.root = Path(directory).resolve()
        self.workspace = self.root / "work"
        self.path = self.root / "lab"
        self.config = self.root / "config.json"
        self.workspace.mkdir(parents=True)
        initialize(self.path)
        self.scope = scope
        self.options = {"archive_access": True}
        self.project = {"workspace": str(self.workspace), "lab": str(self.path)}
        if native:
            self.project["protocol"] = self.options
        self.env = environment(self.config)
        self.save()
        self.start(chat, turn)
        self.definitions = []

    def start(self, chat, turn="turn"):
        self.meta, _ = start_turn(self.env, self.workspace, chat, turn)

    def save(self, executable=NAO):
        self.config.write_text(json.dumps({"nao": str(executable), "projects": {self.scope: self.project}}))

    def approve_opaque(self, *fixtures):
        """Classify these exact synthetic inputs in the operator-owned project config."""
        approved = self.project.setdefault("approved_opaque_sha256", [])
        for item in fixtures:
            raw = item.read_bytes() if isinstance(item, Path) else item
            digest = hashlib.sha256(raw).hexdigest()
            if digest not in approved:
                approved.append(digest)

    def tool(self, tool, **args):
        return value(self.env, tool, meta=self.meta, **args)

    def card(self, record, head, view="question", **options):
        reply = call(self.env, "show_research", meta=self.meta, view=view, record_id=record, head=head, **options)
        assert not reply["isError"], reply
        return reply

    def cli(self, *args):
        return cli(self.path, *args)

    def report(self, *args):
        response = cli_output(self.path, *args)
        data = response.pop("data")
        command = " ".join(args[:2]) if args[0] == "science" else args[0]
        return {**data, "cli": [{"command": command, **response}]}

    def capture(self, category, **args):
        return self.tool("capture_research", category=category, **args)

    def blob(self, text):
        return self.capture("blob", text=text)["local_record"]

    def put(self, kind, fields, links=(), *, subject="Test result", scope=None):
        doc = {"kind": kind, "subject": subject, "scope": scope or self.scope, "fields": fields, "inputs": list(links)}
        result = self.capture("document", document=doc)
        assert result["local_record"] and not result["pending_local"], result
        return result["local_record"]

    def define(self, definition, links=(), owner="Research team"):
        source = self.blob(json.dumps(definition, sort_keys=True))
        record = self.put("profile", {"domain": self.scope, "version": "1", "definition": definition},
                          [*links, link("source-input", source), link("responsible", self.blob(owner))],
                          subject="Study definition", scope="science-definition/1")
        self.definitions.append(record)
        return record

    def snapshot(self):
        return self.capture("snapshot", source="Test")["head"]

    def seal(self):
        return self.capture("snapshot", **{"continue": True})["head"]

    def signer(self, alias, role):
        path = self.root / (alias + ".key")
        public = self.cli("keygen", path)
        self.options.setdefault("signers", {})[alias] = {"role": role, "file": str(path), "scope": self.scope}
        self.save()
        return public

    def sign(self, head, record, alias):
        return self.capture("signature", head=head, record_id=record, signer=alias)["signature"]

    def policy(self, **permissions):
        return self.capture("policy", receiver="recipient", definitions=self.definitions, permissions=permissions)["policy"]

    def assess(self, operation, **args):
        return self.tool("assess_research", operation=operation, **args)

    def exchange(self, operation, **args):
        return self.tool("exchange_research", operation=operation, **args)
