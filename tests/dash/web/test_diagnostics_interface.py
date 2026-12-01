"""The D5 acceptance run (problems, resources and results pages) passes when Node and Playwright are present."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent


def _playwright_dir() -> str | None:
    for d in filter(None, [os.environ.get("PLAYWRIGHT_DIR"), str(HERE)]):
        if (Path(d) / "node_modules" / "playwright").is_dir():
            return d
    return None


@pytest.mark.skipif(shutil.which("node") is None or _playwright_dir() is None,
                    reason="needs node and the playwright package (set PLAYWRIGHT_DIR)")
def test_acceptance_d5_run(tmp_path: Path) -> None:
    env = dict(os.environ, PLAYWRIGHT_DIR=_playwright_dir(), PYTHON=sys.executable)
    r = subprocess.run(["node", str(HERE / "acceptance_d5.mjs"), "--no-shots", "--out", str(tmp_path)],
                       env=env, capture_output=True, text=True, timeout=300)
    assert r.returncode == 0, r.stdout + r.stderr
