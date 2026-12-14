import pytest

from manufac_ai.lifecycle import JobState, Lifecycle, TransitionError


def ready() -> Lifecycle:
    lc = Lifecycle()
    lc.transition(JobState.REVIEW_READY, actor="sys", reason="parsed")
    return lc


def test_no_accepted_state():
    assert "ACCEPTED" not in JobState.__members__


def test_cannot_skip_review():
    with pytest.raises(TransitionError):
        Lifecycle().transition(JobState.APPROVED_ADVISORY, actor="x", reason="skip")


def test_revision_change_invalidates_approval():
    lc = ready()
    lc.approve(actor="qa", source_versions={"part_revision": "A"}, reason="ok")
    assert lc.can_export({"part_revision": "A"})
    assert lc.notify_source_change("part_revision", "B")
    assert lc.state is JobState.REVIEW_READY
    assert not lc.can_export({"part_revision": "B"})
    assert "invalidated" in lc.history[-1].reason


def test_same_version_does_not_invalidate():
    lc = ready()
    lc.approve(actor="qa", source_versions={"profile": "v3"}, reason="ok")
    assert not lc.notify_source_change("profile", "v3")
    assert lc.state is JobState.APPROVED_ADVISORY


def test_stale_revision_cannot_export():
    lc = ready()
    lc.approve(actor="qa", source_versions={"part_revision": "A"}, reason="ok")
    assert not lc.can_export({"part_revision": "B"})


def test_audit_trail_is_recorded():
    lc = ready()
    lc.approve(actor="qa", source_versions={"r": "A"}, reason="ok")
    lc.transition(JobState.EXPORTED, actor="sys", reason="export")
    assert [t.dst for t in lc.history] == [JobState.REVIEW_READY, JobState.APPROVED_ADVISORY,
                                           JobState.EXPORTED]
