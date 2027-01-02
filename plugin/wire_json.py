"""Transport research JSON number tokens unchanged. Protocol owns canonical encoding."""

import json
from decimal import Decimal, InvalidOperation


class DecimalToken(Decimal):
    def __new__(cls, token):
        try:
            number = super().__new__(cls, token)
        except InvalidOperation as error:
            raise ValueError("Invalid decimal token.") from error
        number.token = token
        return number


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON keys in the measurement file.")
        result[key] = value
    return result


def loads(value, **kwargs):
    # JSON's -0 is a signed decimal in Protocol. Integers and integral decimals
    # can denote the same measurement but have different record identities.
    try:
        return json.loads(value, parse_float=DecimalToken,
                          parse_int=lambda s: DecimalToken(s) if s == "-0" else int(s), **kwargs)
    except RecursionError as error:
        raise ValueError("Research JSON is nested too deeply.") from error


def dumps(value, *, sort_keys=False, ensure_ascii=False):
    def encode(item):
        if isinstance(item, DecimalToken):
            return item.token
        if isinstance(item, dict):
            keys = sorted(item) if sort_keys else item
            return "{" + ",".join(encode(k) + ":" + encode(item[k]) for k in keys) + "}"
        if isinstance(item, (list, tuple)):
            return "[" + ",".join(map(encode, item)) + "]"
        return json.dumps(item, ensure_ascii=ensure_ascii, allow_nan=False)

    # Keep the standard encoder's fast path for the common decimal-free case.
    try:
        return json.dumps(value, ensure_ascii=ensure_ascii, separators=(",", ":"), sort_keys=sort_keys, allow_nan=False)
    except TypeError:
        return encode(value)
