"""Resolve the current question and plan for agent-selected research inputs."""

from evidence import question_targets


def route_state(db, session):
    row = db.execute("SELECT c.active_turn,t.destination,t.token FROM conversation c LEFT JOIN turn_route t "
                     "ON t.session=c.session AND t.turn=c.active_turn WHERE c.session=?", (session,)).fetchone()
    return tuple(row) if row else None


def check_route(db, binding):
    if "read_context" in binding:
        if route_state(db, binding["codex_session"]) != binding["read_context"]["route"]:
            raise ValueError("The lab or active turn changed. Retry from the current turn.")
        return
    row = db.execute("SELECT t.destination,c.active_turn FROM turn_route t JOIN conversation c USING(session) "
                     "WHERE t.session=? AND t.turn=?", (binding["codex_session"], binding["turn"])).fetchone()
    if not row or row["destination"] != binding["session"] or row["active_turn"] != binding["turn"]:
        raise ValueError("The lab or active turn changed. Use the selected lab for this turn.")


def parent_row(db, session, reference):
    # Local references are journal offsets. Resumed records from elsewhere are already confirmed IDs.
    if isinstance(reference, str):
        return {"offset": None, "record": reference}
    row = db.execute("SELECT offset,record FROM entry WHERE session=? AND offset=?", (session, reference)).fetchone()
    if row is None:
        raise ValueError("A saved research context refers to a missing journal entry.")
    return row


def split_parents(parents):
    """Confirmed inputs enter the document now. The journal binds the rest on delivery."""
    edges, pending = [], []
    for role, parent in parents:
        if parent["record"]:
            edges.append({"role": role, "target": parent["record"]})
        else:
            pending.append((role, parent["offset"]))
    return edges, pending


def parent_reference(parent):
    return parent["offset"] if parent["offset"] is not None else parent["record"]


def event_context(db, binding, category, inputs):
    if category in {"question", "correction"} or any(edge["role"] in ("question", "plan") for edge in inputs):
        return []
    session, turn = binding["session"], binding["turn"]
    resume = db.execute("SELECT * FROM resumed_study WHERE session=? AND turn=?", (session, turn)).fetchone()
    after = resume["after_offset"] if resume else -1
    select = ("SELECT offset,record FROM entry WHERE session=? AND event GLOB 'research:*' "
              "AND event NOT GLOB 'research:finding:*' AND json_extract(document,'$.fields.codex_turn')=? AND offset>? ")
    question = db.execute(select + "AND json_extract(document,'$.kind')='question' ORDER BY offset DESC LIMIT 1",
                          (session, turn, after)).fetchone()
    if question:
        plan, after = None, question["offset"]
    elif resume:
        question, plan = parent_row(db, session, resume["question"]), resume["plan"]
    else:
        return []
    context = [("question", question)]
    if category == "method":
        return context
    # Local questions may still be queued. A resumed question from another chat is already confirmed.
    method = db.execute(select + """AND json_extract(document,'$.kind')='plan' AND (
        EXISTS (SELECT 1 FROM pending_context p WHERE p.session=entry.session AND p.child=entry.offset
                AND p.role='question' AND p.parent=?) OR EXISTS (
            SELECT 1 FROM json_each(entry.document,'$.inputs') i
            WHERE json_extract(i.value,'$.target')=? AND json_extract(i.value,'$.role')='question'))
        ORDER BY offset DESC LIMIT 1""", (session, turn, after, question["offset"], question["record"])).fetchone()
    if method or plan is not None:
        context.append(("plan", method or parent_row(db, session, plan)))
    return context


def resume_study(bridge, binding, question, plan, documents):
    if any(not documents.get(ref) or documents[ref]["kind"] != role
           for role, ref in (("question", question), ("plan", plan)) if ref):
        raise ValueError("Choose confirmed research from the selected project and lab.")
    if plan and question_targets(documents[plan]) != {question}:
        raise ValueError("The selected plan belongs to a different question.")
    with bridge.open() as db:
        db.execute("BEGIN IMMEDIATE")
        check_route(db, binding)
        session, turn = binding["session"], binding["turn"]

        def reference(record):
            # Preserve the identity of same-chat retries. An offset in another
            # journal must never be treated as one of this chat's offsets.
            row = db.execute("SELECT offset FROM entry WHERE session=? AND record=? AND event GLOB 'research:*'",
                             (session, record)).fetchone()
            return row["offset"] if row else record

        after = db.execute("SELECT COALESCE(MAX(offset),-1) FROM entry WHERE session=?", (session,)).fetchone()[0]
        db.execute("INSERT OR REPLACE INTO resumed_study VALUES (?,?,?,?,?)",
                   (session, turn, reference(question), reference(plan) if plan else None, after))
