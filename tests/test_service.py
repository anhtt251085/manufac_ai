"""Workflow rules that are awkward to reach through generated drawings."""

from decimal import Decimal

import pytest

from manufac_ai import service
from manufac_ai.lifecycle import JobState
from manufac_ai.mir.models import Provenance, Requirement, RequirementType, ReviewerState, SourceRef
from manufac_ai.service import ParsedUpload, WorkflowError
from manufac_ai.store import Role, Store
from manufac_ai.units import Unit


def req(rid, text, bbox, nominal="10", sha="a" * 64):
    n = Decimal(nominal)
    return Requirement(id=rid, type=RequirementType.LINEAR, original_text=text, nominal=n,
                       lower=n - Decimal("0.1"), upper=n + Decimal("0.1"), unit=Unit.MM,
                       source=SourceRef(document_hash=sha, page=1, bbox=bbox), confidence=0.97,
                       provenance=Provenance.EXTRACTED, reviewer_state=ReviewerState.UNREVIEWED)


def fake_parse(reqs, sha):
    def _parse(data, units, revision=None):
        return ParsedUpload(sha, 1, Unit.MM, reqs, {r.id: () for r in reqs},
                            {"pages": [{"number": 1, "width": 842, "height": 595}],
                             "unparsed": [], "issues": [], "coverage": {}})
    return _parse


@pytest.fixture
def setup(tmp_path, monkeypatch):
    store = Store(tmp_path)
    est, _ = store.add_user("t", "est", Role.ESTIMATOR)
    rev, _ = store.add_user("t", "rev", Role.REVIEWER)
    return store, est, rev, monkeypatch


def test_ambiguous_match_blocks_approval_until_resolved(setup):
    store, est, rev, mp = setup
    old = [req("C1", "10 ±0.1", (100, 100, 140, 110)),
           req("C2", "10 ±0.1", (108, 104, 148, 114))]
    mp.setattr(service, "parse_upload", fake_parse(old, "a" * 64))
    job = service.create_job(store, est, data=b"x", filename="a.pdf", part_id="P", revision="A",
                             units=None)
    for r in old:
        service.update_requirement(store, rev, job["current_revision"], r.id, action="confirm")
    job = service.approve(store, rev, job["id"], reason="ok", expected_version=None)
    assert job["state"] == JobState.APPROVED_ADVISORY

    new = [req("C1", "10 ±0.1", (104, 102, 144, 112), sha="b" * 64)]
    mp.setattr(service, "parse_upload", fake_parse(new, "b" * 64))
    job = service.add_revision(store, est, job["id"], data=b"y", filename="b.pdf", revision="B",
                               units=None, expected_version=None)
    assert job["state"] == JobState.REVIEW_READY  # approval invalidated
    rev_b = job["current_revision"]
    changes = store.changes(rev_b)
    amb = [c for c in changes if c["kind"] == "ambiguous"]
    assert len(amb) == 1 and set(amb[0]["candidates"]) == {"C1", "C2"}
    service.update_requirement(store, rev, rev_b, "C1", action="confirm")
    blockers = service.approval_blockers(store, "t", store.job("t", job["id"]))
    assert any("ambiguous" in b for b in blockers)
    with pytest.raises(WorkflowError, match="not one of the candidates"):
        service.resolve_change(store, est, rev_b, amb[0]["seq"], old_id="C9",
                               expected_version=None)
    service.resolve_change(store, est, rev_b, amb[0]["seq"], old_id="C2", expected_version=None)
    resolved = next(c for c in store.changes(rev_b) if c["seq"] == amb[0]["seq"])
    assert resolved["kind"] == "unchanged" and resolved["old_id"] == "C2"
    row = next(r for r in store.requirements(rev_b) if r["requirement"].id == "C1")
    old_balloon = next(r["balloon"] for r in store.requirements(old_rev(store, job))
                       if r["requirement"].id == "C2")
    assert row["balloon"] == old_balloon
    assert service.approve(store, rev, job["id"], reason="ok",
                           expected_version=None)["state"] == JobState.APPROVED_ADVISORY


def old_rev(store, job):
    return store.revisions("t", job["id"])[0]["id"]


def test_bulk_confirm_refuses_flagged_or_inferred(setup):
    store, est, rev, mp = setup
    clean = req("C1", "10 ±0.1", (10, 10, 40, 20))
    inferred = req("C2", "95", (50, 50, 60, 60)).model_copy(
        update={"provenance": Provenance.INFERRED, "reviewer_state": ReviewerState.NEEDS_REVIEW})
    mp.setattr(service, "parse_upload", fake_parse([clean, inferred], "a" * 64))
    job = service.create_job(store, est, data=b"x", filename="a.pdf", part_id="P", revision="A",
                             units=None)
    with pytest.raises(WorkflowError, match="not eligible"):
        service.confirm_many(store, rev, job["current_revision"], ["C1", "C2"],
                             expected_version=None)
    assert service.confirm_many(store, rev, job["current_revision"], ["C1"],
                                expected_version=None) == 1


def test_editing_an_approved_job_invalidates_approval(setup):
    store, est, rev, mp = setup
    mp.setattr(service, "parse_upload", fake_parse([req("C1", "10 ±0.1", (1, 1, 9, 9))], "a" * 64))
    job = service.create_job(store, est, data=b"x", filename="a.pdf", part_id="P", revision="A",
                             units=None)
    service.update_requirement(store, rev, job["current_revision"], "C1", action="confirm")
    service.approve(store, rev, job["id"], reason="ok", expected_version=None)
    service.update_requirement(store, est, job["current_revision"], "C1", action="edit",
                               values={"upper": "10.2"})
    assert store.job("t", job["id"])["state"] == JobState.REVIEW_READY
    assert store.verify_audit()


def test_measurement_csv_requires_units(setup):
    store, *_ = setup
    rows = [{"balloon": 1, "requirement": req("C1", "10 ±0.1", (1, 1, 9, 9))}]
    ms = service.parse_measurement_csv("balloon,value,unit\n1,\"10,02\",mm\n", rows)
    assert ms[0].value == Decimal("10.02") and ms[0].unit is Unit.MM
    with pytest.raises(WorkflowError, match="unit"):
        service.parse_measurement_csv("balloon,value\n1,10\n", rows)
    with pytest.raises(WorkflowError, match="unknown balloon"):
        service.parse_measurement_csv("balloon,value,unit\n7,10,mm\n", rows)
