from __future__ import annotations

import math

import pytest

from simmgr.canonical import canonical_digest, canonical_json, loads_strict, parse_params_json


def test_keys_are_sorted_and_whitespace_free() -> None:
    assert canonical_json({"b": 1, "a": {"d": [1, 2], "c": None}}) == '{"a":{"c":null,"d":[1,2]},"b":1}'


def test_key_order_does_not_change_the_digest() -> None:
    assert canonical_digest({"x": 1, "y": {"p": 1, "q": 2}}) == canonical_digest({"y": {"q": 2, "p": 1}, "x": 1})


def test_integers_stay_integers_and_floats_use_shortest_round_trip() -> None:
    assert canonical_json({"i": 1, "f": 1.0, "g": 0.1, "h": 1e-7, "big": 2**70}) == '{"big":1180591620717411303424,"f":1.0,"g":0.1,"h":1e-07,"i":1}'
    assert canonical_digest({"v": 1}) != canonical_digest({"v": 1.0})
    for value in (0.1, 1 / 3, 1e300, 5e-324, -2.5):
        assert float(canonical_json(value)) == value


@pytest.mark.parametrize("bad", [math.nan, math.inf, -math.inf])
def test_non_finite_numbers_are_forbidden(bad) -> None:
    with pytest.raises(ValueError, match=r"non-finite number at \$\.x"):
        canonical_json({"x": bad})


def test_loads_strict_rejects_nan_and_duplicate_keys() -> None:
    assert loads_strict('{"a": 1}') == {"a": 1}
    for text in ('{"a": NaN}', '{"a": Infinity}', '{"a": 1, "a": 2}'):
        with pytest.raises(ValueError):
            loads_strict(text)


def test_non_json_types_and_non_string_keys_are_named() -> None:
    with pytest.raises(TypeError, match=r"\$\.a\[1\]"):
        canonical_json({"a": [1, {1, 2}]})
    with pytest.raises(TypeError, match="not str"):
        canonical_json({1: "x"})


def test_non_ascii_is_escaped_and_tuples_are_lists() -> None:
    assert canonical_json({"k": "é", "t": (1, 2)}) == '{"k":"\\u00e9","t":[1,2]}'


def test_parse_params_json_requires_an_object() -> None:
    assert parse_params_json('{"n": 3}') == {"n": 3}
    with pytest.raises(ValueError):
        parse_params_json("[1]")
