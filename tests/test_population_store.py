from __future__ import annotations

import json

from simmgr import population_store as ps


class _FakePopulation:
    """Stand-in for a popstatgensim.Population — just needs to be picklable."""

    def __init__(self, n, m):
        self.n = n
        self.m = m
        self.genotypes = list(range(n * m))

    def __eq__(self, other):
        return isinstance(other, _FakePopulation) and (self.n, self.m) == (other.n, other.m)


def _config(tmp_path):
    return {"project_root": str(tmp_path), "paths": {"populations_dir": "populations"}}


def test_save_then_exists_and_load_round_trips(tmp_path) -> None:
    config = _config(tmp_path)
    pid = "pop_deadbeef"
    assert not ps.population_exists(config, pid)

    pop = _FakePopulation(10, 4)
    ps.save_population(
        config, pid, pop,
        params={"num_variants": 4}, truth={"realized_h2": 0.5}, seed=42, dgp_mode="stylized",
    )

    assert ps.population_exists(config, pid)
    assert ps.load_population(config, pid) == pop
    assert ps.load_truth(config, pid) == {"realized_h2": 0.5}
    meta = ps.load_meta(config, pid)
    assert meta["seed"] == 42 and meta["status"] == "complete" and meta["dgp_mode"] == "stylized"


def test_incomplete_population_is_not_reusable(tmp_path) -> None:
    """A pickle without a complete meta marker must NOT count as reusable."""
    config = _config(tmp_path)
    pid = "pop_partial"
    d = ps.population_dir(config, pid)
    d.mkdir(parents=True)
    (d / ps.POPULATION_PICKLE).write_bytes(b"not really a pickle")
    # No meta.json at all.
    assert not ps.population_exists(config, pid)
    # Meta present but not marked complete.
    (d / ps.POPULATION_META).write_text(json.dumps({"status": "running"}), encoding="utf-8")
    assert not ps.population_exists(config, pid)
