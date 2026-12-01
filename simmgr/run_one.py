from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path
from typing import Any

from . import __version__
from . import status as st
from .canonical import canonical_json
from .flat import param_set_id
from .nodestore import read_spec
from .config import DEFAULT_GLOBAL_CONFIG, configured_path, load_project_config, registry_path
from .ids import deterministic_seed
from .logging_utils import append_jsonl
from .registry import connect, row


def run_one(
    project_config: str | Path,
    attempt_id: str,
    global_config: str | Path | None = None,
) -> int:
    config = load_project_config(project_config, global_config)
    with connect(registry_path(config)) as conn:
        attempt = row(conn, "SELECT * FROM attempts WHERE attempt_id = ?", (attempt_id,))
        if attempt is None:
            raise SystemExit(f"Attempt not found: {attempt_id}")
    spec = read_spec(configured_path(config, "nodes_dir"), attempt["node_id"])
    run = {
        "node_id": attempt["node_id"],
        "param_set_id": param_set_id(spec["params"]),
        "replicate": spec["replicate"],
        "params_json": canonical_json(spec["params"]),
    }
    params = spec["params"]
    seed = deterministic_seed(int(config.get("randomness", {}).get("project_seed", 123456)), run["node_id"])
    log_path = Path(attempt["attempt_log_path"])
    output_dir = configured_path(config, "outputs_dir") / run["node_id"] / attempt_id
    output_dir.mkdir(parents=True, exist_ok=True)
    append_jsonl(
        log_path,
        {
            "event": "attempt_metadata",
            "attempt_id": attempt_id,
            "attempt": attempt["attempt"],
            "node_id": run["node_id"],
            "param_set_id": run["param_set_id"],
            "replicate": run["replicate"],
            "params": params,
            "seed": seed,
            "allocated_time_minutes": attempt["allocated_time_minutes"],
            "allocated_ram_gb": attempt["allocated_ram_gb"],
            "allocated_cpus": attempt["allocated_cpus"],
            "simmgr_version": __version__,
        },
    )
    command = _simulator_command(config, run, attempt, attempt_id, seed, log_path, output_dir)
    start = time.time()
    result = subprocess.run(command, check=False)
    elapsed = time.time() - start
    status = st.SUCCEEDED if result.returncode == 0 else st.FAILED_SIMULATOR_ERROR
    terminal_event = {
        "event": "attempt_finished",
        "attempt_id": attempt_id,
        "attempt": attempt["attempt"],
        "status": status,
        "exit_code": result.returncode,
        "elapsed_seconds": elapsed,
    }
    append_jsonl(log_path, terminal_event)
    return int(result.returncode)


def run_one_from_fields(project_config: str | Path, attempt: dict[str, Any]) -> int:
    return run_one(project_config, attempt["attempt_id"])


def _simulator_command(
    config: dict[str, Any],
    run: dict[str, Any],
    attempt: dict[str, Any],
    attempt_id: str,
    seed: int,
    log_path: Path,
    output_dir: Path,
) -> list[str]:
    script = config["simulator"]["script"]
    python = config["simulator"].get("python_executable", "python")
    values = {
        "params-json": run["params_json"],
        "run-id": run["node_id"],
        "param-set-id": run["param_set_id"],
        "replicate": run["replicate"],
        "attempt-id": attempt_id,
        "attempt": attempt["attempt"],
        "seed": seed,
        "log-path": log_path,
        "output-dir": output_dir,
    }
    command = [python, script]
    for name, enabled in _simulator_arguments(config).items():
        if enabled:
            command.extend([f"--{name}", str(values[name])])
    return command


def _simulator_arguments(config: dict[str, Any]) -> dict[str, bool]:
    defaults = DEFAULT_GLOBAL_CONFIG["simulator_defaults"]["arguments"]
    configured = config.get("simulator", {}).get("arguments", {})
    return {name: bool(configured.get(name, enabled)) for name, enabled in defaults.items()}
