"""Canonical JSON: the one serialization that identities and digests are taken over.

The rules (integration design, section 2.4):

* object keys are sorted and must be strings;
* no insignificant whitespace;
* integers are written as integers and floats by their shortest round-trip
  representation, so ``1`` and ``1.0`` are different values (a tool's ``complete`` is
  responsible for giving a field one type);
* ``NaN`` and the infinities are forbidden, on the way out and on the way in;
* only plain JSON types are accepted (dict, list, tuple as a list, str, int, float,
  bool, None); anything else, numpy scalars included, is an error naming the location.

Non-ASCII text is escaped, so the canonical form is pure ASCII and survives any
file system or transport unchanged.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any


def check_canonical(value: Any, where: str = "$") -> None:
    """Raise ``TypeError`` or ``ValueError`` (naming the location) unless ``value`` is canonical-able."""
    if value is None or isinstance(value, (bool, str)):
        return
    if isinstance(value, int):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"non-finite number at {where}: {value!r}")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"object key at {where} is {type(key).__name__}, not str: {key!r}")
            check_canonical(item, f"{where}.{key}")
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            check_canonical(item, f"{where}[{index}]")
        return
    raise TypeError(f"value at {where} is {type(value).__name__}, which is not a JSON type")


def canonical_json(value: Any) -> str:
    """The canonical JSON text of ``value``."""
    check_canonical(value)
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def canonical_digest(value: Any) -> str:
    """Full (64 hexadecimal digits) sha256 of the canonical JSON of ``value``."""
    return hashlib.sha256(canonical_json(value).encode("ascii")).hexdigest()


def _no_constant(name: str) -> Any:
    raise ValueError(f"non-finite number in JSON text: {name}")


def _no_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, item in pairs:
        if key in out:
            raise ValueError(f"duplicate object key in JSON text: {key!r}")
        out[key] = item
    return out


def loads_strict(text: str) -> Any:
    """Parse JSON, rejecting NaN, the infinities and duplicate keys."""
    return json.loads(text, parse_constant=_no_constant, object_pairs_hook=_no_duplicate_keys)


def parse_params_json(text: str) -> dict[str, Any]:
    data = loads_strict(text)
    if not isinstance(data, dict):
        raise ValueError("params_json must decode to an object")
    return data
