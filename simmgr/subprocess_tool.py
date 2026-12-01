"""``SubprocessTool``: the tool protocol for any command-line program (integration design, 6.2).

A sheet names a tool as ``module:object``, so a project that wants to drive a program writes a
two-line module::

    from simmgr.subprocess_tool import SubprocessTool
    tool = SubprocessTool(["python", "my_simulator.py"], name="mysim")

The program implements these commands (``<cmd>`` is the command line given to the tool). All
JSON on standard input and output is strict JSON (no NaN, string keys).

``<cmd> kinds``
    Print ``{kind: {"schema", "behavior", "cost", "packing", "replicate_path"}}`` (the last
    three optional, as in :class:`simmgr.tool.KindInfo`). Skipped when ``kinds=`` is passed
    to the constructor.
``<cmd> complete``
    Read a (partial) study from standard input, print the complete study: every default
    filled, idempotent, every path a sheet may set present.
``<cmd> plan``
    Read a complete study, print a list of ``{"local_name", "kind", "spec", "inputs"}``.
``<cmd> run --kind K --spec FILE --input NAME=DIR ... --out DIR``
    Build the artifact of one node into the directory ``DIR`` (it exists and is empty). ``FILE``
    holds the node's spec as JSON; each ``--input`` is the artifact directory of one parent.
    The program may write ``summary.json`` into ``DIR`` (the small summary kept in the
    completion marker), and may print one JSON object per line on standard output; a line with
    an ``"event"`` key is recorded in the node's event log (``{"event": "step", "i": 3}``),
    other lines are ignored. A non-zero exit status fails the node; the tail of standard error
    is the reason.
``<cmd> features --kind K`` (only with ``features=True``)
    Read the node's spec on standard input, print ``{name: number}`` for the resource model.

The program never imports simmgr, and simmgr never imports the program.
"""

from __future__ import annotations

import json
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence

from .tool import Artifact, RunContext, ToolError

STDERR_TAIL = 2000


class SubprocessTool:
    """A tool that implements the protocol by calling an external command (see the module notes)."""

    def __init__(
        self,
        command: str | Sequence[str],
        name: str | None = None,
        *,
        kinds: Mapping[str, Any] | None = None,
        features: bool = False,
        version: str | None = None,
        env: Mapping[str, str] | None = None,
        cwd: str | Path | None = None,
        timeout: float | None = None,
    ):
        self.command: list[str] = shlex.split(command) if isinstance(command, str) else [str(c) for c in command]
        if not self.command:
            raise ToolError("SubprocessTool needs a command")
        self.name = name or Path(self.command[-1]).stem
        self.version = version
        self._kinds = dict(kinds) if kinds is not None else None
        self._env = dict(env) if env is not None else None
        self._cwd = None if cwd is None else str(cwd)
        self._timeout = timeout
        if features:
            self.features = self._features  # an instance attribute: the handle sees features only then

    # -- the protocol ---------------------------------------------------------------------------

    def kinds(self) -> Mapping[str, Any]:
        if self._kinds is None:
            self._kinds = self._json_call(["kinds"], None)
        return self._kinds

    def complete(self, study: dict) -> dict:
        return self._json_call(["complete"], study)

    def plan(self, study: dict) -> list:
        return self._json_call(["plan"], study)

    def run(self, kind: str, spec: dict, inputs: Mapping[str, Artifact], out: Path, ctx: RunContext) -> None:
        with tempfile.TemporaryDirectory(prefix="simmgr-spec-") as tmp:
            spec_file = Path(tmp) / "spec.json"
            spec_file.write_text(json.dumps(spec, sort_keys=True), encoding="utf-8")
            args = ["run", "--kind", kind, "--spec", str(spec_file), "--out", str(out)]
            for name, artifact in sorted(inputs.items()):
                args += ["--input", f"{name}={artifact.path}"]
            result = self._call(args, None)
        for line in result.stdout.splitlines():
            event = _event_of(line)
            if event is not None:
                name = event.pop("event")
                ctx.event(name, **event)

    def _features(self, kind: str, spec: dict) -> dict[str, float]:
        return self._json_call(["features", "--kind", kind], spec)

    # -- plumbing -------------------------------------------------------------------------------

    def _call(self, args: list[str], stdin: Any) -> subprocess.CompletedProcess:
        argv = [*self.command, *args]
        try:
            result = subprocess.run(
                argv, input=None if stdin is None else json.dumps(stdin, sort_keys=True), capture_output=True, text=True,
                env=self._env, cwd=self._cwd, timeout=self._timeout, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ToolError(f"{self.name}: could not run `{shlex.join(argv)}`: {exc}") from exc
        if result.returncode != 0:
            tail = result.stderr.strip()[-STDERR_TAIL:]
            raise ToolError(f"{self.name}: `{shlex.join(argv[:len(self.command) + 1])}` exited {result.returncode}: {tail}")
        return result

    def _json_call(self, args: list[str], stdin: Any) -> Any:
        result = self._call(args, stdin)
        try:
            return json.loads(result.stdout)
        except ValueError as exc:
            raise ToolError(f"{self.name}: `{args[0]}` did not print JSON: {exc}") from exc


def _event_of(line: str) -> dict[str, Any] | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        obj = json.loads(line)
    except ValueError:
        return None
    return obj if isinstance(obj, dict) and isinstance(obj.get("event"), str) else None
