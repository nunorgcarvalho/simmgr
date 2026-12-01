#!/usr/bin/env python
"""A toy simulator that is not popstatgensim: a Gaussian random walk with a drift.

It speaks the command-line protocol of ``simmgr.subprocess_tool.SubprocessTool`` (and imports
nothing from simmgr). A study is ``{"walk": {"steps", "sd", "drift", "seed", "replicate"},
"statistics": [name, ...]}``; it plans one ``walk`` node (the path, as ``path.tsv``) and one
``summary`` node per statistic (one measurement record, as ``records.jsonl``).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

STATISTICS = {
    "mean": lambda xs: sum(xs) / len(xs),
    "last": lambda xs: xs[-1],
    "max": max,
    "min": min,
}


def complete(study: dict) -> dict:
    walk = {"steps": 100, "sd": 1.0, "drift": 0.0, "seed": 1, "replicate": 0, **study.get("walk", {})}
    if walk["steps"] < 1:
        raise SystemExit("walk.steps must be at least 1")
    statistics = list(study.get("statistics", ["mean", "last"]))
    unknown = [s for s in statistics if s not in STATISTICS]
    if unknown:
        raise SystemExit(f"unknown statistics {unknown}; known: {sorted(STATISTICS)}")
    return {"walk": walk, "statistics": statistics}


def plan(study: dict) -> list[dict]:
    out = [{"local_name": "walk", "kind": "walk", "spec": study["walk"], "inputs": {}}]
    for stat in study["statistics"]:
        out.append({"local_name": f"summary:{stat}", "kind": "summary", "spec": {"statistic": stat}, "inputs": {"walk": "walk"}})
    return out


KINDS = {
    "walk": {"schema": "toywalk.walk/1", "behavior": 1, "replicate_path": "walk.replicate"},
    "summary": {"schema": "toywalk.summary/1", "behavior": 1},
}


def run_walk(spec: dict, out: Path) -> None:
    digest = hashlib.sha256(f"{spec['seed']}:{spec['replicate']}".encode()).hexdigest()
    rng = random.Random(int(digest[:12], 16))
    x, path = 0.0, []
    for _ in range(spec["steps"]):
        x += spec["drift"] + rng.gauss(0.0, spec["sd"])
        path.append(x)
    (out / "path.tsv").write_text("".join(f"{i}\t{v!r}\n" for i, v in enumerate(path)))
    (out / "summary.json").write_text(json.dumps({"steps": len(path)}))
    print(json.dumps({"event": "walked", "steps": len(path)}))


def run_summary(spec: dict, inputs: dict[str, Path], out: Path) -> None:
    path = [float(line.split("\t")[1]) for line in (inputs["walk"] / "path.tsv").read_text().splitlines()]
    value = STATISTICS[spec["statistic"]](path)
    record = {"schema": "toywalk.measurement/1", "id": spec["statistic"], "value": value, "n": len(path)}
    (out / "records.jsonl").write_text(json.dumps(record) + "\n")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="toy_walk")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("kinds", "complete", "plan"):
        sub.add_parser(name)
    run = sub.add_parser("run")
    run.add_argument("--kind", required=True)
    run.add_argument("--spec", required=True)
    run.add_argument("--input", action="append", default=[])
    run.add_argument("--out", required=True)
    args = parser.parse_args(argv)
    if args.command == "kinds":
        print(json.dumps(KINDS))
    elif args.command == "complete":
        print(json.dumps(complete(json.load(sys.stdin))))
    elif args.command == "plan":
        print(json.dumps(plan(json.load(sys.stdin))))
    else:
        spec = json.loads(Path(args.spec).read_text())
        inputs = {name: Path(path) for name, _, path in (item.partition("=") for item in args.input)}
        out = Path(args.out)
        if args.kind == "walk":
            run_walk(spec, out)
        else:
            run_summary(spec, inputs, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
