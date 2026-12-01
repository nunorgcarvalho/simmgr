"""A toy simulator-like tool that implements the simmgr protocol and imports nothing from simmgr.

Its study is ``{"population": {"n": ..., "seed": ...}, "cohorts": [{"name": ..., "size": ...}],
"estimators": [name, ...]}``. It plans one population, one cohort per cohort entry
(parent: the population) and one estimate per (cohort, estimator) (parent: the cohort).
"""

from __future__ import annotations

import json
from pathlib import Path


class FakeTool:
    name = "faketool"

    def kinds(self):
        return {
            "population": {"schema": "faketool.population/1", "behavior": 1, "cost": "heavy", "packing": "one_per_job",
                           "replicate_path": "population.replicate"},
            "cohort": {"schema": "faketool.cohort/1", "behavior": 1},
            "estimate": {"schema": "faketool.estimate/1", "behavior": 2, "cost": "heavy", "packing": "one_per_job"},
        }

    def complete(self, study):
        pop = dict(study.get("population", {}))
        pop.setdefault("n", 100)
        pop.setdefault("seed", 1)
        pop.setdefault("replicate", 0)
        cohorts = [{"size": 10, **c} for c in study.get("cohorts", [{"name": "all"}])]
        estimators = list(study.get("estimators", ["mean"]))
        return {"schema": "faketool.study/1", "population": pop, "cohorts": cohorts, "estimators": estimators}

    def plan(self, study):
        requests = [{"local_name": "pop", "kind": "population", "spec": study["population"]}]
        for cohort in study["cohorts"]:
            cname = f"cohort:{cohort['name']}"
            requests.append({"local_name": cname, "kind": "cohort", "spec": cohort, "inputs": {"population": "pop"}})
            for est in study["estimators"]:
                requests.append({
                    "local_name": f"estimate:{cohort['name']}:{est}",
                    "kind": "estimate",
                    "spec": {"estimator": est},
                    "inputs": {"cohort": cname},
                })
        return requests

    def run(self, kind, spec, inputs, out, ctx):
        Path(out).mkdir(parents=True, exist_ok=True)
        (Path(out) / "result.json").write_text(json.dumps({"kind": kind, "spec": spec, "inputs": sorted(inputs)}))
        ctx.event("fake_finished", kind=kind)

    def features(self, kind, spec):
        return {"n": float(spec.get("n", 1))}


tool = FakeTool()
