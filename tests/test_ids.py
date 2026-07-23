from __future__ import annotations

from simmgr.canonicalize import canonical_json
from simmgr.ids import (
    parse_trait_run_id,
    population_id,
    population_seed,
    trait_param_set_id,
    trait_run_id,
    trait_seed,
)


def _pop(**kw):
    return canonical_json({"dgp_mode": "stylized", "n_founders": 500, "num_variants": 1000, **kw})


def _trait(**kw):
    return canonical_json({"trait_name": "y", "h2": 0.5, "m_causal": 100, **kw})


def test_ids_are_deterministic() -> None:
    assert population_id(_pop()) == population_id(_pop())
    pid = population_id(_pop())
    tps = trait_param_set_id(_trait())
    assert trait_run_id(pid, tps, 1) == trait_run_id(pid, tps, 1)
    assert population_seed(123, pid) == population_seed(123, pid)


def test_changing_a_trait_param_leaves_the_population_untouched() -> None:
    """The core two-level invariant: a trait-param change must NOT regenerate the population."""
    pid = population_id(_pop())
    seed_pop = population_seed(123, pid)

    run_a = trait_run_id(pid, trait_param_set_id(_trait(h2=0.2)), 1)
    run_b = trait_run_id(pid, trait_param_set_id(_trait(h2=0.8)), 1)

    # Different trait params -> different trait run ids and trait seeds ...
    assert run_a != run_b
    assert trait_seed(123, run_a) != trait_seed(123, run_b)
    # ... but the same population id and population seed.
    assert parse_trait_run_id(run_a)[0] == pid
    assert parse_trait_run_id(run_b)[0] == pid
    assert population_seed(123, pid) == seed_pop


def test_changing_a_population_param_cascades() -> None:
    pid_1 = population_id(_pop(num_variants=1000))
    pid_2 = population_id(_pop(num_variants=2000))
    assert pid_1 != pid_2
    assert population_seed(123, pid_1) != population_seed(123, pid_2)
    tps = trait_param_set_id(_trait())
    assert trait_run_id(pid_1, tps, 1) != trait_run_id(pid_2, tps, 1)


def test_trait_runs_over_one_population_share_its_prefix() -> None:
    pid = population_id(_pop())
    runs = [trait_run_id(pid, trait_param_set_id(_trait(h2=h)), r) for h in (0.2, 0.5) for r in (1, 2)]
    assert all(run.startswith(pid + "_") for run in runs)
    assert len(set(runs)) == 4


def test_parse_trait_run_id_round_trips() -> None:
    pid = population_id(_pop())
    tps = trait_param_set_id(_trait())
    run = trait_run_id(pid, tps, 7)
    assert parse_trait_run_id(run) == (pid, tps, 7)
