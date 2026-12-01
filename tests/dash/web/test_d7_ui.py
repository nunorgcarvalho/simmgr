"""D7's acceptance in Chromium (design 10.1): the seven questions of 1.1 in at most three clicks from the
list of projects, on a live ``simmgr dashboard`` and on its static export opened from disk.

Both run on a synthetic project (``--no-live``); ``acceptance_d7.mjs`` does the clicking. Needs Node and
the ``playwright`` package (set PLAYWRIGHT_DIR); otherwise the tests are skipped.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(HERE.parent))
import synthetic  # noqa: E402
from test_plans_queue_ui import Server, needs_browser  # noqa: E402


def _run(argv: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    return subprocess.run(["node", str(HERE / "acceptance_d7.mjs"), *argv, "--no-shots"], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=300)


@needs_browser
def test_questions_on_a_live_server(tmp_path: Path) -> None:
    synth = synthetic.build(tmp_path / "proj", n_pops=3, traits_per_pop=2, measures_per_trait=2, seed=3)
    server = Server(Path(synth["root"]), live=False)
    try:
        base, _, query = server.url.partition("?")
        result = _run(["--base", base.rstrip("/"), "--token", query.split("token=")[1]])
    finally:
        server.close()
    assert result.returncode == 0, result.stdout + result.stderr


@needs_browser
def test_questions_on_the_export(tmp_path: Path) -> None:
    from simmgr.cli import main

    synth = synthetic.build(tmp_path / "proj", n_pops=3, traits_per_pop=2, measures_per_trait=2, seed=3)
    assert main(["dashboard", "export", "--project", synth["root"], "--no-live", "-o", str(tmp_path / "export")]) == 0
    result = _run(["--export", str(tmp_path / "export")])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "export: preset By design opens" in result.stdout
