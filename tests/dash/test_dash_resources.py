"""The resources and results pages (design 4.5, 4.6): verdict counts equal the plans' assessment files, the
suggested config block is valid YAML whose numbers a stated formula reproduces, a kind with failures is
marked "at least", and records and error rows add up by kind and by group."""

from __future__ import annotations

import csv
import math
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
import yaml

from simmgr import status as st
from simmgr.dash import overview, validate
from simmgr.dash.projects import Projects
from simmgr.dash.resources import SMALL_SAMPLE, ceiling, resources
from simmgr.resources import round_ram_gb, round_time_minutes

import synthetic

PILOT = Path("/n/scratch/users/n/nur479/psgw_pilot/project")
PILOT_FILE = Path("/n/scratch/users/n/nur479/dash_sidecars/dashboard.yaml")


def assessment_counts(plans_dir: Path) -> dict[str, Counter]:
    """Verdict counts per node kind straight from every plan's resource_assessment.tsv (node rows)."""
    out: dict[str, Counter] = {}
    for path in sorted(plans_dir.glob("*/resource_assessment.tsv")):
        with path.open() as handle:
            for row in csv.DictReader(handle, delimiter="\t"):
                if row.get("row_type") == "group":
                    continue
                out.setdefault(row["kind"], Counter())[row.get("verdict") or "unknown"] += 1
    return out


def check_page(project, page: dict) -> None:
    assert validate.errors("resources", {**project.freshness(), **page}) == []
    want = assessment_counts(Path(project.config["project_root"]) / "plans")
    # each node once, by its latest real attempt; the rows of earlier attempts apart; together, every row
    got = {k["kind"]: Counter(k["verdicts"]) + Counter(k["earlier_verdicts"]) for k in page["kinds"]
           if k["verdicts"] or k["earlier_verdicts"]}
    assert got == want
    assert Counter(page["verdicts"]) + Counter(page["earlier_verdicts"]) == sum(want.values(), Counter())
    view = project.view()
    for k in page["kinds"]:
        nodes = [n for n, info in view.facts.nodes.items() if info["kind"] == k["kind"]]
        assert sum(k["verdicts"].values()) <= len(nodes)
        latest = Counter(view.facts.verdict(view.latest_attempt(n)["attempt_id"]) or "unknown" for n in nodes
                         if view.latest_attempt(n) and view.latest_attempt(n)["attempt_id"] in view.facts.assessment)
        assert Counter(k["verdicts"]) == latest
    block = yaml.safe_load(page["suggested_yaml"])  # valid YAML for a project config
    for kind in page["kinds"]:
        s = kind["suggestion"]
        if s is None:
            continue
        assert block["resources"]["kinds"][kind["kind"]] == {k: v for k, v in
                                                            (("time_minutes", s["time_minutes"]), ("ram_gb", s["ram_gb"])) if v is not None}
        f = page["factors"]
        if s["p95_time_minutes"] is not None:
            assert s["time_minutes"] >= s["p95_time_minutes"] - 1e-9
            expected = min(round_time_minutes(s["p95_time_minutes"] * f["time"], f["min_time_minutes"]), page["ceiling"]["time_minutes"])
            assert s["next_time_minutes"] == expected
        if s["p95_ram_gb"] is not None:
            expected = min(round_ram_gb(s["p95_ram_gb"] * f["ram"], f["min_ram_gb"]), page["ceiling"]["ram_gb"])
            assert s["next_ram_gb"] == expected


def test_synthetic_resources_page(tmp_path: Path) -> None:
    info = synthetic.build(tmp_path / "proj", n_pops=4, traits_per_pop=3, measures_per_trait=3, seed=5)
    project = Projects.from_roots([info["root"]], live=False).get("proj")
    page = resources(project, project.view())
    check_page(project, page)
    assert any(k["suggestion"] for k in page["kinds"])


@pytest.mark.skipif(not PILOT_FILE.exists(), reason="the pilot project is not on this machine")
def test_pilot_resources_page_equals_the_assessment_files() -> None:
    project = Projects.from_file(str(PILOT_FILE), live=False).get("psgw_pilot")
    page = resources(project, project.view())
    check_page(project, page)
    assert sum(page["verdicts"].values()) + sum(page["earlier_verdicts"].values()) == \
        sum(sum(c.values()) for c in assessment_counts(PILOT / "plans").values())



def test_the_formula_on_known_observations(tmp_path: Path) -> None:
    """A kind with 25 succeeded attempts uses the 95th percentile; one with 5 uses the maximum; a failure sets a floor."""
    import sqlite3

    info = synthetic.build(tmp_path / "proj", n_pops=4, traits_per_pop=3, measures_per_trait=3, seed=5)
    with sqlite3.connect(info["db"]) as conn:
        conn.execute("DELETE FROM attempts")
        conn.execute("UPDATE nodes SET status = 'ready', attempt_count = 0")
        pops = [r[0] for r in conn.execute("SELECT id FROM nodes WHERE kind = 'population' ORDER BY id")]
        traits = [r[0] for r in conn.execute("SELECT id FROM nodes WHERE kind = 'traits' ORDER BY id")]
        measures = [r[0] for r in conn.execute("SELECT id FROM nodes WHERE kind = 'measure' ORDER BY id")]
        assert len(measures) >= 25
        times = [3.0 + i for i in range(25)]  # minutes
        rams = [0.5 + 0.2 * i for i in range(25)]
        columns = ("attempt_id, node_id, attempt, status, plan_id, group_id, array_id, allocated_time_minutes, allocated_ram_gb, "
                   "allocated_cpus, elapsed_seconds, max_rss_gb, max_rss_source, created_at, updated_at")

        def put(node: str, status: str, minutes: float, ram: float, source: str = "worker", alloc_t: int = 60, alloc_r: float = 32.0):
            conn.execute(f"INSERT INTO attempts({columns}) VALUES ({','.join('?' * 15)})",
                         (f"{node}_a1", node, 1, status, "plan_001", "g", "array_001", alloc_t, alloc_r, 1, minutes * 60, ram,
                          source, synthetic.NOW, synthetic.NOW))
            conn.execute("UPDATE nodes SET status = ? WHERE id = ?", (status, node))
        for node, t, r in zip(measures[:25], times, rams):
            put(node, st.SUCCEEDED, t, r)
        for node, t, r in zip(traits[:5], [1.0, 2.0, 3.0, 4.0, 9.0], [1.0, 1.5, 2.0, 2.5, 3.0]):
            put(node, st.SUCCEEDED, t, r, source="group_peak")
        put(pops[0], st.SUCCEEDED, 2.0, 1.0)
        put(pops[1], st.FAILED_OOM, 1.0, 8.0, alloc_r=8.0)
        conn.commit()
    project = Projects.from_roots([info["root"]], live=False).get("proj")
    page = resources(project, project.view())
    by = {k["kind"]: k["suggestion"] for k in page["kinds"]}
    m = by["measure"]
    assert 25 >= SMALL_SAMPLE
    assert m["statistic_time"] == "p95" and m["n"] == 25
    assert m["p95_time_minutes"] == pytest.approx(np.percentile(times, 95), abs=1e-4)
    assert m["p95_ram_gb"] == pytest.approx(np.percentile(rams, 95), abs=1e-4)
    assert m["time_minutes"] == pytest.approx(math.ceil(m["p95_time_minutes"] * 10 - 1e-9) / 10)
    t = by["traits"]  # five observations: the maximum, and memory is a group peak, an upper bound
    assert t["statistic_time"] == "max" and t["p95_time_minutes"] == 9.0
    assert t["ram_upper_bound"] is True and t["p95_ram_gb"] == 3.0
    assert any("group peak" in w for w in t["warnings"])
    p = by["population"]  # one success at 1 GB and one out of memory at 8 GB: at least the failed allocation
    assert p["at_least_ram"] is True and p["p95_ram_gb"] == 8.0 and p["ram_gb"] == 8.0 and p["statistic_ram"] == "failed allocation"
    assert p["at_least_time"] is False
    check_page(project, page)


def test_untrusted_memory_is_left_out(tmp_path: Path) -> None:
    """A Slurm figure of a task shorter than twice the sampling interval is drawn as not trusted and
    used neither in the suggestion nor as the largest peak (design 4.5)."""
    import sqlite3

    from simmgr.dash.overview import summary

    info = synthetic.build(tmp_path / "proj", n_pops=2, traits_per_pop=1, measures_per_trait=1, seed=5)
    with sqlite3.connect(info["db"]) as conn:
        conn.execute("DELETE FROM attempts")
        pops = [r[0] for r in conn.execute("SELECT id FROM nodes WHERE kind = 'population' ORDER BY id")]
        columns = ("attempt_id, node_id, attempt, status, plan_id, group_id, allocated_time_minutes, allocated_ram_gb, "
                   "allocated_cpus, elapsed_seconds, max_rss_gb, max_rss_source, created_at, updated_at")
        rows = [(pops[0], 600.0, 2.0, "slurm"), (pops[1], 5.0, 9.0, "slurm")]  # the second ran 5 s: not a measurement
        for node, seconds, ram, source in rows:
            conn.execute(f"INSERT INTO attempts({columns}) VALUES ({','.join('?' * 14)})",
                         (f"{node}_a1", node, 1, st.SUCCEEDED, "plan_001", "g", 60, 16.0, 1, seconds, ram, source,
                          synthetic.NOW, synthetic.NOW))
            conn.execute("UPDATE nodes SET status = 'succeeded' WHERE id = ?", (node,))
        conn.commit()
    project = Projects.from_roots([info["root"]], live=False).get("proj")
    view = project.view()
    page = resources(project, view)
    pop = next(k for k in page["kinds"] if k["kind"] == "population")
    trust = {pt["node"]: pt["max_rss_trusted"] for pt in pop["points"]}
    assert trust == {pops[0]: True, pops[1]: False} and page["untrusted_memory"] == 1
    assert pop["suggestion"]["p95_ram_gb"] == 2.0 and pop["suggestion"]["n_ram"] == 1
    assert summary(project, view, None)["used"]["largest_peak_gb"] == 2.0


def test_ceiling_comes_from_the_configuration(tmp_path: Path) -> None:
    assert ceiling({}) == {"time_minutes": 540, "ram_gb": 128, "source": "default"}
    c = ceiling({"dashboard": {"limits": {"time_hours": 4, "ram_gb": 64}}})
    assert c["time_minutes"] == 240 and c["ram_gb"] == 64
    info = synthetic.build(tmp_path / "proj", n_pops=2, traits_per_pop=2, measures_per_trait=2, seed=5)
    project = Projects.from_roots([info["root"]], live=False).get("proj")
    project.config["resources"]["max_job_time_minutes"] = 720
    project.config["resources"]["max_ram_gb"] = 128
    page = resources(project, project.view())
    assert "max_job_time_minutes" in page["ceiling_notice"] and "max_ram_gb" not in page["ceiling_notice"]
    assert yaml.safe_load(page["ceiling_yaml"]) == {"resources": {"max_job_time_minutes": 540}}
    assert "max_job_time_minutes" not in page["suggested_yaml"]  # never inside the suggestion
    project.config["resources"]["max_job_time_minutes"] = 540
    assert resources(project, project.view())["ceiling_notice"] is None


def test_results_add_up_by_kind_and_group(tmp_path: Path) -> None:
    info = synthetic.build(tmp_path / "proj", n_pops=4, traits_per_pop=3, measures_per_trait=3, seed=5)
    project = Projects.from_roots([info["root"]], live=False).get("proj")
    view = project.view()
    page = overview.results(project, view, "label.scenario", None)
    assert validate.errors("results", {**project.freshness(), **page}) == []
    assert page["by"] == "label.scenario" and page["groups"]
    for group in page["groups"]:
        assert group["nodes"] == sum(k["nodes"] for k in group["kinds"])
        assert group["done"] == sum(k["done"] for k in group["kinds"])
    by_kind = {k["kind"]: k for k in page["kinds"]}
    assert sum(k["nodes"] for k in by_kind.values()) == len(view.facts.nodes)
    # a filter narrows the groups
    narrow = overview.results(project, view, "kind", "status=succeeded")
    assert sum(g["nodes"] for g in narrow["groups"]) == sum(1 for n in view.facts.nodes if view.status(n) == st.SUCCEEDED)
    with pytest.raises(Exception):
        overview.results(project, view, "no_such_dimension", None)
