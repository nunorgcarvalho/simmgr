"""A toy tool for the artifact store and runner tests; imports nothing from simmgr.

Every spec may carry ``log`` (a file to which each run, load and cache event appends one line,
with O_APPEND so that concurrent processes interleave whole lines), ``sleep`` (seconds to
work), ``fail`` (raise), ``fail_file`` (raise while that file exists), ``use_load`` (load the parents through ``ctx.load``) and ``bad``
(write the reserved marker file). Kinds: ``pop`` (no parent), ``cohort`` (parent ``pop``),
``est`` (parent ``cohort``).
"""

from __future__ import annotations

import os
import time
from pathlib import Path


def note(path, line):
    if path:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, (line + "\n").encode())
        finally:
            os.close(fd)


class CountingTool:
    name = "counting"
    version = "counting-1"

    def kinds(self):
        return {
            "pop": {"schema": "counting.pop/1", "behavior": 1, "cost": "heavy"},
            "cohort": {"schema": "counting.cohort/1", "behavior": 1},
            "est": {"schema": "counting.est/1", "behavior": 1, "cost": "heavy", "packing": "one_per_job"},
        }

    def complete(self, study):
        return dict(study)

    def plan(self, study):
        return []

    def run(self, kind, spec, inputs, out, ctx):
        log = spec.get("log")
        note(log, f"run:{kind}:{ctx.node_id}")
        ctx.event("working", kind=kind, name="free")
        if spec.get("sleep"):
            time.sleep(spec["sleep"])
        if spec.get("fail") or (spec.get("fail_file") and os.path.exists(spec["fail_file"])):
            raise RuntimeError("the toy tool failed on purpose")
        if spec.get("use_load"):
            for artifact in inputs.values():
                ctx.load(artifact)
        if spec.get("bad"):
            (Path(out) / "artifact.json").write_text("{}")
        (Path(out) / "data.txt").write_text(f"{kind}:{sorted(inputs)}\n")
        (Path(out) / "sub").mkdir()
        (Path(out) / "sub" / "more.txt").write_text("x" * 10)
        return {"made": kind, "n_inputs": len(inputs)}

    def load(self, kind, artifact):
        note(self._log(artifact), f"load:{artifact.node_id}")
        return {"loaded": artifact.node_id}

    def _log(self, artifact):
        return os.environ.get("COUNTING_LOG")


tool = CountingTool()
