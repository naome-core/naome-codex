"""Acquire configured numeric comparisons from a tool's exact JSON report."""

import json
import math
import re
from pathlib import Path

from acquisition import MAX_ARTIFACT_BYTES, read_workspace_file, unique_fields

REPORT_MARKER = re.compile(r"^NAOME_BENCHMARK ([A-Za-z0-9_-]{1,48}) ([0-9a-f]{64})[ \t]*$", re.MULTILINE)


def bounded_text(value, length):
    return isinstance(value, str) and len(value) <= length and bool(value.strip())


def at_path(value, path):
    for key in path:
        if not isinstance(value, dict) or key not in value:
            raise ValueError("The benchmark report is missing a configured field.")
        value = value[key]
    return value


def number(value):
    if type(value) not in (int, float) or not -1e15 <= value <= 1e15:
        raise ValueError("A benchmark metric must be a finite number in the supported range.")
    return value


def metric_value(run, path):
    if (not isinstance(path, list) or not 1 <= len(path) <= 8
            or not all(bounded_text(key, 120) for key in path) or path.count("*") > 1):
        raise ValueError("Configure a nonempty JSON key path for each metric.")
    if "*" not in path:
        return number(at_path(run, path))
    split = path.index("*")
    group = at_path(run, path[:split])
    if not isinstance(group, dict) or not 1 <= len(group) <= 64:
        raise ValueError("A benchmark sum requires a bounded nonempty group.")
    values = [number(at_path(child, path[split + 1:])) for child in group.values()]
    return number(sum(values) if all(type(value) is int for value in values) else math.fsum(values))


def benchmark_values(report, profile):
    conditions, metrics = profile.get("conditions"), profile.get("metrics")
    if (not isinstance(conditions, dict) or not 2 <= len(conditions) <= 6
            or not isinstance(metrics, dict) or not 1 <= len(metrics) <= 8
            or not bounded_text(profile.get("title"), 180) or not bounded_text(profile.get("limits"), 400)):
        raise ValueError("Configure two to six benchmark conditions, one to eight metrics, a title and limits.")
    if not all(bounded_text(label, 80) and isinstance(path, list) and 1 <= len(path) <= 8
               and all(bounded_text(key, 120) and key != "*" for key in path) for label, path in conditions.items()):
        raise ValueError("Each benchmark condition needs a label and a JSON key path.")
    runs = [at_path(report, path) for path in conditions.values()]
    rows = []
    for name, spec in metrics.items():
        if not bounded_text(name, 80) or not isinstance(spec, dict) or not bounded_text(spec.get("unit"), 32):
            raise ValueError("Each benchmark metric needs a name, unit and JSON key path.")
        rows.append({"quantity": name, "unit": spec["unit"],
                     "values": [metric_value(run, spec.get("path")) for run in runs]})
    return {"conditions": list(conditions), "metrics": rows, "limits": profile["limits"]}


def comparison_view(value):
    """Expose only the bounded comparison shape in compact agent replies."""
    if not isinstance(value, dict):
        return None
    conditions, metrics, limits = value.get("conditions"), value.get("metrics"), value.get("limits")
    if (not isinstance(conditions, list) or not 2 <= len(conditions) <= 6
            or not all(bounded_text(label, 80) for label in conditions)
            or not isinstance(metrics, list) or not 1 <= len(metrics) <= 8 or not bounded_text(limits, 400)):
        return None
    rows = []
    try:
        for metric in metrics:
            if (not isinstance(metric, dict) or not bounded_text(metric.get("quantity"), 80)
                    or not bounded_text(metric.get("unit"), 32)
                    or not isinstance(metric.get("values"), list) or len(metric["values"]) != len(conditions)):
                return None
            rows.append({"quantity": metric["quantity"], "unit": metric["unit"],
                         "values": [number(item) for item in metric["values"]]})
    except ValueError:
        return None
    return {"conditions": conditions, "metrics": rows, "limits": limits}


def benchmark_report(bridge, binding, tool_name, call_id, response):
    profiles = bridge.projects[binding["project"]].get("benchmark_reports")
    if not isinstance(profiles, dict):
        return None
    output = response.get("output") if isinstance(response, dict) else response
    if not isinstance(output, str):
        return None
    markers = set(REPORT_MARKER.findall(output))
    if len(markers) != 1:
        return None
    name, expected = next(iter(markers))
    profile = profiles.get(name)
    if not isinstance(profile, dict):
        return None
    with bridge.open() as db:
        start = db.execute("SELECT 1 FROM tool_start WHERE session=? AND turn=? AND call_id=? AND tool=? "
                           "AND question IS NOT NULL", (binding["session"], binding["turn"], call_id, tool_name)).fetchone()
    if start is None:
        return None
    try:
        path = profile.get("file")
        if not isinstance(path, str) or Path(path).suffix.lower() != ".json":
            raise ValueError("Configure a workspace-relative JSON benchmark report.")
        payload, artifact = read_workspace_file(bridge, binding, path, MAX_ARTIFACT_BYTES)
        if artifact["sha256"] != expected:
            return None
        report = json.loads(payload.decode("utf-8"), object_pairs_hook=unique_fields)
        comparison = benchmark_values(report, profile)
    except (OSError, ValueError, RecursionError):
        return None
    lines = []
    for metric in comparison["metrics"]:
        values = ", ".join(f"{condition} {value:.8g}" for condition, value in
                           zip(comparison["conditions"], metric["values"]))
        lines.append(f"{metric['quantity']} ({metric['unit']}): {values}.")
    return profile["title"], {
        "benchmark": comparison, "summary": " ".join(lines + [comparison["limits"]]),
        "sources": [artifact["file"]], "artifact": {**artifact, "media_type": "application/json"},
    }, payload
