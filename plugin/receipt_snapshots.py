"""Maintain selected Protocol snapshots for confirmed Codex receipts."""

import sqlite3
import time

from evidence import ID
from journal import CONFIRMED_RESEARCH, RECEIPT_ROOT
from protocol_capture import archive_access, check_configuration
from protocol_cli import DeliveryError
from study import check_route


# The byte allowance covers all transitive inputs, even for one root with many citations.
MAX_BYTES = 64 * 1024 * 1024
MAX_STEPS = 16384
MISSING = (" FROM binding b JOIN entry e USING(session) WHERE b.project=? AND e.record IS NOT NULL "
           "AND e.evidence_head IS NULL AND " + RECEIPT_ROOT)


def seal(bridge, lab, records, deadline, *, max_bytes=MAX_BYTES, max_steps=MAX_STEPS):
    """Keep the working tip and any approved inventory unchanged."""
    if not records or not all(isinstance(record, str) and ID.fullmatch(record) for record in records):
        raise DeliveryError("A receipt snapshot requires confirmed record IDs.")
    check_configuration(bridge)
    if time.monotonic() >= deadline:
        raise DeliveryError("No time remained to seal the evidence.")
    roots = [arg for record in records for arg in ("--root", record)]
    # The batch deadline controls when a snapshot may start. Once started, the
    # write uses the normal CLI timeout so a short batch remainder cannot cut it off.
    return bridge.call(lab["path"], "snapshot", "Codex evidence", *roots,
                       "--max-bytes", str(max_bytes), "--max-steps", str(max_steps),
                       executable=lab["nao"])


def group_receipts(bridge, db, binding, lab, deadline):
    """Bound CLI calls for topic discovery. Keep every individual recovery pin intact."""
    if not archive_access(lab):
        return
    try:
        rows = db.execute(
            "SELECT e.rowid,e.record" + CONFIRMED_RESEARCH +
            " AND e.evidence_head IS NOT NULL AND e.search_group IS NULL ORDER BY e.rowid DESC LIMIT 32",
            (binding["project"], binding["lab"])).fetchall()
        if len(rows) < 32:
            return
        head = seal(bridge, lab, list(dict.fromkeys(row[1] for row in rows)), deadline)
        with db:
            db.executemany("UPDATE entry SET search_group=? WHERE rowid=? AND record=? AND search_group IS NULL",
                           [(head, position, record) for position, record in rows])
    except (DeliveryError, OSError, sqlite3.Error):
        # Individual pins are authoritative and searchable without this optimization.
        pass


def eligible(lab, project):
    return lab is not None and lab["search_head"] is None and lab["search_scope"] in (None, project)


def pending(bridge, db, binding, *, findings_only=False):
    """A missing head on a confirmed root is durable, including in existing journals."""
    if not eligible(bridge.configured_lab(binding), binding["project"]):
        return 0
    finding = " AND e.event GLOB 'research:finding:*'" if findings_only else ""
    return db.execute("SELECT COUNT(*)" + MISSING + " AND b.lab=?" + finding,
                      (binding["project"], binding["lab"])).fetchone()[0]


def repair(bridge, db, binding, deadline, progress, *, findings_only=False, chat=False, limits=None):
    """Retry only the selected snapshot, never the deposit or payload upload."""
    if time.monotonic() >= deadline:
        return
    query = "SELECT b.project,b.lab,e.session,e.offset,e.record,e.event" + MISSING
    args = [binding["project"]]
    if chat:
        query += " AND b.session IN (SELECT destination FROM turn_route WHERE session=? UNION SELECT ?)"
        args.extend([binding["codex_session"], binding["codex_session"]])
    else:
        query += " AND b.lab=?"
        args.append(binding["lab"])
    if findings_only:
        query += " AND e.event GLOB 'research:finding:*'"
    # Vary the batch so a persistently failing root cannot block all later ones.
    for row in db.execute(query + " ORDER BY random() LIMIT 8", args).fetchall():
        if time.monotonic() >= deadline:
            break
        lab = bridge.configured_lab(row)
        if not eligible(lab, row["project"]):
            continue
        if not lab["automatic_research"] and (not chat or row["event"].startswith("research:finding:")):
            continue
        try:
            bridge.require_lab(row["lab"])
            bridge.capabilities(row["lab"], lab["nao"])
            check_route(db, binding)
            head = seal(bridge, lab, [row["record"]], deadline, **(limits or {}))
            check_configuration(bridge)
            bridge.require_lab(row["lab"])
            with db:
                updated = db.execute("UPDATE entry SET evidence_head=? WHERE session=? AND offset=? "
                                     "AND record=? AND evidence_head IS NULL",
                                     (head, row["session"], row["offset"], row["record"]))
            if updated.rowcount:
                group_receipts(bridge, db, row, lab, deadline)
        except (DeliveryError, OSError, sqlite3.Error) as error:
            progress.setdefault("snapshot_error", str(error))
