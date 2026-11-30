"""Search one approved lab inventory through the native NAOME process."""

import json
import os
import signal
import subprocess
import time
from concurrent.futures import Future, TimeoutError as ResponseTimeout
from threading import Thread
from pathlib import Path

from bridge import Bridge, DeliveryError, ID, UnsupportedArchiveLayout, archive_command, encode, wrong_cli

MODES = ("auto", "lexical", "semantic", "hybrid")
QUERY_LIMIT = 1200
MAX_HITS = 10
TIMEOUT = 25
INDEX_BUDGET = 32
VECTOR_BUDGET = 5000
RESPONSE_LIMIT = 128 * 1024
COVERAGE = ("index_complete", "semantic_index_complete", "limited_coverage", "vector_budget_exhausted", "query_limited")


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
            if response.get("error") == "unsupported archive layout":
                raise UnsupportedArchiveLayout()
            if isinstance(response.get("error"), str):
                raise DeliveryError("NAOME could not search the approved snapshot with the selected local runtime.")
            report = response["ok"]
            if (not isinstance(report, dict) or report.get("head") != head or report.get("mode") != mode
                    or not isinstance(report.get("hits"), list) or len(report["hits"]) > limit
                    or any(key not in report for key in COVERAGE)):
                raise ValueError("Unexpected native search report.")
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


def approved_snapshot(bridge, binding):
    lab = bridge.configured_lab(binding)
    head = lab["search_head"] if lab else None
    if not isinstance(head, str) or not ID.fullmatch(head):
        raise DeliveryError("The selected lab has no approved search snapshot. Configure its search_head.")
    scope = lab["search_scope"]
    if scope is None:
        scope = binding["project"]
    elif not isinstance(scope, str) or not scope.strip() or "\0" in scope:
        raise ValueError("The selected lab's search_scope must be a nonempty Protocol scope string.")
    return head, scope, lab["nao"] or bridge.nao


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


def search_research(bridge, binding, arguments, session):
    query, mode, limit = arguments.get("query"), arguments.get("mode", "auto"), arguments.get("limit", 5)
    if not (arguments.keys() <= {"binding_token", "query", "mode", "limit", "project", "lab"}
            and isinstance(query, str) and 0 < len(query.strip()) <= QUERY_LIMIT and "\0" not in query
            and mode in MODES and type(limit) is int and 1 <= limit <= MAX_HITS):
        raise ValueError("Invalid research search arguments.")
    head, scope, executable = approved_snapshot(bridge, binding)
    bridge.require_lab(binding["lab"])
    model, python = search_runtime(bridge)
    query = query.strip()
    exact = ID.fullmatch(query) is not None
    if exact:
        mode = "lexical"
    elif mode == "auto":
        mode = "hybrid" if model else "lexical"
    if mode != "lexical" and not model:
        raise DeliveryError("Configure a local search.model to run semantic or hybrid search.")
    deadline = time.monotonic() + TIMEOUT
    session.connect(executable, binding, model, python)
    report = session.find(head, scope, query, mode, limit, deadline, prepare=mode != "lexical")

    candidates = [hit for hit in report["hits"] if matches_scope(hit, scope)]
    verified = {hit["id"]: True for hit in candidates}
    hits = []
    for hit in candidates:
        links = []
        candidate_links = hit.get("links")
        for link in candidate_links[:8] if isinstance(candidate_links, list) else ():
            if not isinstance(link, dict) or not isinstance(link.get("role"), str):
                continue
            target = link.get("target")
            if not isinstance(target, str) or not ID.fullmatch(target):
                continue
            if target not in verified:
                lookup = session.find(head, scope, target, "lexical", 1, deadline)
                verified[target] = any(
                    matches_scope(match, scope) and match["id"] == target and match.get("exact_id") is True
                    for match in lookup["hits"]
                )
            if verified[target]:
                links.append({"role": link["role"], "target": target})
        hits.append({"record_id": hit["id"], "links": links, **{
            key: hit[key] for key in ("kind", "subject", "snippet", "location", "exact_id",
                                      "lexical_rank", "semantic_rank", "semantic_similarity") if key in hit
        }})

    selected = recheck_read(binding, arguments, session, (head, scope, executable))
    coverage = "complete"
    if not exact and (report["index_complete"] is False
                      or (mode != "lexical" and report["semantic_index_complete"] is False)):
        coverage = "index_incomplete"
    elif any(report[key] is True for key in ("limited_coverage", "vector_budget_exhausted", "query_limited")):
        coverage = "limited"
    return {"project": selected["project_name"], "lab": selected["lab_name"], "head": head, "scope": scope,
            "mode": mode, "hits": hits, "coverage": coverage,
            **{key: report[key] for key in COVERAGE}}


JOURNAL_ONLY = object()


def recheck_review(bridge, binding, arguments, session):
    key = (binding["project"], binding["lab"])
    if key not in bridge.review_snapshots:
        return recheck_read(binding, arguments, session)
    pinned = bridge.review_snapshots[key]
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
        current_snapshot = approved_snapshot(current, selected)
    except (DeliveryError, ValueError):
        current_snapshot = None
    if current_snapshot != snapshot:
        session.close()
        raise DeliveryError("The approved search snapshot, scope or executable changed while the query was running.")
    return selected
