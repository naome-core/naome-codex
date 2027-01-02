"""Bind authorized script output to named study inputs without executing the producer."""

import csv
import io
import re
from decimal import Decimal
from math import gcd
from pathlib import Path

import wire_json
from protocol_tools import enabled, label, number, object_value, validate


def rows(payload, extension):
    text = payload.decode("utf-8-sig")
    if not text.strip():
        raise ValueError("The study output is empty. Check the producer, its diagnostics and the selected file "
                         "before retrying. Preserve any failed run separately.")
    if extension in (".csv", ".tsv"):
        try:
            reader = csv.reader(io.StringIO(text, newline=""), delimiter="\t" if extension == ".tsv" else ",",
                                strict=True)
            keys = next(reader, [])
            if not keys or len(set(keys)) != len(keys) or not all(k.strip() for k in keys):
                raise ValueError("A table needs distinct, nonempty column names.")
            result = []
            for row in reader:
                if len(row) != len(keys):
                    raise ValueError(f"Wrong column count near line {reader.line_num}.")
                result.append(dict(zip(keys, row)))
            return result
        except csv.Error as error:
            raise ValueError("Malformed delimited study table.") from error
    if extension == ".json":
        return wire_json.loads(text, object_pairs_hook=wire_json.unique_fields, parse_constant=invalid_number)
    if extension == ".jsonl":
        return [wire_json.loads(line, object_pairs_hook=wire_json.unique_fields, parse_constant=invalid_number)
                for line in text.splitlines()]
    raise ValueError("Select an authorized .csv, .tsv, .json or .jsonl result file.")


def invalid_number(_):
    raise ValueError("Use finite JSON numbers.")


def exact_reading(value, fractions=False):
    """Translate a table number to a reduced pair without changing the source or rounding."""
    if isinstance(value, str) and len(value) <= 128 and re.fullmatch(r"[+-]?[0-9]+/[0-9]+", value):
        if not fractions:
            raise ValueError("Confirm that slash-separated unit values are ratios with test.table.fractions=true. "
                             "Never assume dates or identifiers are ratios.")
        value = [int(n) for n in value.split("/")]
    if isinstance(value, list) and len(value) == 2 and all(type(v) is int for v in value) and value[1] > 0:
        numerator, denominator = value
        factor = gcd(numerator, denominator)
        return [numerator // factor, denominator // factor]
    if type(value) is int:
        return [value, 1]
    if isinstance(value, str) and len(value) <= 128 and re.fullmatch(
            r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?", value):
        value = Decimal(value)
    if isinstance(value, Decimal) and abs(value.as_tuple().exponent) <= 128 and len(value.as_tuple().digits) <= 128:
        return list(value.as_integer_ratio())
    raise ValueError("A unit input needs an exact number or [numerator, positive denominator].")


def table_cases(test, files, capacity):
    table = object_value(test["table"])
    if "id" in table:
        raise ValueError("Set test.table.key to the row label column. Omit test.table.id.")
    validate(table, optional=("key", "columns", "rows", "start", "count", "fractions"))
    fractions = enabled(table, "fractions")
    inputs = object_value(test["inputs"])
    columns = object_value(table.get("columns", {role: role for role in inputs}))
    if inputs.keys() != columns.keys():
        raise ValueError("Map each test input to a column exactly once.")
    names = {role: label(name) for role, name in columns.items()}
    key = label(table["key"]) if "key" in table else None
    source = label(test.get("source"))
    if source not in files:
        raise ValueError("test.source must name the output in study.files when using table.")
    payload, meta = files[source]
    if "byte_range" in meta:
        raise ValueError("Use a complete output file for table import. Select rows with start and count.")
    data = rows(payload, Path(meta["file"]).suffix.lower())
    if "rows" in table:
        data = object_value(data).get(label(table["rows"]))
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list) or not data:
        raise ValueError("Use a nonempty array of rows or a single object. Select a JSON array with table.rows.")
    total = len(data)
    start = int(number(table.get("start", 0)))
    count = int(number(table.get("count", total - start)))
    if not count or start + count > total or count > capacity:
        raise ValueError(f"Found {total} rows. Set table.start (zero based) and count within the file. "
                         f"This study fits up to {capacity} observed rows per call. Continue with next_table.")
    cases, seen = {}, set()
    for i, row in enumerate(data):
        if not isinstance(row, dict) or key and key not in row:
            raise ValueError(f"Missing row object or key at index {i}.")
        case = row[key] if key else i
        case = str(case) if type(case) is int else label(case)
        if case in seen:
            raise ValueError(f"Duplicate case label at index {i}.")
        seen.add(case)
        if not start <= i < start + count:
            continue
        sample = cases[case] = {}
        for role, column in names.items():
            value = row.get(column)
            if value is None or value == "":
                raise ValueError(f"Missing {column} at index {i}. Do not silently drop observations.")
            if inputs[role][0] == "unit":
                try:
                    value = exact_reading(value, fractions)
                except ValueError as error:
                    raise ValueError(f"Invalid {column} at index {i}. {error}") from error
            elif isinstance(value, str):
                value = [label(value)]
            elif not isinstance(value, (list, dict)):
                raise ValueError("A typed column needs a constructor name, array or structure.")
            sample[role] = value
    selection = {**table, "columns": names, "start": start, "count": count, "total": total, "complete": total == count}
    return cases, selection
