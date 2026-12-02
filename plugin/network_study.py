"""Call Network's read-only evaluator for an already authorized study."""

import json
import os
import re
from pathlib import Path
import shutil
import subprocess

from evidence import RECORD_ID

TIMEOUT = 4
MAX_BYTES = 512 * 1024
RECORD = re.compile(RECORD_ID)
OPERATION = "evaluate_study"


class StudyUnavailable(Exception):
    """The configured Network evaluator did not return a study report."""


def study_report(config, request, archive):
    options = config.get("network", {})
    body = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(body) > MAX_BYTES or not isinstance(options, dict) or set(options) - {"command"}:
        raise StudyUnavailable
    try:
        command = options.get("command", os.environ.get("NAOME_CODEX_NETWORK"))
        if command is None:
            binary = "naonet.exe" if os.name == "nt" else "naonet"
            command = shutil.which(binary) or str(Path.home() / ".cargo" / "bin" / binary)
        if not isinstance(command, str) or not Path(command).is_absolute():
            raise StudyUnavailable
        completed = subprocess.run(
            [command, "request", OPERATION], input=body, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env={**os.environ, "NAOME_ARCHIVE": str(archive)}, timeout=TIMEOUT, check=True,
        )
        output = completed.stdout
        if len(output) > MAX_BYTES:
            raise StudyUnavailable
        report = json.loads(output)
    except (OSError, ValueError, TypeError, subprocess.SubprocessError) as error:
        raise StudyUnavailable from error
    if not isinstance(report, dict):
        raise StudyUnavailable
    basis = report.get("basis")
    if (report.get("status") not in ("evaluated", "needs_evidence", "contested")
            or not isinstance(basis, dict)
            or any(basis.get(key) != request[key] for key in ("head", "question"))
            or not isinstance(report.get("open"), list)
            or any(key in report and not isinstance(report[key], kind)
                   for key, kind in (("plans", dict), ("evaluations", dict), ("shared_evidence", list),
                                     ("shared_evidence_incomplete", bool), ("test_selection", (dict, type(None)))))):
        raise StudyUnavailable
    if "evaluation_reviews" not in report:
        if report["status"] != "needs_evidence" or "evaluations" in report:
            raise StudyUnavailable
    else:
        reviews = report["evaluation_reviews"]
        if not isinstance(reviews, dict) or len(reviews) > 64:
            raise StudyUnavailable
        for identifier, review in reviews.items():
            if (not RECORD.fullmatch(identifier) or not isinstance(review, dict)
                    or not isinstance(review.get("notices"), list) or len(review["notices"]) > 64
                    or any(not isinstance(notice, str) or not RECORD.fullmatch(notice) for notice in review["notices"])
                    or type(review.get("limited_coverage")) is not bool
                    or review.get("state") != ("needs_review" if review["notices"] else "incomplete")
                    or not (review["notices"] or review["limited_coverage"])):
                raise StudyUnavailable
    return report
