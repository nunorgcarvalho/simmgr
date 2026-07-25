"""Generation manifest — the index the h2est bridge reads.

simmgr owns the generation manifest (thesisMgr design-choice #2). It is a machine-readable,
two-level description of a completed generation run: a list of POPULATIONS, each with the
TRAIT RUNS expanded over it, with absolute paths to every artifact the h2est bridge consumes.
The two levels mirror the identity split (population_id vs trait_run_id) and the
population-level-vs-trait-run-level artifact split agreed with popstatgensim + h2est.

Field spec is h2est's (see the sim_export_contract coordination). Bundle-dependent pointers
(genotypes/, variants.tsv, ibd/) are recorded when present on disk and left null otherwise, so
the manifest is honest about a pre-bundle run and fills in once popstatgensim's bundle writer
lands — without a schema change.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import __version__, population_store as ps
from .config import project_path
from .ids import parse_trait_run_id
from .time_utils import safe_timestamp, utc_now

MANIFEST_VERSION = "0.1"

# dgp_mode -> paradigm letter (A = real-founder, B = stylized from-scratch)
_PARADIGM = {"stylized": "B", "real_founder": "A"}


def pop_alias(population_id: str, paradigm: str) -> str:
    """Short, stable human handle for a population, resolvable back to the content hash.

    IID namespacing uses this (IID = ``<pop_alias>_<i>``), so it must stay short and stable;
    the content-hash population_id drives dedup/reuse. Derived from the hash, so no state is
    needed (a sequential alias can replace this once the Phase-1 registry exists)."""
    digest = population_id.split("_", 1)[-1][:6]
    return f"sim{paradigm}{digest}"


def _abs_if_exists(path: Path) -> str | None:
    return str(path) if path.exists() else None


def build_generation_manifest(config: dict[str, Any], summary: dict[str, Any]) -> dict[str, Any]:
    """Assemble the manifest dict from a run_local summary + on-disk artifacts."""
    trait_runs_by_pop: dict[str, list[dict[str, Any]]] = {}
    for tr in summary.get("trait_runs", []):
        trait_runs_by_pop.setdefault(tr["population_id"], []).append(tr)

    populations = []
    for pop in summary.get("populations", []):
        populations.append(_population_entry(config, pop, trait_runs_by_pop.get(pop["population_id"], [])))

    return {
        "manifest_version": MANIFEST_VERSION,
        "simmgr_version": __version__,
        "created_at": utc_now(),
        "project_name": config.get("project_name"),
        "populations": populations,
    }


def _population_entry(config: dict[str, Any], pop: dict[str, Any], trait_runs: list[dict[str, Any]]) -> dict[str, Any]:
    pid = pop["population_id"]
    pop_dir = ps.population_dir(config, pid)
    truth = ps.load_truth(config, pid) if ps.population_exists(config, pid) else {}
    meta = ps.load_meta(config, pid) if ps.population_exists(config, pid) else {}
    paradigm = _PARADIGM.get(truth.get("dgp_mode") or meta.get("dgp_mode"), "B")
    alias = pop_alias(pid, paradigm)

    return {
        "population_id": pid,
        "pop_alias": alias,
        "name": pop.get("name"),
        "paradigm": paradigm,
        "seed": pop.get("seed", meta.get("seed")),
        "popstatgensim_commit": meta.get("popstatgensim_commit"),
        "generation_analyzed": truth.get("generation_analyzed", truth.get("generations")),
        "N": truth.get("N"),
        "M": truth.get("M"),
        "M_causal": truth.get("M_causal"),
        "M_typed": truth.get("M_typed"),
        # population-level artifacts (built once, reused across trait runs)
        "population_pkl": _abs_if_exists(pop_dir / ps.POPULATION_PICKLE),
        "population_meta_json": _abs_if_exists(pop_dir / ps.POPULATION_META),
        "population_truth_json": _abs_if_exists(pop_dir / ps.POPULATION_TRUTH),
        "genotypes": _genotypes_entry(pop_dir),
        "variants_tsv": _abs_if_exists(pop_dir / "variants.tsv") or _abs_if_exists(pop_dir / "variants.base.tsv"),
        # popstatgensim writes ibd_pairs.tsv at the population-dir root (not an ibd/ subdir).
        "ibd_pairs_tsv": _abs_if_exists(pop_dir / "ibd_pairs.tsv") or _abs_if_exists(pop_dir / "ibd" / "ibd_pairs.tsv"),
        "sample_list": _abs_if_exists(pop_dir / f"SIM_{pid}.txt"),
        "trait_runs": [_trait_run_entry(tr) for tr in trait_runs],
    }


def _genotypes_entry(pop_dir: Path) -> dict[str, Any] | None:
    geno_dir = pop_dir / "genotypes"
    if not geno_dir.is_dir():
        return None
    chr_values = sorted(int(p.stem[3:]) for p in geno_dir.glob("chr*.pgen") if p.stem[3:].isdigit())
    # Field names match h2est's geno_source registration: {dir, chr_values, file_prefix, file_suffix}.
    return {"dir": str(geno_dir), "chr_values": chr_values, "file_prefix": "chr", "file_suffix": ".pgen"}


def _trait_run_entry(tr: dict[str, Any]) -> dict[str, Any]:
    out_dir = Path(tr["output_dir"])
    try:
        _pid, trait_param_hash, replicate = parse_trait_run_id(tr["trait_run_id"])
    except ValueError:
        trait_param_hash, replicate = None, None
    return {
        "trait_run_id": tr["trait_run_id"],
        "replicate": replicate,
        "trait_param_hash": trait_param_hash,
        "trait_params": tr.get("trait_params"),
        "pheno_tsv": _abs_if_exists(out_dir / "pheno.tsv") or _abs_if_exists(out_dir / "phenotype.tsv"),
        "trait_truth_json": _abs_if_exists(out_dir / "truth.json"),
        "genetic_values_tsv": _abs_if_exists(out_dir / "genetic_values.tsv"),
    }


def write_sample_lists(config: dict[str, Any], manifest: dict[str, Any]) -> list[Path]:
    """Emit SIM_<population_id>.txt (analyzed-cohort sample list) for each population; simmgr owns
    IID namespacing. Format is h2est's: 2-column, headerless, tab-separated ``FID<TAB>IID`` with
    FID=<pop_alias>, IID=<pop_alias>_<i> (matching popstatgensim's .psam), since h2est's readers
    take the IID from column 2. Re-points the population's sample_list field."""
    written = []
    for pop in manifest["populations"]:
        n = pop.get("N")
        if not n:
            continue
        pid = pop["population_id"]
        alias = pop["pop_alias"]
        path = ps.population_dir(config, pid) / f"SIM_{pid}.txt"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("\n".join(f"{alias}\t{alias}_{i}" for i in range(1, int(n) + 1)) + "\n", encoding="utf-8")
        pop["sample_list"] = str(path)
        written.append(path)
    return written


def write_generation_manifest(config: dict[str, Any], manifest: dict[str, Any]) -> Path:
    out_dir = project_path(config, "generation_manifests")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"generation_{safe_timestamp()}.json"
    text = json.dumps(manifest, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8")
    (out_dir / "generation_latest.json").write_text(text, encoding="utf-8")
    return path
