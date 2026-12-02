"""Resolve research context at explicit resumption and at tool invocation time."""

import json

from evidence import ID


def check_route(db, binding, *, active):
    row = db.execute("SELECT t.destination,c.active_turn FROM turn_route t JOIN conversation c USING(session) "
                     "WHERE t.session=? AND t.turn=?", (binding["codex_session"], binding["turn"])).fetchone()
    if not row or row["destination"] != binding["session"] or (active and row["active_turn"] != binding["turn"]):
        raise ValueError("The lab or active turn changed. Use the selected lab for this turn.")


def parent_row(db, session, reference):
    # Local references are journal offsets. Cross-chat questions are already confirmed record IDs.
    if isinstance(reference, str):
        return {"offset": None, "record": reference}
    row = db.execute("SELECT offset,record FROM entry WHERE session=? AND offset=?", (session, reference)).fetchone()
    if row is None:
        raise ValueError("A saved research context refers to a missing journal entry.")
    return row


def parent_reference(parent):
    return parent["offset"] if parent["offset"] is not None else parent["record"]


def context_rows(db, session, question, plan):
    return [(role, parent_row(db, session, ref)) for role, ref in (("question", question), ("plan", plan))
            if ref is not None]


def current_context(db, binding):
    session, turn = binding["session"], binding["turn"]
    resume = db.execute("SELECT * FROM resumed_study WHERE session=? AND turn=?", (session, turn)).fetchone()
    after = resume["after_offset"] if resume else -1
    select = ("SELECT offset,record FROM entry WHERE session=? AND event GLOB 'research:*' "
              "AND json_extract(document,'$.fields.codex_turn')=? AND offset>? ")
    question = db.execute(select + "AND json_extract(document,'$.kind')='question' ORDER BY offset DESC LIMIT 1",
                          (session, turn, after)).fetchone()
    if question:
        q, plan, after = question["offset"], None, question["offset"]
    elif resume:
        q, plan = resume["question"], resume["plan"]
    else:
        return []
    parent = parent_row(db, session, q)
    # Local questions may still be queued. A resumed question from another chat is already confirmed.
    method = db.execute(select + """AND json_extract(document,'$.kind')='plan' AND (
        EXISTS (SELECT 1 FROM pending_context p WHERE p.session=entry.session AND p.child=entry.offset
                AND p.role='question' AND p.parent=?) OR EXISTS (
            SELECT 1 FROM json_each(entry.document,'$.inputs') i
            WHERE json_extract(i.value,'$.target')=? AND json_extract(i.value,'$.role')='question'))
        ORDER BY offset DESC LIMIT 1""", (session, turn, after, parent["offset"], parent["record"])).fetchone()
    if method:
        return [("question", parent), ("plan", method)]
    return [("question", parent)] + context_rows(db, session, None, plan)


def resume_study(bridge, binding, arguments):
    question, plan = arguments.get("question"), arguments.get("plan")
    if not binding["lab"] or set(arguments) - {"binding_token", "question", "plan"} or not (
        isinstance(question, str) and ID.fullmatch(question)
        and ("plan" not in arguments or isinstance(plan, str) and ID.fullmatch(plan))
    ):
        raise ValueError("Provide a confirmed question ID in the selected lab and optionally a plan ID from this chat.")
    with bridge.open() as db:
        db.execute("BEGIN IMMEDIATE")
        check_route(db, binding, active=True)
        session, turn = binding["session"], binding["turn"]

        def entry(record, kind):
            row = db.execute("SELECT offset,document FROM entry WHERE session=? AND record=? "
                             "AND json_extract(document,'$.kind')=?", (session, record, kind)).fetchone()
            if not row:
                raise ValueError(f"No confirmed {kind} with this ID in the selected chat and lab.")
            return row

        q = db.execute("SELECT e.session,e.offset FROM entry e JOIN binding b USING(session) "
                       "WHERE e.record=? AND b.project=? AND b.lab=? AND json_extract(e.document,'$.kind')='question' "
                       "ORDER BY (e.session=?) DESC LIMIT 1",
                       (question, binding["project"], binding["lab"], session)).fetchone()
        if not q:
            raise ValueError("No confirmed question with this ID in the selected project and lab.")
        m = entry(plan, "plan") if plan else None
        if m and {"role": "question", "target": question} not in json.loads(m["document"])["inputs"]:
            raise ValueError("The selected plan belongs to a different question.")
        after = db.execute("SELECT COALESCE(MAX(offset),-1) FROM entry WHERE session=?", (session,)).fetchone()[0]
        db.execute("INSERT OR REPLACE INTO resumed_study VALUES (?,?,?,?,?)",
                   (session, turn, q["offset"] if q["session"] == session else question,
                    m["offset"] if m else None, after))
    return {"question": question, **({"plan": plan} if plan else {})}


def begin_tool(bridge, binding, call_id, tool_name):
    with bridge.open() as db:
        db.execute("BEGIN IMMEDIATE")
        check_route(db, binding, active=True)
        if db.execute("SELECT 1 FROM entry WHERE session=? AND event=?",
                      (binding["session"], f"tool:{binding['turn']}:{call_id}")).fetchone():
            return
        context = {role: parent_reference(row) for role, row in current_context(db, binding)}
        db.execute("INSERT OR IGNORE INTO tool_start(session,turn,call_id,tool,question,plan) VALUES (?,?,?,?,?,?)",
                   (binding["session"], binding["turn"], call_id, tool_name, context.get("question"), context.get("plan")))


def event_context(db, binding, category, inputs, call_id, tool_name):
    if category in {"question", "correction"} or any(edge["role"] in ("question", "plan") for edge in inputs):
        return [], None
    if call_id:
        start = db.execute("SELECT * FROM tool_start WHERE session=? AND turn=? AND call_id=?",
                           (binding["session"], binding["turn"], call_id)).fetchone()
        if start:
            if start["tool"] != tool_name:
                raise ValueError("The completion tool differs from the original invocation.")
            return context_rows(db, binding["session"], start["question"], start["plan"]), "invocation"
        # A missing start can be inferred only while the turn has had a single study context.
        turn = (binding["session"], binding["turn"])
        changed = db.execute("""SELECT 1 FROM entry WHERE session=? AND event GLOB 'research:*'
            AND json_extract(document,'$.fields.codex_turn')=?
            AND json_extract(document,'$.kind') IN ('question','plan')
            GROUP BY json_extract(document,'$.kind') HAVING count(*)>1 LIMIT 1""", turn).fetchone()
        resumed = db.execute("SELECT 1 FROM resumed_study WHERE session=? AND turn=?", turn).fetchone()
        if changed or resumed:
            return [], "unobserved_start"
    rows = current_context(db, binding)
    return (rows[:1] if category == "method" else rows), ("completion" if call_id else None)
