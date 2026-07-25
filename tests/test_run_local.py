from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

from simmgr import population_store as ps
from simmgr.run_local import run_local

# A minimal fake two-stage simulator: exercises the run_local orchestration + reuse logic
# without depending on popstatgensim. Population stage writes a pickle + truth; trait stage
# writes a phenotype + truth.
_FAKE_SIMULATOR = textwrap.dedent(
    """
    import argparse, json, pickle
    from pathlib import Path
    p = argparse.ArgumentParser()
    p.add_argument("--stage"); p.add_argument("--params-json"); p.add_argument("--seed")
    p.add_argument("--log-path")
    p.add_argument("--population-id"); p.add_argument("--population-dir")
    p.add_argument("--population-pickle"); p.add_argument("--trait-run-id"); p.add_argument("--output-dir")
    a = p.parse_args()
    if a.stage == "population":
        d = Path(a.population_dir); d.mkdir(parents=True, exist_ok=True)
        with (d / "population.pkl").open("wb") as f:
            pickle.dump({"seed": a.seed, "params": a.params_json}, f)
        params = json.loads(a.params_json)
        (d / "truth.json").write_text(json.dumps(
            {"population_id": a.population_id, "N": params.get("N", 10),
             "M": params.get("M"), "dgp_mode": params.get("dgp_mode", "stylized")}))
    else:
        d = Path(a.output_dir); d.mkdir(parents=True, exist_ok=True)
        (d / "phenotype.tsv").write_text("iid\\ty\\n0\\t0.0\\n")
        (d / "truth.json").write_text(json.dumps({"seed": a.seed, "trait_run_id": a.trait_run_id}))
    """
)


def _setup(tmp_path: Path) -> Path:
    script = tmp_path / "fake_sim.py"
    script.write_text(_FAKE_SIMULATOR, encoding="utf-8")
    config = tmp_path / "project_config.yaml"
    config.write_text(
        textwrap.dedent(
            f"""
            project_name: t
            project_root: {tmp_path}
            simulator:
              script: {script}
              python_executable: {sys.executable}
            randomness:
              project_seed: 999
            paths:
              logs_dir: logs
              outputs_dir: outputs
              populations_dir: populations
            """
        ),
        encoding="utf-8",
    )
    return config


def _spec(tmp_path: Path, name: str, h2_values, num_variants: int = 1000) -> Path:
    spec = tmp_path / f"{name}.yaml"
    spec.write_text(
        textwrap.dedent(
            f"""
            populations:
              - name: p1
                params: {{dgp_mode: stylized, N: 100, M: {num_variants}}}
            traits:
              - name: sweep
                over: [p1]
                defaults: {{trait_name: y}}
                grid: {{h2: {list(h2_values)}}}
                replicates: 1
            """
        ),
        encoding="utf-8",
    )
    return spec


def test_run_local_generates_population_and_trait_runs(tmp_path) -> None:
    config = _setup(tmp_path)
    summary = run_local(config, _spec(tmp_path, "s", [0.2, 0.5]))
    assert len(summary["populations"]) == 1
    assert summary["populations"][0]["status"] == "generated"
    assert len(summary["trait_runs"]) == 2
    assert all(t["status"] == "succeeded" for t in summary["trait_runs"])
    # Both trait runs sit under the one population id.
    pid = summary["populations"][0]["population_id"]
    assert all(t["population_id"] == pid for t in summary["trait_runs"])
    assert all(t["trait_run_id"].startswith(pid + "_") for t in summary["trait_runs"])


def test_changing_a_trait_param_reuses_the_population(tmp_path) -> None:
    config = _setup(tmp_path)
    first = run_local(config, _spec(tmp_path, "s1", [0.2]))
    pid = first["populations"][0]["population_id"]
    pkl = ps.population_pickle_path({"project_root": str(tmp_path), "paths": {"populations_dir": "populations"}}, pid)
    mtime_before = pkl.stat().st_mtime_ns

    # Different trait grid -> new trait runs, but the SAME population must be reused untouched.
    second = run_local(config, _spec(tmp_path, "s2", [0.8]))
    assert second["populations"][0]["status"] == "reused"
    assert second["populations"][0]["population_id"] == pid
    assert pkl.stat().st_mtime_ns == mtime_before  # not regenerated
    assert second["trait_runs"][0]["trait_run_id"] != first["trait_runs"][0]["trait_run_id"]


def test_changing_a_population_param_generates_a_new_population(tmp_path) -> None:
    config = _setup(tmp_path)
    first = run_local(config, _spec(tmp_path, "s1", [0.5], num_variants=1000))
    second = run_local(config, _spec(tmp_path, "s2", [0.5], num_variants=2000))
    assert first["populations"][0]["population_id"] != second["populations"][0]["population_id"]
    assert second["populations"][0]["status"] == "generated"


def test_generation_manifest_is_emitted(tmp_path) -> None:
    config = _setup(tmp_path)
    summary = run_local(config, _spec(tmp_path, "s", [0.2, 0.5]))
    assert "generation_manifest" in summary
    manifest = json.loads(Path(summary["generation_manifest"]).read_text())

    assert len(manifest["populations"]) == 1
    pop = manifest["populations"][0]
    assert pop["paradigm"] == "B"
    assert pop["pop_alias"].startswith("simB")
    assert pop["N"] == 100
    assert pop["population_pkl"] is not None
    # sample_list: 2-column headerless FID<TAB>IID (h2est reads IID from column 2)
    sample_lines = Path(pop["sample_list"]).read_text().splitlines()
    assert len(sample_lines) == 100
    alias = pop["pop_alias"]
    assert sample_lines[0] == f"{alias}\t{alias}_1"
    assert all(line.split("\t") == [alias, f"{alias}_{i}"] for i, line in enumerate(sample_lines, start=1))
    # bundle-dependent pointers absent on a pre-bundle run -> null, not a crash
    assert pop["genotypes"] is None
    assert pop["ibd_pairs_tsv"] is None

    assert len(pop["trait_runs"]) == 2
    tr = pop["trait_runs"][0]
    assert tr["replicate"] == 1
    assert tr["trait_param_hash"].startswith("t_")
    assert tr["pheno_tsv"] is not None and tr["trait_truth_json"] is not None


def test_dry_run_plans_without_executing(tmp_path) -> None:
    config = _setup(tmp_path)
    summary = run_local(config, _spec(tmp_path, "s", [0.2, 0.5]), dry_run=True)
    assert summary["populations"][0]["status"] == "planned"
    assert all(t["status"] == "planned" for t in summary["trait_runs"])
    # Nothing was materialized.
    assert not (tmp_path / "populations").exists()
    assert not (tmp_path / "outputs").exists()
