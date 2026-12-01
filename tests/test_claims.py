from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from simmgr import claims
from store_helpers import run_together
from simmgr.claims import is_stale, owner_info, read_owner, try_claim


@pytest.fixture()
def claim_path(tmp_path: Path) -> Path:
    return tmp_path / "claim"


def test_a_claim_is_exclusive_and_release_frees_it(claim_path: Path) -> None:
    first = try_claim(claim_path)
    assert first is not None and first.still_held()
    assert try_claim(claim_path) is None
    owner = read_owner(claim_path)
    assert owner["token"] == first.token and owner["pid"] == os.getpid()
    assert set(owner) >= {"token", "host", "pid", "slurm_job_id", "slurm_array_task_id", "started"}
    first.release()
    assert not claim_path.exists()
    assert not [p for p in claim_path.parent.iterdir()], "no temporary directories are left behind"
    second = try_claim(claim_path)
    assert second is not None
    second.release()


def test_context_manager_releases(claim_path: Path) -> None:
    with try_claim(claim_path) as held:
        assert held.still_held()
    assert not claim_path.exists()


def test_heartbeat_refreshes_while_held(claim_path: Path) -> None:
    held = try_claim(claim_path, heartbeat_interval=0.05)
    beat = claim_path / claims.HEARTBEAT_FILE
    os.utime(beat, (1.0, 1.0))
    time.sleep(0.4)
    assert beat.stat().st_mtime > 1000
    held.release()


def _crashed_claim(path: Path, **owner_fields) -> None:
    """Leave a claim behind as a killed process would: no heartbeat, no release."""
    owner = {**owner_info(), **owner_fields}
    held = try_claim(path, owner=owner, heartbeat_interval=3600)
    held._stop.set()


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_claim_of_a_dead_process_on_this_host_is_stale_at_once(claim_path: Path) -> None:
    _crashed_claim(claim_path, pid=_dead_pid())
    assert is_stale(claim_path, stale_after=3600)
    new = try_claim(claim_path, stale_after=3600)
    assert new is not None and new.still_held()
    new.release()


def test_claim_of_a_live_process_on_this_host_is_not_stale(claim_path: Path) -> None:
    held = try_claim(claim_path)
    assert not is_stale(claim_path)
    assert try_claim(claim_path) is None
    held.release()


def test_claim_from_another_host_goes_stale_only_when_the_heartbeat_is_old(claim_path: Path) -> None:
    _crashed_claim(claim_path, host="some-other-node", pid=1)
    assert not is_stale(claim_path, stale_after=60)
    assert try_claim(claim_path, stale_after=60) is None
    beat = claim_path / claims.HEARTBEAT_FILE
    os.utime(beat, (time.time() - 120, time.time() - 120))
    assert is_stale(claim_path, stale_after=60)
    new = try_claim(claim_path, stale_after=60)
    assert new is not None
    new.release()


def test_claim_without_an_owner_file_is_judged_by_its_own_age(claim_path: Path) -> None:
    claim_path.mkdir()
    assert not is_stale(claim_path, stale_after=60)
    os.utime(claim_path, (time.time() - 120, time.time() - 120))
    assert is_stale(claim_path, stale_after=60)


def test_a_broken_claim_reports_that_it_is_no_longer_held(claim_path: Path) -> None:
    _crashed_claim(claim_path, pid=_dead_pid())
    old = claims.Claim(claim_path, read_owner(claim_path))
    new = try_claim(claim_path)
    assert new is not None and not old.still_held()
    old.release()  # must not remove the new owner's claim
    assert new.still_held()
    new.release()


def test_a_leftover_breaker_lock_expires(claim_path: Path) -> None:
    _crashed_claim(claim_path, pid=_dead_pid())
    lock = claim_path.with_name(claim_path.name + claims.BREAKING_SUFFIX)
    lock.mkdir()
    assert try_claim(claim_path, stale_after=60) is None  # someone seems to be breaking it
    os.utime(lock, (time.time() - 120, time.time() - 120))
    assert try_claim(claim_path, stale_after=60) is None  # the dead lock is removed on this attempt
    assert not lock.exists()
    new = try_claim(claim_path, stale_after=60)
    assert new is not None
    new.release()


def _race(path: str, hold: float) -> bool:
    held = try_claim(Path(path), stale_after=3600)
    if held is None:
        return False
    time.sleep(hold)
    held.release()
    return True


def test_concurrent_processes_claim_exactly_once(claim_path: Path) -> None:
    assert sum(run_together(_race, (str(claim_path), 0.5))) == 1


def test_concurrent_processes_break_a_stale_claim_exactly_once(claim_path: Path) -> None:
    _crashed_claim(claim_path, pid=_dead_pid())
    assert sum(run_together(_race, (str(claim_path), 0.5))) == 1


def test_owned_by_matches_the_task_by_job_and_array_index() -> None:
    from simmgr.claims import owned_by

    owner = {"slurm_job_id": "20", "slurm_array_job_id": "10", "slurm_array_task_id": "3"}
    assert owned_by(owner, "20", "3") and owned_by(owner, 10, 3) and owned_by(owner, "10", None)
    assert not owned_by(owner, "10", "4") and not owned_by(owner, "11", "3")
    assert not owned_by({"slurm_job_id": None}, "10", "3") and not owned_by(None, "10") and not owned_by(owner, None)


def test_release_if_owned_by_removes_only_that_tasks_claim(claim_path: Path) -> None:
    from simmgr.claims import release_if_owned_by

    held = try_claim(claim_path, owner={**owner_info(), "slurm_job_id": "55", "slurm_array_task_id": "2"})
    assert not release_if_owned_by(claim_path, "55", "3") and not release_if_owned_by(claim_path, "56", "2")
    assert claim_path.exists()
    assert release_if_owned_by(claim_path, "55", "2") and not claim_path.exists()
    assert not held.still_held() and not [p for p in claim_path.parent.iterdir()]
    assert not release_if_owned_by(claim_path, "55", "2")  # nothing to release


def test_a_claim_of_an_ended_job_is_stale_at_once(claim_path: Path) -> None:
    held = try_claim(claim_path, owner={**owner_info(), "host": "elsewhere", "slurm_job_id": "55", "slurm_array_task_id": "2"})
    assert not is_stale(claim_path) and not is_stale(claim_path, ended_jobs={("54", "2")})
    assert is_stale(claim_path, ended_jobs={("55", "2")})
    held.release()
