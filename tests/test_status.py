from __future__ import annotations

import pytest

from simmgr import status as st


def test_vocabulary_is_closed_and_partitioned() -> None:
    assert st.ATTEMPT_STATUSES.isdisjoint(st.UNATTEMPTED)
    assert st.NODE_STATUSES == st.ATTEMPT_STATUSES | st.UNATTEMPTED
    assert {st.SUCCEEDED} | st.ACTIVE | st.FAILED == st.ATTEMPT_STATUSES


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
    ],
)
def test_derive_node_status(attempts, parents, expected) -> None:
    assert st.derive_node_status(attempts, parents) == expected
