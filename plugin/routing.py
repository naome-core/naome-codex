"""Validate enrolled lab names and resolve explicit lab arguments."""

import json
import re
import time
from pathlib import Path

import wire_json
from journal import RESEARCH_ENTRY
from pinned_evidence import PinnedEvidence, notice_review
from protocol_capture import archive_access
from protocol_cli import DeliveryError

NAME = r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}"


def configured_labs(project):
    labs = project.get("labs")
    if labs is None:
        labs = {"default": {"directory": project["lab"], "search_head": project.get("search_head"),
                            "search_scope": project.get("search_scope"), "protocol": project.get("protocol", {})}}
    if not isinstance(labs, dict) or not labs:
        raise ValueError("Configure at least one lab for the NAOME project.")
    resolved = {}
    for name, settings in labs.items():
        if not re.fullmatch(NAME, name) or name.casefold() in resolved:
            raise ValueError("NAOME lab names must be distinct letters, numbers, dashes or underscores.")
        # Per-lab executables must meet the same Protocol minimum as the default.
        if "archive" in settings:
            archive = settings["archive"]
            if "directory" in settings or not isinstance(archive, dict):
                raise ValueError("Use an archive with its own directory and nao path.")
            executable = archive.get("nao")
            if not isinstance(executable, str) or not Path(executable).is_absolute():
                raise ValueError("A pinned archive requires an absolute nao executable path.")
            path = Path(archive["directory"])
        else:
            executable = None
            path = Path(settings["directory"])
        if not path.is_absolute():
            raise ValueError("Lab directories must be absolute.")
        resolved[name.casefold()] = {"name": name, "path": str(path.resolve()), "nao": executable,
                                     "search_head": settings.get("search_head"),
                                     "search_scope": settings.get("search_scope"),
                                     "protocol": settings.get("protocol", {}),
                                     "automatic_research": (project.get("automatic_research", True) is True
                                                            and settings.get("automatic_research", True) is True)}
    if len({lab["path"] for lab in resolved.values()}) != len(resolved):
        raise ValueError("Configure each lab directory only once in a project.")
    default = project.get("default_lab")
    if default is not None and (not isinstance(default, str) or default.casefold() not in resolved):
        raise ValueError("default_lab must name a configured NAOME lab.")
    return resolved, default.casefold() if default else next(iter(resolved)) if len(resolved) == 1 else None


def named_lab(labs, name):
    if not isinstance(name, str) or name.casefold() not in labs:
        raise ValueError("The specified lab is not enrolled in this project.")
    return labs[name.casefold()]


def lab_at(labs, path):
    return next((lab for lab in labs.values() if lab["path"] == path), None)


def project_only(arguments):
    local = arguments.get("project_only", False)
    if type(local) is not bool or local and {"project", "lab"} & arguments.keys():
        raise ValueError("For the active project only, use project_only=true and omit project and lab.")
    return local


class SharedLab:
    """The projects and Protocol views available for one automatic research request."""

    def __init__(self, bridge, binding, *, head=None, project_only=False):
        self.bridge = bridge
        self.head = head
        self.directory = binding["lab"]
        self.project = binding["project"]
        self.project_only = project_only
        self.active = bridge.configured_lab(binding)
        self.targets = {}
        self.snapshots = {}
        self.views = {}
        self.loaded = False
        if not self.active or not self.active["automatic_research"] or self.active["search_scope"] not in (
                None, binding["project"]):
            return
        for scope, name in bridge.project_names.items():
            if scope != binding["project"] and (project_only or not bridge.can_share(binding["project"], scope)):
                continue
            try:
                lab = lab_at(bridge.project_labs(scope)[0], self.directory)
            except ValueError:
                continue
            # A pinned project cannot import a newer or unpinned peer view.
            if (lab and lab["automatic_research"] and lab["search_scope"] in (None, scope)
                    and (head is None or (archive_access(lab) and lab["search_head"] in (None, head)))
                    and self.active["search_head"] in (None, lab["search_head"])):
                self.targets[scope] = {"project": scope, "project_name": name,
                                       "lab": self.directory, "lab_name": lab["name"]}

    def load_snapshots(self):
        if self.loaded:
            return
        self.bridge.require_lab(self.directory)
        if self.head is not None:
            if not archive_access(self.active) or self.active["search_head"] not in (None, self.head):
                raise ValueError("The active project does not allow this archive snapshot.")
            latest = {"id": self.head}
        else:
            status = self.bridge.call(self.directory, "status", executable=self.active["nao"])["archive"]
            latest = status.get("full_snapshot") if archive_access(self.active) else None
        self.deadline = time.monotonic() + 6
        for scope, target in self.targets.items():
            pin = self.bridge.pinned_evidence(target)
            lab = self.bridge.configured_lab(target)
            if not pin and latest and archive_access(lab):
                pin = self._view(latest["id"], scope, lab["nao"] or self.bridge.nao)
            if pin:
                pin.deadline = self.deadline
                self.snapshots[scope] = pin
        self.loaded = True

    def snapshot(self, target):
        if "citation_pin" in target:
            return target["citation_pin"]
        return self.snapshots.get(target["project"]) or self.bridge.pinned_evidence(target)

    def _view(self, head, scope, executable):
        # Never share a read across inventories, scopes, CLI pins or requests.
        key = head, scope, executable
        if key not in self.views:
            pin = PinnedEvidence(self.bridge, self.directory, key)
            pin.deadline = self.deadline
            self.views[key] = pin
        return self.views[key]

    def definition_view(self, target, pin=None):
        """A definition lives in a separate Protocol scope. Never broaden a scoped reader's grant."""
        pin = pin or self.snapshot(target)
        if not pin or not archive_access(self.active) or not archive_access(self.bridge.configured_lab(target)):
            return None
        scope = self.bridge.capabilities(pin.lab, pin.executable).get("science", {}).get("scope")
        if isinstance(scope, str) and scope:
            return self._view(pin.head, scope, pin.executable)

    def study_pins(self, db, target, record=None, topics=()):
        """A project pin or explicit historical lookup excludes other study inventories."""
        lab = self.bridge.configured_lab(target)
        if (self.head is not None or not archive_access(self.active) or not archive_access(lab)
                or lab["search_head"] or self.active["search_head"]):
            return
        query = ("SELECT e.evidence_head FROM entry e JOIN binding b USING(session) "
                 "WHERE b.project=? AND b.lab=? AND e.event GLOB 'protocol:study:*' "
                 "AND e.evidence_head IS NOT NULL AND e.record IS NOT NULL ")
        args = [target["project"], self.directory]
        if record:
            query += "AND e.record=? "
            args.append(record)
        else:
            query += "AND json_extract(e.document,'$.kind')='profile' "
        # A receipt ID or title can identify which snapshots to ask Protocol about first.
        # Never return a match from this hint. The authorized snapshot supplies every hit.
        priority = ""
        if topics and not record:
            priority = ("MAX(e.record IN (SELECT value FROM json_each(?))) DESC, "
                        "MAX(json_extract(e.document,'$.subject') IN (SELECT value FROM json_each(?))) DESC, ")
            args.extend([json.dumps(topics)] * 2)
        query += "GROUP BY e.evidence_head ORDER BY " + priority + "MAX(e.rowid) DESC LIMIT 9"
        for row in db.execute(query, args):
            yield self._view(row[0], target["project"], lab["nao"] or self.bridge.nao)

    def inventories(self, db, target, record):
        """Try the approved inventory first, then any authorized study receipts."""
        current = self.snapshot(target)
        if current:
            yield current
        for pin in self.study_pins(db, target, record):
            if pin is not current:
                yield pin

    def notice_filter(self, db):
        if self.project_only:
            return lambda pin, record: (pin.scope == self.project or
                                        self.put_receipt(db, self.targets[self.project], record))

    def input_pins(self, db, records):
        """Only include peer projects that submitted one of the actual dependencies."""
        if not records or not self.targets or not archive_access(self.active):
            return
        self.load_snapshots()
        scopes = {self.project}
        if not self.project_only:
            scopes.update(row[0] for row in db.execute(
                "SELECT DISTINCT b.project FROM binding b JOIN entry e USING(session) WHERE b.lab=? "
                "AND e.event GLOB 'protocol:*' AND json_extract(e.document,'$.fields.operation')='put' "
                "AND e.record IN (SELECT value FROM json_each(?))",
                (self.directory, json.dumps(sorted(records)))))
        for scope in sorted(scopes.intersection(self.snapshots)):
            target = self.targets[scope]
            if archive_access(self.bridge.configured_lab(target)):
                yield target, self.snapshot(target)

    def input_review(self, db, records):
        """A study is selected. Its inputs may have other notices at a participating project's tip."""
        try:
            pins = [view for target, pin in self.input_pins(db, records) for view in (pin, self.definition_view(target))]
            return notice_review(pins, records, visible=self.notice_filter(db))
        except DeliveryError:
            return {"state": "incomplete", "notices": [], "limited_coverage": True, "advisory": True}

    def cited_assessment(self, db, target, identifier):
        pin = self.snapshot(target)
        if not pin:
            return
        report = pin.cited_assessment(identifier)
        if report and not report.get("report_unavailable"):
            inputs = {edge["target"] for edge in pin.document(identifier)["inputs"] if edge["role"] == "dependency"}
            review = self.input_review(db, inputs | {identifier})
            if review:
                report["review"] = review
        return report

    @staticmethod
    def put_receipt(db, target, record=None):
        # A profile's author-chosen domain says nothing about which project submitted it.
        query = ("SELECT 1 FROM entry e JOIN binding b USING(session) WHERE b.project=? AND b.lab=? "
                 "AND e.event GLOB 'protocol:*' AND e.record IS NOT NULL "
                 "AND json_extract(e.document,'$.fields.operation')='put' ")
        args = [target["project"], target["lab"]]
        if record:
            query += "AND e.record=? "
            args.append(record)
        return db.execute(query + "LIMIT 1", args).fetchone() is not None

    def receipt(self, db, identifier):
        # Detect a local receipt before considering a native inventory. A
        # hidden receipt must never fall through to a broader search.
        return db.execute(
            "SELECT b.project,e.event,e.document FROM entry e JOIN binding b USING(session) "
            "WHERE e.record=? AND b.lab=? AND json_extract(e.document,'$.scope')=b.project AND "
            + RESEARCH_ENTRY.format(row="e") + " LIMIT 1", (identifier, self.directory)).fetchone()

    def receipt_target(self, row, identifier):
        target = self.targets.get(row["project"])
        if target:
            if self.head:
                self.load_snapshots()
            pin = self.snapshot(target) if self.head else self.bridge.pinned_evidence(target)
            if not pin or pin.document(identifier):
                return target

    def visible(self, db, identifier):
        row = self.receipt(db, identifier)
        if row and not row["event"].startswith("protocol:"):
            target = self.receipt_target(row, identifier)
            if target:
                return target, wire_json.loads(row["document"])

    def study_assessment(self, db, identifier):
        """Native assessments have a study receipt, never a document submission."""
        return db.execute(
            "SELECT 1 FROM entry e JOIN binding b USING(session) WHERE b.project=? AND b.lab=? "
            "AND e.event GLOB 'protocol:study:*' AND e.record=? AND e.evidence_head IS NOT NULL "
            "AND json_extract(e.document,'$.kind')='assessment' LIMIT 1",
            (self.project, self.directory, identifier)).fetchone() is not None

    def reference(self, db, identifier):
        """Resolve a citation from confirmed research or an authorized Protocol inventory."""
        if not self.targets:
            return None
        row = self.receipt(db, identifier)
        if row:
            return self.receipt_target(row, identifier)
        self.load_snapshots()
        for scope, pin in self.snapshots.items():
            if pin.document(identifier):
                return self.targets[scope]
        for target in self.targets.values():
            pins = list(self.study_pins(db, target, identifier))
            for pin in pins:
                if pin.document(identifier):
                    return {**target, "citation_pin": pin}
            if self.put_receipt(db, target, identifier):
                for pin in (self.snapshot(target), *pins):
                    view = self.definition_view(target, pin)
                    doc = view.document(identifier) if view else None
                    if doc and doc["kind"] == "profile" and isinstance(doc["fields"].get("definition"), dict):
                        return {**target, "citation_pin": view}
