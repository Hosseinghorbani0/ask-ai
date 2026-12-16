"""One JSON value policy for plain and schema-validated responses."""

import json
import math
from typing import NoReturn, Union

JSONValue = Union[
    None,
    bool,
    int,
    float,
    str,
    list["JSONValue"],
    dict[str, "JSONValue"],
]


def _reject_constant(value: str) -> NoReturn:
    raise ValueError("Non-finite JSON number.")


def _finite_float(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("JSON number exceeds the finite float range.")
    return number


def _object(pairs: list[tuple[str, JSONValue]]) -> dict[str, JSONValue]:
    result = dict(pairs)
    if len(result) != len(pairs):
        # Never include generated keys or values in a diagnostic.
        raise ValueError("Duplicate JSON object key.")
    return result


def loads(text: str) -> JSONValue:
    return json.loads(
        text,
        parse_constant=_reject_constant,
        parse_float=_finite_float,
        object_pairs_hook=_object,
    )
