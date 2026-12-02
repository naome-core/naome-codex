"""Verify the documented Network CLI contract."""

import json
import sys
import tempfile
from pathlib import Path

from integration import ENTRY, instrument_cli

sys.path.insert(0, str(ENTRY.parent))
from network_study import StudyUnavailable, study_report


REQUEST = {"head": "1:1:" + "a" * 64, "question": "1:0:" + "b" * 64, "focus_results": []}
REPORT = {
    "status": "evaluated", "basis": {"head": REQUEST["head"], "question": REQUEST["question"]},
    "open": [], "plans": {}, "evaluations": {}, "evaluation_reviews": {},
}


def expect_unavailable(config, archive):
    try:
        study_report(config, REQUEST, archive)
    except StudyUnavailable:
        return
    raise AssertionError("An incompatible Network request or response was accepted.")


def cli_contract(root, archive):
    report_file = root / "reply.json"
    report_file.write_text(json.dumps(REPORT), encoding="utf-8")
    current = instrument_cli(root / "network.py", "import json, os, sys\nfrom pathlib import Path\n"
        "assert sys.argv[1:] == ['request', 'evaluate_study']\n"
        f"assert os.environ['NAOME_ARCHIVE'] == {str(archive)!r}\n"
        f"assert json.load(sys.stdin) == {REQUEST!r}\n"
        f"print(Path({str(report_file)!r}).read_text(encoding='utf-8'))\n"
        "sys.exit(0)\n")
    settings = {"network": {"command": str(current)}}
    assert study_report(settings, REQUEST, archive) == REPORT
    expect_unavailable({"network": {"command": str(current), "foreign_transport": True}}, archive)
    stale = {key: value for key, value in REPORT.items() if key != "evaluation_reviews"}
    report_file.write_text(json.dumps(stale), encoding="utf-8")
    expect_unavailable(settings, archive)

    previous = instrument_cli(root / "previous.py", "import sys\n"
        "assert sys.argv[1:] == ['study']\n"
        "sys.exit(0)\n")
    expect_unavailable({"network": {"command": str(previous)}}, archive)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory).resolve()
        archive = root / "archive.sqlite"
        cli_contract(root, archive)
    print("PASS: matching Network CLI contract, with stale response and invalid configuration rejection.")
