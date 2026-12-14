from decimal import Decimal

import pytest

from manufac_ai.adapters import Abstention, InspectAdapter
from manufac_ai.adapters.inspect_v1 import Verdict
from manufac_ai.mir.models import (
    Measurement,
    Provenance,
    Requirement,
    RequirementType,
    ReviewerState,
    SourceRef,
)
from manufac_ai.units import Unit

A = InspectAdapter()


def test_abstains_without_requirements(part):
    assert isinstance(A.supports(part, [], None), Abstention)


def test_gdt_is_out_of_scope(part, req, doc_hash):
    g = Requirement(id="G1", type=RequirementType.GDT, original_text="⏤ 0.05",
                    source=SourceRef(document_hash=doc_hash, page=1), confidence=0.9,
                    provenance=Provenance.EXTRACTED)
    scope = A.supports(part, [req("D1"), g], None)
    assert scope.supported == ("D1",) and "G1" in scope.unsupported
    (plan,) = A.propose(part, [req("D1"), g], None)
    assert plan.blocked_requirements == ("G1",)
    assert not A.validate(plan).passed


def test_flags_missing_tolerance_and_low_confidence(part, req):
    flags = A.analyze(part, [req("D1", "10", None, None, confidence=0.5)])
    codes = {f.code for f in flags}
    assert {"missing_tolerance", "low_confidence"} <= codes
    assert any(f.critical for f in flags)


def test_draft_characteristics_blank_actuals(req):
    chars = A.draft_characteristics([req("D1"), req("D2", "5.0", "4.9", "5.1")])
    assert [c.number for c in chars] == [1, 2]
    assert all(c.actual is None for c in chars)
    csv = A.characteristics_csv(chars)
    assert csv.splitlines()[0].endswith("instrument,actual")
    assert ",10.00,9.95,10.05,mm," in csv


def test_compare_with_explicit_conversion(req):
    reqs = [req("D1", "25.40", "25.35", "25.45")]
    (c,) = A.compare(reqs, [Measurement(characteristic_id="D1", value=Decimal("1.0000"),
                                        unit=Unit.INCH)])
    assert c.verdict is Verdict.WITHIN_RANGE and "converted" in c.note


def test_compare_outside_range(req):
    (c,) = A.compare([req("D1")], [Measurement(characteristic_id="D1", value=Decimal("10.06"),
                                               unit=Unit.MM)])
    assert c.verdict is Verdict.OUTSIDE_RANGE


@pytest.mark.parametrize("kwargs, why", [
    ({"state": ReviewerState.UNREVIEWED, "prov": Provenance.EXTRACTED}, "not confirmed"),
    ({"lo": None, "hi": None}, "unknown limits"),
])
def test_compare_refuses_unconfirmed_or_incomplete(req, kwargs, why):
    (c,) = A.compare([req("D1", **kwargs)],
                     [Measurement(characteristic_id="D1", value=Decimal("10"), unit=Unit.MM)])
    assert c.verdict is Verdict.NOT_COMPARED and why in c.note


def test_uncertainty_straddling_limit_is_noted(req):
    (c,) = A.compare([req("D1")], [Measurement(characteristic_id="D1", value=Decimal("10.04"),
                                               unit=Unit.MM, uncertainty=Decimal("0.02"))])
    assert c.verdict is Verdict.WITHIN_RANGE and "straddles" in c.note


def test_export_requires_approval(part, req):
    (plan,) = A.propose(part, [req("D1")], None)
    with pytest.raises(PermissionError):
        A.export(plan, approved=False)
    assert A.export(plan, approved=True)["executable"] is False
