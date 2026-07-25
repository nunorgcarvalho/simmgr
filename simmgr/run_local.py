"""Local / offline two-stage runner (no Slurm).

This is the Phase-0 vertical slice of the two-stage generation model. It runs the whole
population -> trait pipeline in-process without touching ``sbatch``, so it can drive dev
work, the small iterative test sims, and small grids.

Two stages, two identities (see ``ids.py``):

  * **Stage 1 - population.** Built and pickled ONCE per ``population_id`` (a hash of the
    population params). If the population already exists in the store it is REUSED, never
    regenerated. Seeded by ``population_seed(project_seed, population_id)``.
  * **Stage 2 - trait.** Expands over a saved population. Seeded by
    ``trait_seed(project_seed, trait_run_id)``, independent of the population seed, so a
    trait-param change reruns only the trait, never the population.

Two-stage spec (parsed with PyYAML)::

    populations:
      - name: neutral_small
        params: {dgp_mode: stylized, N: 500, M: 1000, generations: 1}
    traits:
      - name: h2_sweep
        over: [neutral_small]        # population names; omit -> all populations
        defaults: {trait_name: y, r: 0.1}
        grid:   {h2: [0.2, 0.5], m_causal: [200]}
        replicates: 1

Simulator subprocess contract (the project's ``simulator.script`` is invoked once per stage,
branching on ``--stage``):

  --stage population --params-json <pop params> --seed <population_seed>
      --population-id <id> --population-dir <dir> --log-path <jsonl>
    -> writes <dir>/population.pkl and <dir>/truth.json; exits 0.
       simmgr then writes the completion marker via population_store.finalize_population.

  --stage trait --params-json <trait params> --seed <trait_seed>
      --population-id <id> --population-pickle <pkl> --trait-run-id <id>
      --output-dir <dir> --log-path <jsonl>
    -> loads the pickle, reseeds with --seed, draws the trait, writes phenotype + truth
       into <dir>; exits 0.
"""
from __future__ import annotations

import itertools
import subprocess
from pathlib import Path
from typing import Any

import yaml

from . import population_store as ps
from .canonicalize import canonical_json
from .config import configured_path, load_project_config
from .generation_manifest import (
    build_generation_manifest,
    write_generation_manifest,
    write_sample_lists,
)
from .ids import population_id as make_population_id
from .ids import population_seed as make_population_seed
from .ids import trait_param_set_id as make_trait_param_set_id
from .ids import trait_run_id as make_trait_run_id
from .ids import trait_seed as make_trait_seed
from .logging_utils import append_jsonl
from .time_utils import utc_now


def run_local(
    project_config: str | Path | None = None,
    spec: str | Path | None = None,
    force: bool = False,
    dry_run: bool = False,
    global_config: str | Path | None = None,
) -> dict[str, Any]:
    config = load_project_config(project_config, global_config)
    if spec is None:
        raise SystemExit("Pass --spec pointing at a two-stage spec YAML")
    spec_data = yaml.safe_load(Path(spec).expanduser().read_text(encoding="utf-8"))
    project_seed = int(config.get("randomness", {}).get("project_seed", 123456))

    populations = _plan_populations(config, spec_data, project_seed)
    trait_runs = _plan_trait_runs(config, spec_data, populations, project_seed)

    summary: dict[str, Any] = {"populations": [], "trait_runs": [], "dry_run": dry_run}

    for pop in populations:
        reused = ps.population_exists(config, pop["population_id"]) and not force
        record = {
            "name": pop["name"],
            "population_id": pop["population_id"],
            "seed": pop["seed"],
            "dir": str(ps.population_dir(config, pop["population_id"])),
            "status": "reused" if reused else ("planned" if dry_run else "generated"),
        }
        if not reused and not dry_run:
            _generate_population(config, pop)
        summary["populations"].append(record)

    for tr in trait_runs:
        record = {
            "name": tr["set_name"],
            "trait_run_id": tr["trait_run_id"],
            "population_id": tr["population_id"],
            "population_name": tr["population_name"],
            "seed": tr["seed"],
            "output_dir": str(tr["output_dir"]),
            "trait_params": tr["params"],
        }
        if dry_run:
            record["status"] = "planned"
        else:
            code = _run_trait(config, tr)
            record["status"] = "succeeded" if code == 0 else "failed"
            record["exit_code"] = code
        summary["trait_runs"].append(record)

    if not dry_run:
        manifest = build_generation_manifest(config, summary)
        write_sample_lists(config, manifest)  # also fills each population's sample_list field
        summary["generation_manifest"] = str(write_generation_manifest(config, manifest))

    return summary


# --- planning -------------------------------------------------------------------

def _plan_populations(config: dict[str, Any], spec: dict[str, Any], project_seed: int) -> list[dict[str, Any]]:
    out = []
    for entry in spec.get("populations", []):
        name = entry.get("name") or "population"
        params = dict(entry.get("params", {}))
        params_json = canonical_json(params)
        pid = make_population_id(params_json)
        out.append(
            {
                "name": name,
                "params": params,
                "params_json": params_json,
                "population_id": pid,
                "seed": make_population_seed(project_seed, pid),
            }
        )
    return out


def _plan_trait_runs(
    config: dict[str, Any],
    spec: dict[str, Any],
    populations: list[dict[str, Any]],
    project_seed: int,
) -> list[dict[str, Any]]:
    by_name = {p["name"]: p for p in populations}
    all_names = [p["name"] for p in populations]
    out = []
    for entry in spec.get("traits", []):
        set_name = entry.get("name") or "trait_set"
        over = entry.get("over") or all_names
        defaults = dict(entry.get("defaults", {}))
        replicates = int(entry.get("replicates", 1))
        for params in _expand_grid(defaults, entry.get("grid", {})):
            params_json = canonical_json(params)
            tps = make_trait_param_set_id(params_json)
            for pop_name in over:
                if pop_name not in by_name:
                    raise SystemExit(f"trait set {set_name!r} references unknown population {pop_name!r}")
                pid = by_name[pop_name]["population_id"]
                for replicate in range(1, replicates + 1):
                    run_id = make_trait_run_id(pid, tps, replicate)
                    out.append(
                        {
                            "set_name": set_name,
                            "population_name": pop_name,
                            "population_id": pid,
                            "params": params,
                            "params_json": params_json,
                            "replicate": replicate,
                            "trait_run_id": run_id,
                            "seed": make_trait_seed(project_seed, run_id),
                            # Nested two-level layout: trait runs live under their population,
                            # matching the agreed bundle structure populations/<id>/traits/<trait_run_id>/.
                            "output_dir": ps.population_dir(config, pid) / "traits" / run_id,
                        }
                    )
    return out


def _expand_grid(defaults: dict[str, Any], grid: dict[str, Any]) -> list[dict[str, Any]]:
    keys = list(grid)
    values = [grid[k] if isinstance(grid[k], list) else [grid[k]] for k in keys]
    combos = itertools.product(*values) if keys else [()]
    out = []
    for combo in combos:
        params = dict(defaults)
        params.update(dict(zip(keys, combo)))
        out.append(params)
    return out


# --- execution ------------------------------------------------------------------

def _generate_population(config: dict[str, Any], pop: dict[str, Any]) -> None:
    pid = pop["population_id"]
    pop_dir = ps.population_dir(config, pid)
    pop_dir.mkdir(parents=True, exist_ok=True)
    log_path = configured_path(config, "logs_dir") / "populations" / f"{pid}.jsonl"
    append_jsonl(log_path, {"event": "population_started", "population_id": pid, "seed": pop["seed"]})
    command = _script_command(config) + [
        "--stage", "population",
        "--params-json", pop["params_json"],
        "--seed", str(pop["seed"]),
        "--population-id", pid,
        "--population-dir", str(pop_dir),
        "--log-path", str(log_path),
    ]
    result = subprocess.run(command, check=False)
    if result.returncode != 0:
        append_jsonl(log_path, {"event": "population_failed", "population_id": pid, "exit_code": result.returncode})
        raise SystemExit(f"Population simulator failed for {pid} (exit {result.returncode})")
    ps.finalize_population(config, pid, params=pop["params"], seed=pop["seed"], dgp_mode=pop["params"].get("dgp_mode"))
    append_jsonl(log_path, {"event": "population_finished", "population_id": pid})


def _run_trait(config: dict[str, Any], tr: dict[str, Any]) -> int:
    pid = tr["population_id"]
    output_dir = tr["output_dir"]
    output_dir.mkdir(parents=True, exist_ok=True)
    log_path = configured_path(config, "logs_dir") / "trait_runs" / f"{tr['trait_run_id']}.jsonl"
    append_jsonl(
        log_path,
        {"event": "trait_run_started", "trait_run_id": tr["trait_run_id"], "population_id": pid, "seed": tr["seed"]},
    )
    command = _script_command(config) + [
        "--stage", "trait",
        "--params-json", tr["params_json"],
        "--seed", str(tr["seed"]),
        "--population-id", pid,
        "--population-pickle", str(ps.population_pickle_path(config, pid)),
        "--trait-run-id", tr["trait_run_id"],
        "--output-dir", str(output_dir),
        "--log-path", str(log_path),
    ]
    result = subprocess.run(command, check=False)
    append_jsonl(
        log_path,
        {"event": "trait_run_finished", "trait_run_id": tr["trait_run_id"], "exit_code": result.returncode},
    )
    return int(result.returncode)


def _script_command(config: dict[str, Any]) -> list[str]:
    simulator = config["simulator"]
    python = simulator.get("python_executable", "python")
    return [python, simulator["script"]]


def format_summary(summary: dict[str, Any]) -> str:
    lines = []
    verb = "PLANNED (dry run)" if summary.get("dry_run") else "RAN"
    lines.append(f"{verb} local two-stage generation")
    lines.append(f"  populations: {len(summary['populations'])}")
    for p in summary["populations"]:
        lines.append(f"    [{p['status']:9s}] {p['name']}  {p['population_id']}")
    lines.append(f"  trait runs: {len(summary['trait_runs'])}")
    for t in summary["trait_runs"]:
        status = t["status"]
        lines.append(f"    [{status:9s}] {t['trait_run_id']}  (pop={t['population_name']})")
    if summary.get("generation_manifest"):
        lines.append(f"  generation manifest: {summary['generation_manifest']}")
    return "\n".join(lines) + "\n"
