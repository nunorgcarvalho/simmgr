"""Population artifact store.

Populations are the expensive, reusable stage-1 artifact of the two-stage generation
model: a population is built and saved ONCE, then many stage-2 trait runs load it and
expand traits over it without ever regenerating it. Each population lives in its own
directory keyed by ``population_id``:

    <project_root>/<populations_dir>/<population_id>/
        population.pkl          the pickled popstatgensim.Population (the reusable artifact)
        population.params.json   the population param set (provenance / inspection)
        truth.json               population-level ground truth (may be minimal for a neutral pop)
        population.meta.json     id, seed, dgp mode, timestamps, simmgr version, status

``population.meta.json`` is written LAST, with ``status == "complete"``, so a partially
written population (e.g. an interrupted build) is never treated as reusable.
"""
from __future__ import annotations

import json
import os
import pickle
from pathlib import Path
from typing import Any

from . import __version__
from .atomic_io import atomic_write_json
from .config import project_path
from .time_utils import utc_now

POPULATION_PICKLE = "population.pkl"
POPULATION_PARAMS = "population.params.json"
POPULATION_TRUTH = "truth.json"
POPULATION_META = "population.meta.json"


def populations_root(config: dict[str, Any]) -> Path:
    rel = config.get("paths", {}).get("populations_dir", "populations")
    return project_path(config, rel)


def population_dir(config: dict[str, Any], population_id: str) -> Path:
    return populations_root(config) / population_id


def population_pickle_path(config: dict[str, Any], population_id: str) -> Path:
    return population_dir(config, population_id) / POPULATION_PICKLE


def population_exists(config: dict[str, Any], population_id: str) -> bool:
    """True only if the population is fully materialized and safe to reuse."""
    d = population_dir(config, population_id)
    pkl = d / POPULATION_PICKLE
    meta = d / POPULATION_META
    if not (pkl.exists() and meta.exists()):
        return False
    try:
        return json.loads(meta.read_text(encoding="utf-8")).get("status") == "complete"
    except (json.JSONDecodeError, OSError):
        return False


def save_population(
    config: dict[str, Any],
    population_id: str,
    population_obj: Any,
    *,
    params: dict[str, Any],
    truth: dict[str, Any],
    seed: int,
    dgp_mode: str | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> Path:
    d = population_dir(config, population_id)
    d.mkdir(parents=True, exist_ok=True)
    _atomic_write_pickle(d / POPULATION_PICKLE, population_obj)
    atomic_write_json(d / POPULATION_PARAMS, params)
    atomic_write_json(d / POPULATION_TRUTH, truth)
    meta = {
        "population_id": population_id,
        "seed": seed,
        "dgp_mode": dgp_mode,
        "created_at": utc_now(),
        "simmgr_version": __version__,
        "status": "complete",
    }
    if extra_meta:
        meta.update(extra_meta)
    # Written LAST: this is the completion marker read by population_exists().
    atomic_write_json(d / POPULATION_META, meta)
    return d


def finalize_population(
    config: dict[str, Any],
    population_id: str,
    *,
    params: dict[str, Any],
    seed: int,
    dgp_mode: str | None = None,
    extra_meta: dict[str, Any] | None = None,
) -> Path:
    """Write params + the completion marker for a population whose pickle was produced by a
    subprocess simulator. Only simmgr writes the marker, and only after the subprocess
    succeeded, so an interrupted build never looks reusable. Raises if the pickle is missing."""
    d = population_dir(config, population_id)
    if not (d / POPULATION_PICKLE).exists():
        raise FileNotFoundError(
            f"Cannot finalize {population_id}: simulator did not write {d / POPULATION_PICKLE}"
        )
    atomic_write_json(d / POPULATION_PARAMS, params)
    meta = {
        "population_id": population_id,
        "seed": seed,
        "dgp_mode": dgp_mode,
        "created_at": utc_now(),
        "simmgr_version": __version__,
        "status": "complete",
    }
    if extra_meta:
        meta.update(extra_meta)
    # Written LAST: the completion marker read by population_exists().
    atomic_write_json(d / POPULATION_META, meta)
    return d


def load_population(config: dict[str, Any], population_id: str) -> Any:
    path = population_pickle_path(config, population_id)
    if not path.exists():
        raise FileNotFoundError(f"No saved population at {path}")
    with path.open("rb") as handle:
        return pickle.load(handle)


def load_truth(config: dict[str, Any], population_id: str) -> dict[str, Any]:
    return _read_json(population_dir(config, population_id) / POPULATION_TRUTH)


def load_params(config: dict[str, Any], population_id: str) -> dict[str, Any]:
    return _read_json(population_dir(config, population_id) / POPULATION_PARAMS)


def load_meta(config: dict[str, Any], population_id: str) -> dict[str, Any]:
    return _read_json(population_dir(config, population_id) / POPULATION_META)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _atomic_write_pickle(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with tmp.open("wb") as handle:
        pickle.dump(obj, handle, protocol=pickle.HIGHEST_PROTOCOL)
    os.replace(tmp, path)
