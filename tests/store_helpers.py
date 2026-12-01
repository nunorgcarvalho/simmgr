from __future__ import annotations

from pathlib import Path

from simmgr.identity import Node, make_node
from simmgr.nodestore import write_node
from simmgr.tool import ToolHandle

import counting_tool


def handle() -> ToolHandle:
    return ToolHandle(counting_tool.tool)


def add(nodes_dir: Path, kind: str, spec: dict, inputs: dict | None = None) -> Node:
    info = handle().kind(kind)
    node = make_node(kind, info.schema, info.behavior, spec, inputs or {})
    write_node(nodes_dir, node)
    return node


def lines(path: Path) -> list[str]:
    return path.read_text().splitlines() if path.exists() else []


def _child(fn, args, barrier, queue):
    barrier.wait()
    queue.put(fn(*args))


def run_together(fn, args: tuple, n: int = 8, timeout: float = 120) -> list:
    """Run ``fn(*args)`` in ``n`` forked processes released at the same moment; return their results."""
    import multiprocessing as mp

    ctx = mp.get_context("fork")
    barrier, queue = ctx.Barrier(n), ctx.Queue()
    procs = [ctx.Process(target=_child, args=(fn, args, barrier, queue)) for _ in range(n)]
    for proc in procs:
        proc.start()
    results = [queue.get(timeout=timeout) for _ in procs]
    for proc in procs:
        proc.join(timeout)
    return results
