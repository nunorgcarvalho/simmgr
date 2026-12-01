from __future__ import annotations

import pytest

from simmgr import status as st


def test_vocabulary_is_closed_and_partitioned() -> None:
    assert st.ATTEMPT_STATUSES.isdisjoint(st.UNATTEMPTED)
    assert st.NODE_STATUSES == st.ATTEMPT_STATUSES | st.UNATTEMPTED
    assert {st.SUCCEEDED} | st.ACTIVE | st.FAILED | st.NOT_RUN == st.ATTEMPT_STATUSES
    assert st.NOT_RUN.isdisjoint(st.FAILED | st.ACTIVE)


def test_groups() -> None:
    assert st.matches("ready", "pending") and st.matches("blocked", "pending")
    assert not st.matches("submitted", "pending")
    assert st.matches("failed_oom", "not_succeeded") and not st.matches("succeeded", "not_succeeded")
    assert st.matches("running", "active") and st.matches("not_started_due_to_group_failure", "failed")
    assert st.matches("anything_valid" if False else "succeeded", "any")
    assert st.matches("failed_oom", "failed_oom") and not st.matches("failed_oom", "failed_timeout")
    with pytest.raises(ValueError):
        st.matches("succeeded", "done")


@pytest.mark.parametrize(
    "attempts,parents,expected",
    [
        ([], [], "ready"),
        ([], ["succeeded", "succeeded"], "ready"),
        ([], ["succeeded", "ready"], "waiting"),
        ([], ["running"], "waiting"),
        ([], ["failed_oom"], "blocked"),
        ([], ["succeeded", "blocked"], "blocked"),
        (["failed_oom"], [], "failed_oom"),
        (["failed_oom", "submitted"], [], "submitted"),
        (["failed_oom", "succeeded"], ["failed_oom"], "succeeded"),
        (["succeeded", "failed_unknown"], [], "succeeded"),
        (["blocked_by_parent"], ["failed_oom"], "blocked"),
        (["blocked_by_parent"], ["succeeded"], "ready"),
        (["claimed_elsewhere"], [], "ready"),
        (["failed_oom", "blocked_by_parent"], ["succeeded"], "failed_oom"),
    ],
)
def test_derive_node_status(attempts, parents, expected) -> None:
    assert st.derive_node_status(attempts, parents) == expected


def test_a_recorded_complete_artifact_means_succeeded() -> None:
    assert st.derive_node_status([], ["running"], artifact_complete=True) == "succeeded"
    assert st.derive_node_status(["failed_oom"], [], artifact_complete=True) == "succeeded"
    assert st.matches("claimed_elsewhere", "not_run") and not st.matches("blocked_by_parent", "failed")
