from __future__ import annotations

import pytest

from simmgr.paths import Index, Key, PathError, Select, exists, format_path, parse_path, resolve, set_path

SPEC = {
    "population": {
        "founders": {"n": 10},
        "schedule": [{"generations": 2}, {"generations": 5, "mating": {"assortment": {"r": 0.1}}}],
        "components": [{"name": "A", "var": 0.5}, {"name": "E", "var": 0.5}],
        "assortment": None,
    }
}


def test_parse_and_format_round_trip() -> None:
    path = "population.schedule[1].mating.assortment.r"
    tokens = parse_path(path)
    assert tokens[:3] == (Key("population"), Key("schedule"), Index(1))
    assert format_path(tokens) == path
    assert parse_path("a.b[name=A].c")[2] == Select("name", "A")
    assert parse_path("a[-1]")[1] == Index(-1)


@pytest.mark.parametrize("bad", ["", ".a", "a.", "a..b", "[0]", "a[", "a[]", "a[x]", "a b", "a[0]b", "a[=x]"])
def test_malformed_paths_are_errors(bad: str) -> None:
    with pytest.raises(PathError):
        parse_path(bad)


def test_resolve_keys_positions_and_selectors() -> None:
    assert resolve(SPEC, "population.founders.n") == 10
    assert resolve(SPEC, "population.schedule[1].generations") == 5
    assert resolve(SPEC, "population.schedule[-1].generations") == 5
    assert resolve(SPEC, "population.components[name=E].var") == 0.5
    assert exists(SPEC, "population.assortment")
    assert not exists(SPEC, "population.assortment.r")
    assert not exists(SPEC, "population.schedule[2]")
    assert not exists(SPEC, "population.components[name=Z].var")
    assert not exists(SPEC, "population.founders.m")
    with pytest.raises(PathError, match="does not exist at 'population.founders.m'"):
        resolve(SPEC, "population.founders.m")


def test_ambiguous_selector_is_an_error() -> None:
    spec = {"xs": [{"k": 1}, {"k": 1}]}
    with pytest.raises(PathError, match="unique"):
        resolve(spec, "xs[k=1]")


def test_set_path_creates_dicts_and_copies_lists_from_the_reference() -> None:
    partial: dict = {}
    set_path(partial, "population.founders.n", 99, SPEC)
    assert partial == {"population": {"founders": {"n": 99}}}
    set_path(partial, "population.schedule[1].generations", 7, SPEC)
    assert partial["population"]["schedule"][1]["generations"] == 7
    assert partial["population"]["schedule"][0] == {"generations": 2}
    assert SPEC["population"]["schedule"][1]["generations"] == 5  # the reference is untouched
    set_path(partial, "population.components[name=A].var", 0.9, lambda: SPEC)
    assert partial["population"]["components"][0]["var"] == 0.9


def test_set_path_into_an_existing_short_list_is_an_error() -> None:
    partial = {"population": {"schedule": [{"generations": 1}]}}
    with pytest.raises(PathError, match="out of range"):
        set_path(partial, "population.schedule[1].generations", 3, SPEC)


def test_set_path_does_not_replace_a_value_of_the_wrong_kind() -> None:
    partial = {"population": {"seed": 7, "founders": [1, 2]}}
    with pytest.raises(PathError, match=r"'population.seed' is a int \(7\).*not a mapping") as err:
        set_path(partial, "population.seed.replicate", 3, SPEC)
    assert "population.seed.replicate" in str(err.value)
    assert partial == {"population": {"seed": 7, "founders": [1, 2]}}  # untouched
    with pytest.raises(PathError, match="not a list"):
        set_path(partial, "population.seed[0]", 3, SPEC)
    with pytest.raises(PathError, match="is a list"):
        set_path(partial, "population.founders.n", 3, SPEC)
    inner = {"a": [{"x": 1}]}
    with pytest.raises(PathError, match=r"'a\[0\].x' is a int"):
        set_path(inner, "a[0].x.y", 3, {"a": [{"x": {}}]})
    set_path(inner_null := {"a": None}, "a.b", 1)  # null counts as missing
    assert inner_null == {"a": {"b": 1}}
