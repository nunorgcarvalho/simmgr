#!/usr/bin/env python
"""Two-stage demo simulator (stylized / mode-B, neutral population).

Implements the simmgr two-stage subprocess contract (see simmgr/run_local.py):

  --stage population : build a from-scratch popstatgensim.Population, forward-simulate,
                       and PICKLE it (+ population-level truth). No trait here.
  --stage trait      : LOAD the pickled population, reseed the RNG, draw ONE trait over it,
                       and emit the phenotype + per-individual genetic values + trait truth.

This is the vertical-slice proof that a trait can be generated over a saved population
without ever rebuilding the population. It is deliberately neutral (random mating, no
assortative mating / vertical transmission); those are a later increment.
"""
from __future__ import annotations

import argparse
import json
import pickle
import time
import traceback
from pathlib import Path


def _log(path: Path, event: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(event, sort_keys=True) + "\n")


def stage_population(args, params: dict) -> int:
    import numpy as np
    import popstatgensim as psgs

    log_path = Path(args.log_path)
    n = int(params.get("N", 500))
    m = int(params.get("M", params.get("num_variants", 1000)))
    generations = int(params.get("generations", 1))
    keep_past = int(params.get("keep_past_generations", 1))

    _log(log_path, {"event": "simulator_progress", "stage": "population", "N": n, "M": m, "generations": generations})
    pop = psgs.Population(n, m, params={"keep_past_generations": keep_past}, seed=int(args.seed))
    pop.simulate_generations(generations)

    pop_dir = Path(args.population_dir)
    pop_dir.mkdir(parents=True, exist_ok=True)
    with (pop_dir / "population.pkl").open("wb") as handle:
        pickle.dump(pop, handle, protocol=pickle.HIGHEST_PROTOCOL)

    truth = {
        "N": n,
        "M": m,
        "generations": generations,
        "keep_past_generations": keep_past,
        "mean_allele_freq": float(np.mean(pop.p)),
        "dgp_mode": params.get("dgp_mode", "stylized"),
        "mating": "random",
    }
    (pop_dir / "truth.json").write_text(json.dumps(truth, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _log(log_path, {"event": "simulator_progress", "stage": "population", "status": "pickled", "dir": str(pop_dir)})
    return 0


def stage_trait(args, params: dict) -> int:
    import numpy as np
    import popstatgensim as psgs

    log_path = Path(args.log_path)
    # RNG determinism does NOT travel with the pickle: reseed with the trait seed so the
    # trait draw is reproducible and independent of the (fixed) population.
    np.random.seed(int(args.seed))
    with Path(args.population_pickle).open("rb") as handle:
        pop = pickle.load(handle)

    trait_name = str(params.get("trait_name", "y"))
    h2 = float(params.get("h2", 0.5))
    m_causal = int(params.get("m_causal", max(1, pop.M // 2)))
    var_a_par_frac = float(params.get("var_A_par_frac", 0.25))
    r = float(params.get("r", 0.1))

    _log(log_path, {"event": "simulator_progress", "stage": "trait", "trait_name": trait_name, "h2": h2, "M_causal": m_causal})
    effects = psgs.traits.generate_genetic_effects(
        var_A=h2,
        var_A_par=max(0.0, var_a_par_frac * h2),
        r=r,
        M=pop.M,
        M_causal=m_causal,
        force_var=True,
        G=pop.G,
        G_par=pop.get_Gpar(),
    )
    pop.add_trait(
        name=trait_name,
        effects={"A": effects["A"], "A_par": effects["A_par"]},
        var_Eps=max(0.01, 1 - h2),
    )
    trait = pop.traits[trait_name]

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    y = np.asarray(trait.y).ravel()
    comps = {k: np.asarray(v).ravel() for k, v in trait.y_.items()}
    # Per-individual phenotype + genetic-value decomposition (simulated; the scoring target).
    with (out_dir / "phenotype.tsv").open("w", encoding="utf-8") as handle:
        handle.write("iid\ty\n")
        for i, val in enumerate(y):
            handle.write(f"{i}\t{val}\n")
    comp_keys = list(comps)
    with (out_dir / "genetic_values.tsv").open("w", encoding="utf-8") as handle:
        handle.write("iid\t" + "\t".join(comp_keys) + "\n")
        for i in range(len(y)):
            handle.write(str(i) + "\t" + "\t".join(str(comps[k][i]) for k in comp_keys) + "\n")

    eff_a = trait.effects["A"]
    truth = {
        "trait_name": trait_name,
        "population_id": args.population_id,
        "trait_run_id": args.trait_run_id,
        "requested_h2": h2,
        "realized_h2_additive_variance": float(trait.get_h2(method="additive_variance")),
        "M_causal": int(getattr(eff_a, "M_causal", m_causal)),
        "causal_indices": np.asarray(eff_a.j_causal).tolist(),
        "effects_standardized": np.asarray(eff_a.effects_standardized).tolist(),
        "component_variances": {k: float(np.var(v)) for k, v in comps.items()},
    }
    (out_dir / "truth.json").write_text(json.dumps(truth, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    _log(log_path, {"event": "simulator_progress", "stage": "trait", "status": "emitted", "dir": str(out_dir)})
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", required=True, choices=["population", "trait"])
    parser.add_argument("--params-json", required=True)
    parser.add_argument("--seed", required=True, type=int)
    parser.add_argument("--log-path", required=True)
    # population stage
    parser.add_argument("--population-id")
    parser.add_argument("--population-dir")
    # trait stage
    parser.add_argument("--population-pickle")
    parser.add_argument("--trait-run-id")
    parser.add_argument("--output-dir")
    args = parser.parse_args()

    params = json.loads(args.params_json)
    log_path = Path(args.log_path)
    start = time.time()
    try:
        code = stage_population(args, params) if args.stage == "population" else stage_trait(args, params)
    except Exception as exc:  # noqa: BLE001 - report and fail nonzero
        _log(log_path, {"event": "simulator_error", "stage": args.stage, "error": str(exc), "traceback": traceback.format_exc()})
        return 1
    _log(log_path, {"event": "simulator_done", "stage": args.stage, "elapsed_seconds": time.time() - start, "exit_code": code})
    return code


if __name__ == "__main__":
    raise SystemExit(main())
