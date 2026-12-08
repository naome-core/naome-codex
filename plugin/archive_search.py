"""Search a scoped native inventory or confirmed Codex research receipts."""

import json
import os
import re
import signal
import subprocess
import time
from concurrent.futures import Future, TimeoutError as ResponseTimeout
from heapq import nlargest
from operator import itemgetter
from pathlib import Path
from threading import Thread

from agent_view import finding_view
from bridge import Bridge, encode
from evidence import ID
from journal import CONFIRMED_RESEARCH
from journal_search import candidate_query, fold_text, indexed_rows
from protocol_cli import DeliveryError, UnsupportedArchiveLayout, archive_command, unsupported_archive, wrong_cli
from research_card import summary_preview

MODES = ("auto", "lexical", "semantic", "hybrid")
RECEIPT_SOURCE = "codex_archive_receipts"
QUERY_LIMIT = 1200
MAX_HITS = 10
TIMEOUT = 25
INDEX_BUDGET = 32
VECTOR_BUDGET = 5000
RESPONSE_LIMIT = 128 * 1024
COVERAGE = ("index_complete", "semantic_index_complete", "limited_coverage", "vector_budget_exhausted", "query_limited")
WORD = re.compile(r"\w+")
# Protocol 0.1.11 puts these model failures in the generic command_failed envelope.
MODEL_ERRORS = {
    "locate local EmbeddingGemma 2 weights",
    "expected a local EmbeddingGemma 2 model directory",
    "start the local EmbeddingGemma 2 Python worker",
    "EmbeddingGemma 2 worker",
    "EmbeddingGemma 2 worker closed or exceeded its response budget",
    "EmbeddingGemma 2 worker timed out or closed",
    "invalid EmbeddingGemma 2 worker response",
    "missing EmbeddingGemma 2 fingerprint",
    "invalid EmbeddingGemma 2 fingerprint",
    "unexpected EmbeddingGemma 2 dimensions",
    "this build lacks the semantic-search Cargo feature",
}


class SearchModelUnavailable(DeliveryError):
    def __init__(self):
        super().__init__("The local NAOME search model or its Python runtime is unavailable.")


def missing_search_session(executable, directory):
    try:
        probe = subprocess.run(
            archive_command(executable, directory, "search-session", "--help"),
            cwd=directory, capture_output=True, timeout=1,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return probe.returncode != 0 and any(
        message in probe.stderr for message in (b"unrecognized subcommand 'search-session'", b"unexpected argument '--db'")
    )


def exchange(process, request, deadline):
    # Windows select() accepts sockets only. Bound both pipe writes and reads on every platform.
    result = Future()

    def communicate():
        try:
            if process.stdin.write(request) != len(request):
                raise OSError("Incomplete native search request.")
            raw = bytearray()
            while not raw.endswith(b"\n"):
                chunk = os.read(process.stdout.fileno(), min(8192, RESPONSE_LIMIT + 1 - len(raw)))
                if not chunk or len(raw) + len(chunk) > RESPONSE_LIMIT:
                    raise ValueError("Invalid native search response length.")
                raw.extend(chunk)
            result.set_result(raw)
        except (ValueError, OSError) as error:
            result.set_exception(error)

    Thread(target=communicate, daemon=True).start()
    try:
        return result.result(timeout=max(0, deadline - time.monotonic()))
    except ResponseTimeout as error:
        raise TimeoutError from error


class SearchSession:
    """Keep at most one native worker for the currently searched destination."""

    def __init__(self):
        self.process = None
        self.destination = None

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.close()

    def close(self):
        if self.process is None:
            return
        process, self.process = self.process, None
        self.destination = None
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            try:
                if os.name == "nt":
                    # The optional model worker is a descendant of the native search process.
                    taskkill = Path(os.environ["SystemRoot"]) / "System32/taskkill.exe"
                    try:
                        subprocess.run([taskkill, "/PID", str(process.pid), "/T", "/F"], timeout=3,
                                       capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
                    finally:
                        if process.poll() is None:
                            process.kill()
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
            process.wait()
        finally:
            process.stdout.close()

    def connect(self, executable, binding, model, python):
        destination = (executable, binding["project"], binding["lab"], model, python)
        if self.process is not None and self.destination == destination and self.process.poll() is None:
            return
        self.close()
        env = dict(os.environ)
        for name, value in (("NAOME_SEARCH_MODEL", model), ("NAOME_SEARCH_PYTHON", python)):
            env.pop(name, None)
            if value:
                env[name] = value
        try:
            # A plugin reinstall can remove the server's original working directory.
            self.process = subprocess.Popen(
                archive_command(executable, binding["lab"], "search-session"),
                cwd=binding["lab"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                bufsize=0, start_new_session=os.name != "nt", env=env,
            )
        except OSError as error:
            raise DeliveryError("The local NAOME search executable is unavailable.") from error
        self.destination = destination

    def find(self, head, scope, query, mode, limit, deadline, *, prepare=False):
        request = encode({"op": "find", "head": head, "scope": scope, "query": query,
                          "mode": mode, "limit": limit, "index_budget": INDEX_BUDGET,
                          "vector_budget": VECTOR_BUDGET, "prepare": prepare}).encode() + b"\n"
        try:
            if time.monotonic() >= deadline:
                raise TimeoutError
            response = json.loads(exchange(self.process, request, deadline))
            if not isinstance(response, dict):
                raise ValueError("Invalid native search response.")
            if unsupported_archive(response):
                raise UnsupportedArchiveLayout()
            message = response.get("error")
            if isinstance(message, str):
                if (mode != "lexical" and response.get("code") == "command_failed"
                        and message.partition(":")[0] in MODEL_ERRORS):
                    raise SearchModelUnavailable()
                raise DeliveryError("NAOME could not search the approved snapshot with the selected local runtime.")
            report = response["ok"]
            if (not isinstance(report, dict) or report.get("head") != head
                    or not isinstance(report.get("hits"), list) or len(report["hits"]) > limit):
                raise ValueError("Unexpected native search report.")
            if report.get("mode") == "exact_id":
                if (not ID.fullmatch(query) or len(report["hits"]) > 1
                        or any(not isinstance(hit, dict) or hit.get("id") != query or hit.get("exact_id") is not True
                               for hit in report["hits"])):
                    raise ValueError("Unexpected exact ID search result.")
            elif report.get("mode") != mode or any(key not in report for key in COVERAGE):
                raise ValueError("Unexpected native ranking report.")
            return report
        except TimeoutError as error:
            self.close()
            raise DeliveryError("The local NAOME search timed out.") from error
        except (OSError, ValueError, KeyError) as error:
            executable, _, directory, *_ = self.destination
            self.close()
            if missing_search_session(executable, directory):
                raise DeliveryError(wrong_cli(executable)) from error
            raise DeliveryError("The local NAOME search session did not return a valid result.") from error


def search_runtime(bridge):
    runtime = bridge.config.get("search", {})
    if not isinstance(runtime, dict):
        raise ValueError("Configure the local search runtime as an object.")
    model, python = runtime.get("model"), runtime.get("python")
    if any(value is not None and (not isinstance(value, str) or not Path(value).is_absolute())
           for value in (model, python)):
        raise ValueError("Search model and Python paths must be absolute.")
    return model, python


def matches_scope(hit, scope):
    return (isinstance(hit, dict) and hit.get("scope") == scope
            and isinstance(hit.get("id"), str) and ID.fullmatch(hit["id"]))


def ranked_receipts(rows, phrase, terms):
    term = next(iter(terms)) if len(terms) == 1 else None
    whole_word = re.compile(rf"\b{re.escape(term)}\b").search if term is not None else None
    for row in rows:
        title, summary = fold_text(row["subject"]), fold_text(row["summary"] or "")
        phrase_match = 2 if phrase in title else int(phrase in summary)
        if whole_word is not None:
            title_count = int(term in title and whole_word(title) is not None)
            matched_terms = title_count or int(term in summary and whole_word(summary) is not None)
        elif terms:
            title_terms = terms.intersection(WORD.findall(title))
            summary_terms = terms.intersection(WORD.findall(summary))
            title_count, matched_terms = len(title_terms), len(title_terms | summary_terms)
        else:
            title_count = matched_terms = 0
        if matched_terms or phrase_match:
            rank = (matched_terms, phrase_match, title_count, row["captured_at"], row["receipt_order"])
            yield rank, row


def receipt_hits(bridge, binding, query, exact, limit):
    select = (
        "SELECT e.record, e.captured_at, json_extract(e.document,'$.kind') AS kind, "
        "json_extract(e.document,'$.subject') AS subject, json_extract(e.document,'$.fields.summary') AS summary, e.document"
    )
    params = (binding["project"], binding["lab"])
    with bridge.open() as db:
        if exact:
            matches = db.execute(select + CONFIRMED_RESEARCH + " AND e.record=? LIMIT 1", (*params, query)).fetchall()
        else:
            phrase = fold_text(query)
            terms = set(WORD.findall(phrase))
            match = candidate_query(phrase, terms)
            # The maximum rowid supplies the latest receipt when multiple chats acknowledged one ID.
            select += ", MAX(e.rowid) AS receipt_order"
            rows = indexed_rows(db, params, select, match) if match is not None else None
            if rows is None:
                rows = db.execute(select + CONFIRMED_RESEARCH + " GROUP BY e.record", params)
            matches = [row for _, row in nlargest(limit, ranked_receipts(rows, phrase, terms), key=itemgetter(0))]
    hits = [{"record_id": row["record"], "kind": row["kind"], "subject": row["subject"],
             "snippet": summary_preview(row["summary"] or ""), "exact_id": exact} for row in matches]
    return hits, json.loads(matches[0]["document"]) if matches else None


def search_research(bridge, binding, arguments, session, *, for_card=False, include_links=True, compact=False):
    query, mode, limit = arguments.get("query"), arguments.get("mode", "auto"), arguments.get("limit", 5)
    source = arguments.get("source")
    if not (arguments.keys() <= {"binding_token", "query", "mode", "limit", "project", "lab", "source"}
            and isinstance(query, str) and 0 < len(query.strip()) <= QUERY_LIMIT and "\0" not in query
            and ("source" not in arguments or source == RECEIPT_SOURCE)
            and mode in MODES and type(limit) is int and 1 <= limit <= MAX_HITS):
        raise ValueError("Invalid research search arguments.")
    snapshot = bridge.configured_snapshot(binding)
    head, scope, executable = snapshot
    bridge.require_lab(binding["lab"])
    query = query.strip()
    exact = ID.fullmatch(query) is not None
    if head is None or source == RECEIPT_SOURCE:
        # Journal receipts belong only to the project scope they were written under.
        hits, best = receipt_hits(bridge, binding, query, exact, limit) if scope == binding["project"] else ([], None)
        if compact and best:
            hits[0]["finding_view"] = finding_view(best["kind"], best["fields"], best["inputs"])
        selected = recheck_read(binding, arguments, session, snapshot)
        return {"project": selected["project_name"], "lab": selected["lab_name"], "scope": scope,
                "source": RECEIPT_SOURCE, "mode": "lexical", "hits": hits,
                "coverage": "limited", "limited_coverage": True}

    model, python = search_runtime(bridge)
    automatic = mode == "auto"
    if exact:
        mode = "lexical"
    elif automatic:
        mode = "hybrid" if model else "lexical"
    if mode != "lexical" and not model:
        raise DeliveryError("Configure a local search.model to run semantic or hybrid search.")

    fallback = mode != "lexical" and (
        not Path(model).is_dir() or (python is not None and not Path(python).is_file())
    )
    if fallback:
        if not automatic:
            raise SearchModelUnavailable()
        mode = "lexical"
    deadline = time.monotonic() + TIMEOUT
    session.connect(executable, binding, model, python)
    try:
        report = session.find(head, scope, query, mode, limit, deadline, prepare=mode != "lexical")
    except SearchModelUnavailable:
        if not automatic:
            raise
        mode, fallback = "lexical", True
        report = session.find(head, scope, query, mode, limit, deadline)

    candidates = [hit for hit in report["hits"] if matches_scope(hit, scope)]
    card_record = (for_card and exact and len(candidates) == 1
                   and candidates[0]["id"] == query and candidates[0].get("exact_id") is True)
    links_scoped = report.get("links_scope") == scope
    verified = {hit["id"]: True for hit in candidates}
    hits = []
    for hit in candidates:
        links = []
        # An exact card reads the full record and verifies its links through the same snapshot.
        candidate_links = hit.get("links") if include_links and not card_record else None
        for link in candidate_links[:8] if isinstance(candidate_links, list) else ():
            if not isinstance(link, dict) or not isinstance(link.get("role"), str):
                continue
            target = link.get("target")
            if not isinstance(target, str) or not ID.fullmatch(target):
                continue
            # Older pinned Protocol binaries omit links_scope and need an exact scope check.
            if not links_scoped and target not in verified:
                lookup = session.find(head, scope, target, "lexical", 1, deadline)
                verified[target] = any(
                    matches_scope(match, scope) and match["id"] == target and match.get("exact_id") is True
                    for match in lookup["hits"]
                )
            if links_scoped or verified[target]:
                links.append({"role": link["role"], "target": target})
        hits.append({"record_id": hit["id"], "links": links, **{
            key: hit[key] for key in ("kind", "subject", "snippet", "location", "exact_id",
                                      "lexical_rank", "semantic_rank", "semantic_similarity") if key in hit
        }})

    if compact and hits and hits[0]["kind"] in {"occurrence", "derivation"}:
        best = bridge.pinned_evidence(binding).document(hits[0]["record_id"])
        if best:
            hits[0]["finding_view"] = finding_view(best["kind"], best["fields"], best["inputs"])
    selected = recheck_read(binding, arguments, session, snapshot)
    coverage = "complete"
    if not exact and (report["index_complete"] is False
                      or (mode != "lexical" and report["semantic_index_complete"] is False)):
        coverage = "index_incomplete"
    elif any(report.get(key) is True for key in ("limited_coverage", "vector_budget_exhausted", "query_limited")):
        coverage = "limited"
    return {"project": selected["project_name"], "lab": selected["lab_name"], "head": head, "scope": scope,
            "mode": report["mode"], "hits": hits, "coverage": coverage,
            **({"fallback_reason": "model_unavailable"} if fallback else {}),
            **{key: report[key] for key in COVERAGE if key in report}}


JOURNAL_ONLY = object()


def recheck_evidence(bridge, binding, arguments, session):
    key = (binding["project"], binding["lab"])
    if key not in bridge.pinned_by_destination:
        return recheck_read(binding, arguments, session)
    pinned = bridge.pinned_by_destination[key]
    expected = (pinned.head, pinned.scope, pinned.executable) if pinned else JOURNAL_ONLY
    return recheck_read(binding, arguments, session, expected)


def recheck_read(binding, arguments, session, snapshot=None):
    current = Bridge()
    authorized = current.authorized(arguments["binding_token"])
    try:
        selected = current.read_destination(authorized, arguments) if authorized else None
    except ValueError:
        selected = None
    if not selected or (selected["project"], selected["lab"]) != (binding["project"], binding["lab"]):
        session.close()
        raise DeliveryError("Research search authorization changed while the query was running.")
    if snapshot is None or (snapshot is JOURNAL_ONLY and current.configured_lab(selected)["search_head"] is None):
        return selected
    try:
        current_snapshot = current.configured_snapshot(selected)
    except (DeliveryError, ValueError):
        current_snapshot = None
    if current_snapshot != snapshot:
        session.close()
        raise DeliveryError("The approved search snapshot, scope or executable changed while the query was running.")
    return selected
