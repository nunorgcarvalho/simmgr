# Driving any command-line program: SubprocessTool

Code: `simmgr/subprocess_tool.py`. Toy example: `tests/toy_walk.py` (a random walk with a
drift; it imports nothing from simmgr) and `tests/toy_tool.py` (its two-line tool module).
The end-to-end test `tests/test_e2e_two_tools.py` runs the toy and popstatgensim in one project.

A sheet names a tool as `module:object`. For a program, write a module with

```python
from simmgr.subprocess_tool import SubprocessTool
tool = SubprocessTool(["python", "my_simulator.py"], name="mysim")   # features=True, version=..., env=..., timeout=...
```

The program implements (all JSON is strict, no NaN):

| command | in | out |
|---|---|---|
| `<cmd> kinds` | | `{kind: {schema, behavior, cost?, packing?, replicate_path?}}` (or pass `kinds=` to the constructor) |
| `<cmd> complete` | partial study on stdin | complete study (defaults filled, idempotent) |
| `<cmd> plan` | complete study on stdin | `[{local_name, kind, spec, inputs}]` |
| `<cmd> run --kind K --spec FILE --input NAME=DIR ... --out DIR` | spec in `FILE`, parent artifacts in the `--input` directories | the artifact, written into `DIR` |
| `<cmd> features --kind K` (only with `features=True`) | node spec on stdin | `{name: number}` |

In `run`, the program may write `summary.json` into `DIR` (kept in the completion marker) and may
print JSON lines with an `"event"` key on stdout (recorded in the node's event log). A non-zero
exit status fails the node (`failed_simulator_error`) with the tail of stderr as the reason.
Measurement records go in `records.jsonl` as for any tool (`simmgr export-results`).
Parents are not kept in memory between nodes (no `load`).
