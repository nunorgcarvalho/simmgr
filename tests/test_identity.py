from __future__ import annotations

import copy

import pytest

from simmgr.identity import ID_LENGTH, make_node, node_from_dict, node_id

SPEC = {"n": 100, "afs": [0.1, 0.9], "nested": {"a": 1, "b": 2}}
PARENT = "0123456789abcdef"


def base():
    return make_node("population", "t.population/1", 1, SPEC, {})


def test_id_is_sixteen_hex_digits_of_the_digest() -> None:
    node = base()
    assert len(node.id) == ID_LENGTH
    assert node.digest.startswith(node.id) and len(node.digest) == 64


def test_identity_is_stable_under_key_order() -> None:
    reordered = {"nested": {"b": 2, "a": 1}, "afs": [0.1, 0.9], "n": 100}
    assert make_node("population", "t.population/1", 1, reordered, {}).id == base().id
    two_inputs = make_node("c", "t.c/1", 1, {}, {"a": PARENT, "b": "f" * 16})
    assert make_node("c", "t.c/1", 1, {}, {"b": "f" * 16, "a": PARENT}).id == two_inputs.id


def test_identity_is_deterministic_across_calls_and_copies() -> None:
    assert make_node("population", "t.population/1", 1, copy.deepcopy(SPEC), {}).id == base().id


@pytest.mark.parametrize(
    "path,value",
    [(("n",), 101), (("afs", 0), 0.2), (("nested", "b"), 3), (("nested", "extra"), 0), (("added",), True)],
)
def test_any_spec_field_changes_identity(path, value) -> None:
    spec = copy.deepcopy(SPEC)
    target = spec
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert make_node("population", "t.population/1", 1, spec, {}).id != base().id


def test_removing_a_spec_field_changes_identity() -> None:
    spec = {k: v for k, v in SPEC.items() if k != "n"}
    assert make_node("population", "t.population/1", 1, spec, {}).id != base().id


def test_behavior_schema_and_kind_change_identity() -> None:
    ids = {
        base().id,
        make_node("population", "t.population/1", 2, SPEC, {}).id,
        make_node("population", "t.population/2", 1, SPEC, {}).id,
        make_node("traits", "t.population/1", 1, SPEC, {}).id,
    }
    assert len(ids) == 4


def test_parent_identity_and_input_name_change_identity() -> None:
    a = make_node("cohort", "t.cohort/1", 1, {"size": 5}, {"population": PARENT})
    other_parent = make_node("cohort", "t.cohort/1", 1, {"size": 5}, {"population": "f" * 16})
    renamed = make_node("cohort", "t.cohort/1", 1, {"size": 5}, {"pop": PARENT})
    none = make_node("cohort", "t.cohort/1", 1, {"size": 5}, {})
    assert len({a.id, other_parent.id, renamed.id, none.id}) == 4


def test_changing_a_grandparent_changes_every_descendant() -> None:
    def chain(n: int):
        pop = make_node("population", "t.p/1", 1, {"n": n})
        cohort = make_node("cohort", "t.c/1", 1, {"size": 5}, {"population": pop.id})
        est = make_node("estimate", "t.e/1", 1, {"e": "x"}, {"cohort": cohort.id})
        return pop.id, cohort.id, est.id

    a, b = chain(100), chain(101)
    assert all(x != y for x, y in zip(a, b))


def test_int_and_float_values_are_different_specs() -> None:
    assert make_node("k", "s/1", 1, {"v": 1}).id != make_node("k", "s/1", 1, {"v": 1.0}).id


def test_invalid_fields_are_rejected() -> None:
    with pytest.raises(ValueError):
        make_node("", "s/1", 1, {})
    with pytest.raises(ValueError):
        make_node("k", "s/1", True, {})
    with pytest.raises(ValueError):
        make_node("k", "s/1", -1, {})
    with pytest.raises(ValueError, match="parent node id"):
        make_node("k", "s/1", 1, {}, {"p": "short"})
    with pytest.raises(ValueError):
        make_node("k", "s/1", 1, {"x": float("nan")})
    with pytest.raises(TypeError):
        make_node("k", "s/1", 1, [1])  # type: ignore[arg-type]


def test_node_dict_round_trip_and_tamper_detection() -> None:
    node = make_node("cohort", "t.cohort/1", 3, {"size": 5}, {"population": PARENT})
    assert node_from_dict(node.to_dict()) == node
    assert node_id("cohort", "t.cohort/1", 3, {"size": 5}, {"population": PARENT}) == node.id
    tampered = node.to_dict()
    tampered["spec"] = {"size": 6}
    with pytest.raises(ValueError, match="does not match"):
        node_from_dict(tampered)
