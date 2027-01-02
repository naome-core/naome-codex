"""Shared command paths and errors for the standalone Protocol CLI."""

import json
import re
from pathlib import Path

import wire_json
from evidence import ID

RELEASE = json.loads(Path(__file__).with_name("protocol-release.json").read_text())
PROTOCOL_VERSION = RELEASE["protocol_version"]
RUNTIME_QUERY = ("describe", "--capabilities")

# Expected effects apply to the pinned command contract, never to fields inside research data.
EFFECTS = {
    "custody append": "batch_admitted", "capture stream": "stream_appended",
    "recover stream": "file_published", "project": "projection_published",
    "init": "archive_ready", "snapshot": "snapshot_sealed", "join": "snapshot_sealed",
    "assess": "receipt_saved", "assess-session": "receipt_saved", "reassess": "receipt_saved",
    "merge": "merged", "index": "indexed",
    **dict.fromkeys(("put", "wire", "capture file", "blob", "science admit", "sign", "compare",
                     "propose", "science investigate"), "deposited"),
    **dict.fromkeys(("recover file", "show --output", "extract"), "file_published"),
}
PAGED = {"search", "history", "custody inventory"}
ACK_PREFIX = {"put": "1:0:", "capture file": "1:0:", "blob": "1:1:", "snapshot": "1:1:"}


class DeliveryError(Exception):
    pass


class ArchiveUnavailable(DeliveryError):
    """The configured lab or executable is offline. No evidence was read."""


class UnsupportedRuntime(DeliveryError):
    """The executable is present but does not implement the pinned release."""


class ProtocolError(DeliveryError):
    """Keep the CLI diagnostic separate from human-facing cards."""

    def __init__(self, failure):
        self.failure = failure
        super().__init__(f"NAOME Protocol declined the operation ({failure.get('code', 'command_failed')}).")


class UnsupportedArchiveLayout(DeliveryError):
    def __init__(self, *, source=False):
        if source:
            super().__init__("Unsupported source archive layout. Keep the original file intact. "
                             f"Select a source created with Protocol {PROTOCOL_VERSION}.")
            return
        super().__init__("Unsupported archive layout. Keep this archive and queue intact. Use a separate lab directory "
                         f"with a fresh Protocol {PROTOCOL_VERSION} evidence.nao.")


def label(value):
    if not isinstance(value, str) or not value.strip() or value.startswith("-") or "\0" in value:
        raise ValueError("Expected a nonempty name, not a command option.")
    return value


def valid_id(ref, prefix=""):
    return isinstance(ref, str) and ref.startswith(prefix) and ID.fullmatch(ref) is not None


def valid_ids(ids, prefix=""):
    return isinstance(ids, list) and all(valid_id(ref, prefix) for ref in ids) and len(ids) == len(set(ids))


def valid_record_page(ids, selector):
    """Check record identities and a direct selection. Protocol evaluates compound filters."""
    requested = selector.get("id") if isinstance(selector, dict) else None
    return valid_ids(ids, "1:0:") and (requested is None or not ids or ids == [requested])


def limited_page(page, args):
    """A continuation position never establishes coverage of earlier pages."""
    return bool("after" in args or page.get("after") or page["limited"] or page.get("stop"))


def search_page(call, head, query, after=None, *, selector, scan=False, require_index=False):
    """Run one native query. Protocol owns matching, pin resolution and cursor validation."""
    flags = ["--head", label(head)]
    if after is not None:
        flags.extend(["--after", label(after)])
    if scan:
        flags.append("--scan")
    if require_index:
        if scan or query.get("scan"):
            raise ValueError("Choose an indexed search or an explicit scan.")
        flags.append("--require-index")
    result = call("search", data=query, tail=flags)
    if ((ID.fullmatch(head) and result.get("head") != head) or result.get("since") != query.get("since")
            or not all(valid_id(result.get(k), "1:1:") for k in ("head", "query"))):
        raise DeliveryError("Protocol returned an unexpected search inventory.")
    hits = result.get("hits")
    candidates = ("filtered", "all_documents") if result.get("index") == "ready" else ("inventory",)
    if (type(result.get("limited")) is not bool or not isinstance(hits, list)
            or type(result.get("examined")) is not int or len(hits) > result["examined"]
            or "budget" in query and result["examined"] > query["budget"]
            or "limit" in query and len(hits) > query["limit"]
            or not isinstance(result.get("source"), str)
            or result.get("index") not in ("ready", "missing", "invalid", "bypassed")
            or result.get("candidates") not in candidates
            or (result["index"] == "bypassed") != bool(scan or query.get("scan"))
            or result.get("stop") not in (None, "page", "steps", "bytes")
            or require_index and result.get("index") != "ready"
            or after and result.get("after") == after
            or not all(isinstance(hit, dict) for hit in hits)
            or not valid_record_page([hit.get("id") for hit in hits], selector)):
        raise DeliveryError("Protocol returned an invalid search page. Check the inventory before retrying.")
    return result


def inventory_page(call, head, budget, *, after=(), predicate=None):
    """ID-ordered pages use Protocol's structural predicates and continuation."""
    args = ("search", "--head", head, "--inventory", str(budget), *after)
    page = call(*args, "--filter", data=predicate) if predicate is not None else call(*args)
    if page.get("head") != head:
        raise DeliveryError("Protocol returned another inventory.")
    if (type(page.get("limited")) is not bool or after and page.get("after") == after[-1]
            or type(page.get("examined")) is not int or not 0 <= page["examined"] <= int(budget)
            or not isinstance(page.get("source"), str) or not isinstance(page.get("ranking"), str)
            or not valid_record_page(page.get("ids"), predicate) or len(page["ids"]) > page["examined"]):
        raise DeliveryError("Protocol returned an invalid inventory page. Coverage is unknown.")
    page.setdefault("after", None)
    return page


def check_impact(args, trace, report, limits):
    """Check the CLI envelope against the exact read. Protocol alone classifies uses."""
    _, head, notice, *flags = args
    requested = dict(zip(flags[::2], flags[1::2]))
    if (not isinstance(trace, dict) or trace.get("snapshot") != head or trace.get("notice") != notice
            or not valid_id(head, "1:1:") or not valid_id(notice, "1:0:")
            or not valid_ids(trace.get("frontier"))
            or any(type(trace.get(k)) is not int or trace[k] < 0 for k in ("budget", "byte_limit", "bytes_read"))
            or not trace["bytes_read"] <= trace["byte_limit"] <= limits["max_bytes"]
            or trace["byte_limit"] != int(requested.get("--byte-limit", limits["default_bytes"]))
            or "--budget" in requested and trace["budget"] != int(requested["--budget"])
            or type(trace.get("policy_applied")) is not bool or type(trace.get("byte_limit_reached")) is not bool):
        raise DeliveryError("Protocol returned an inconsistent correction impact report.")
    gaps, suffix = trace["frontier"], trace.get("unscanned")
    policy, refused = trace["policy_applied"], trace["byte_limit_reached"]
    authority = trace.get("correction_authority")
    groups = [trace.get("by_kind"), trace.get("needs_reassessment", {}), trace.get("outside_scope", {})]
    if (any(not isinstance(group, dict) or not all(valid_ids(ids, "1:0:") for ids in group.values()) for group in groups)
            or suffix is not None and (not isinstance(suffix, dict) or not valid_id(suffix.get("next"), "1:0:")
                                       or suffix.get("after") is not None and not isinstance(suffix["after"], str))
            or policy and ("--policy" not in requested or suffix or refused)
            or not policy and "--policy" in requested and not (suffix or gaps)
            or authority is not None and (not policy or not valid_id(authority))
            or refused and (gaps != [notice] or suffix or any(groups))):
        raise DeliveryError("Protocol returned inconsistent correction coverage or policy use.")
    if refused:
        action = "check_limits" if trace["byte_limit"] == limits["max_bytes"] else "increase_byte_budget"
        expected = ("partial", action)
    elif suffix:
        expected = ("partial", "increase_budget")
    elif gaps:
        expected = ("partial", "inspect_frontier")
    elif trace.get("needs_reassessment"):
        expected = ("open", "reassess")
    else:
        expected = ("complete", "none")
    if (report["status"], report["next_action"]) != expected:
        raise DeliveryError("Protocol returned an inconsistent correction status.")


def response_data(value, command, reports=None):
    """Require a single ResultReport. Never interpret keys inside authored science as CLI control fields."""
    if not isinstance(value, dict) or not {"data", "effect", "next_action", "status"} <= value.keys():
        raise DeliveryError("Protocol returned an incomplete command report.")
    data = value["data"]
    report = {k: v for k, v in value.items() if k != "data"}
    status, action = report["status"], report["next_action"]
    if status not in ("complete", "partial", "open") or not isinstance(action, str) or not action:
        raise DeliveryError("Protocol returned an invalid completion status or next action.")
    if action == "continue_scan":
        resume = report.get("resume")
        if (status != "partial" or not isinstance(resume, dict) or resume.get("argument") != "--after"
                or not isinstance(resume.get("value"), str) or not resume["value"]):
            raise DeliveryError("Protocol returned a malformed continuation.")
    elif "resume" in report:
        raise DeliveryError("Protocol returned an unexpected continuation.")
    history_tips = command == "history" and isinstance(data, list) and all(
        isinstance(head, str) and ID.fullmatch(head) for head in data)
    if command in PAGED and not history_tips and (not isinstance(data, dict)
                             or data.get("after") != report.get("resume", {}).get("value")):
        raise DeliveryError("Protocol returned inconsistent page cursors.")
    if command in ("search", "custody inventory") and not data.get("after") and type(data.get("limited")) is bool:
        # A terminal page can still have a work stop, an access gap or an invalid optional index.
        if data.get("stop"):
            consistent = status == "partial" and action in ("increase_budget", "increase_byte_budget", "check_limits")
        elif data["limited"]:
            consistent = (status, action) == ("partial", "obtain_readable_input")
        elif data.get("index") == "invalid":
            consistent = (status, action) == ("open", "rebuild_search_index")
        else:
            consistent = (status, action) == ("complete", "none")
        if not consistent:
            raise DeliveryError("Protocol returned inconsistent page coverage.")
    if command in ("index", "custody verify"):
        if not isinstance(data, dict):
            raise DeliveryError("Protocol returned an invalid progress report.")
        if command == "index":
            continuation = None if data.get("complete") else "continue_index"
            limited = data.get("limited")
        else:
            continuation = "continue_verification" if data.get("after") else None
            limited = data.get("unavailable")
        follow = continuation or ("obtain_readable_input" if limited else None)
        if (status, action) != (("partial", follow) if follow else ("complete", "none")):
            raise DeliveryError("Protocol returned inconsistent progress.")
    # A missing input or a correction can leave an investigation open without a new event.
    expected = EFFECTS.get(command, "none")
    if command == "custody append --linear":
        # Only a confirmed native import replay may acknowledge a no-effect append.
        expected = "none" if isinstance(data, dict) and data.get("replayed") is True else "batch_admitted"
    if (command == "science investigate" and status == "open" and isinstance(data, dict)
            and data.get("state") in ("need_evidence", "reassess") and report["effect"] == "none"):
        expected = "none"
    if (report["effect"] != expected
            or command in {"describe", "put", "blob", "capture file", "snapshot", "science admit", "init",
                           "compare", "sign", "join", "show --output", "recover file", "verify",
                           "custody append", "custody append --linear", "capture stream", "wire"}
            and (status != "complete" or action != "none")):
        # A withdrawn blob can return an ID together with effect=none.
        # Never acknowledge it or clear the pending payload.
        raise ProtocolError({**report, "code": "unconfirmed_effect", "command": command})
    # A complete report for the wrong object cannot acknowledge a queued write.
    if command in ACK_PREFIX:
        ref = data
        if command == "blob":
            if not isinstance(data, dict) or data.get("availability") != "available":
                raise DeliveryError("Protocol did not confirm availability of the selected bytes.")
            ref = data.get("id")
        if not valid_id(ref, ACK_PREFIX[command]):
            raise DeliveryError(f"Protocol returned an invalid identifier for {command}. Check the write before retrying.")
    if reports is not None:
        reports.append({"command": command, **report})
    return data


def archive_file(lab):
    path = Path(lab) / "evidence.nao"
    for old in ("archive.sqlite", "evidence.sqlite"):
        if (Path(lab) / old).exists() or (Path(lab) / old).is_symlink():
            raise UnsupportedArchiveLayout()
    if path.is_symlink() or path.exists() and not path.is_file():
        raise DeliveryError("Use a regular evidence.nao file for this lab.")
    return path


def assessment_frames(output, expected, *, interrupted=None):
    """Keep the confirmed prefix of an interrupted JSON-lines session. Never replay a write."""
    frames = []
    saved = rejected = 0
    lines = output.split(b"\n")
    for line in lines[:-1]:
        if len(frames) == expected:
            interrupted = "unexpected_extra_frame"
            break
        try:
            value = wire_json.loads(line)
            if not isinstance(value, dict):
                raise ValueError
            if value.get("status") == "failed":
                if (value.get("effect") != "none" or not isinstance(value.get("code"), str)
                        or not isinstance(value.get("next_action"), str) or "data" in value):
                    raise ValueError
                frames.append({"failure": value})
                rejected += 1
                continue
            reports = []
            data = response_data(value, "assess-session", reports)
            if (not isinstance(data, dict) or not isinstance(data.get("receipt"), dict)
                    or not isinstance(data.get("id"), str) or not ID.fullmatch(data["id"])):
                raise ValueError
            frames.append({"data": data, "cli": reports[0]})
            saved += 1
        except (ValueError, DeliveryError):
            interrupted = "invalid_frame"
            break
    result = {"frames": frames, "receipts_saved": saved, "rejected": rejected, "unconfirmed": expected - len(frames)}
    if interrupted or result["unconfirmed"] or lines[-1]:
        result.update(stream_error=interrupted or "incomplete_stream",
                      next_action="Inspect the archive for unconfirmed receipts before retrying any request.")
    return result


def check_runtime(report, executable):
    """Accept the pinned specification and profile together, including on custom executable paths."""
    if not isinstance(report, dict):
        raise UnsupportedRuntime(wrong_cli(executable))
    cli = report.get("cli", {})
    limits = report.get("assessment_limits", {})
    try:
        if (report.get("version") == PROTOCOL_VERSION and report.get("profile") == RELEASE["profile"]
                and report.get("specification", {}).get("id") == RELEASE["specification_id"]
                and report.get("archive", {}).get("format") == ".nao"
                and cli.get("runtime") == list(RUNTIME_QUERY)
                and cli.get("report", {}).get("result") == "ResultReport"
                and cli.get("references", {}).get("full") == "--full-ids"
                and all(type(limits.get(k)) is int for k in ("default_bytes", "max_bytes"))
                and 0 < limits["default_bytes"] <= limits["max_bytes"]
                and report.get("search", {}).get("query") == "SearchQuery"
                and report["search"].get("command") == "search"
                and report["search"].get("result") == "SearchPage"
                and report.get("science", {}).get("investigation", {}).get("input") == "ResearchStep"):
            return
    except AttributeError:
        pass
    raise UnsupportedRuntime(wrong_cli(executable))


def wrong_cli(executable):
    return (f"The executable at {executable} does not provide the pinned Protocol v{PROTOCOL_VERSION} "
            "contract. Keep the original archive intact and select a compatible lab.")
