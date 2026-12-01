"""A synthetic registry of 100,000 nodes answers a tree request within one second once loaded (design 7.2).

Building and loading that registry takes a while, so the test runs only when SIMMGR_DASH_SCALE is set
(to the number of nodes wanted, or 1 for the design's 100,000); the suite runs a 5,000-node version.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from simmgr.dash import tree
from simmgr.dash.projects import Projects

import synthetic


def build_and_time(root: Path, n_nodes: int) -> dict:
    # nodes = pops * (1 + 10 * (1 + 4)) = 51 per population
    pops = max(1, n_nodes // 51)
    t = time.perf_counter()
    info = synthetic.build(root, n_pops=pops, traits_per_pop=10, measures_per_trait=4, files=False, seed=11)
    built = time.perf_counter() - t
    project = Projects.from_roots([info["root"]], live=False).get(root.name)
    t = time.perf_counter()
    view = project.view()
    view.node_stats()
    loaded = time.perf_counter() - t
    timings = {}
    for preset in tree.PRESETS:
        cache: dict = {}
        t = time.perf_counter()
        root_level = tree.level(view, by=preset["by"], unit=preset["unit"], unit_cache=cache)
        first = time.perf_counter() - t
        key = root_level["children"][0]["key"]
        t = time.perf_counter()
        tree.level(view, by=preset["by"], unit=preset["unit"], path=[key], unit_cache=cache)
        second = time.perf_counter() - t
        timings[preset["name"]] = (round(first, 3), round(second, 3))
    t = time.perf_counter()
    filtered = tree.level(view, by=["kind"], where="status=failed and kind=measure")
    timings["filtered"] = round(time.perf_counter() - t, 3)
    return {"nodes": info["nodes"], "studies": info["studies"], "attempts": info["attempts"], "build_s": round(built, 1),
            "load_s": round(loaded, 2), "tree_s": timings, "filtered_total": filtered["here"]["counts"]["total"]}


def _size() -> int:
    value = os.environ.get("SIMMGR_DASH_SCALE")
    if not value:
        return 5000
    return 100_000 if value == "1" else int(value)


def test_tree_within_one_second_once_loaded(tmp_path: Path) -> None:
    result = build_and_time(tmp_path / "big", _size())
    print(json.dumps(result))
    for name, value in result["tree_s"].items():
        worst = max(value) if isinstance(value, tuple) else value
        assert worst < 1.0, (name, result)
