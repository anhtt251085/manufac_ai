import json
from decimal import Decimal
from pathlib import Path

import jsonschema
import pytest
from pydantic import ValidationError

from manufac_ai.mir import MIRDocument, mir_json_schema
from manufac_ai.mir.models import (
    Capability,
    Provenance,
    Requirement,
    RequirementType,
    Review,
    ReviewDecision,
    ReviewerState,
    SourceRef,
)
from manufac_ai.mir.schema import render_schema, schema_path
from manufac_ai.units import Unit

ROOT = Path(__file__).resolve().parents[1]


def test_decimal_precision_preserved(req):
    r = req("D1", "10.10", "10.05", "10.15")
    assert str(r.nominal) == "10.10"
    dumped = json.loads(r.model_dump_json())
    assert dumped["nominal"] == "10.10"


def test_unknown_is_not_zero(req):
    r = req("D1", None, None, None, prov=Provenance.UNKNOWN, state=ReviewerState.UNREVIEWED)
    assert r.nominal is None and not r.is_fully_toleranced
    with pytest.raises(ValidationError, match="never invent"):
        req("D1", "0", None, None, prov=Provenance.UNKNOWN, state=ReviewerState.UNREVIEWED)


def test_inferred_cannot_be_approved(req):
    with pytest.raises(ValidationError, match="inferred"):
        req(prov=Provenance.INFERRED, state=ReviewerState.APPROVED)


def test_limits_must_be_ordered(req):
    with pytest.raises(ValidationError):
        req("D1", "10", "10.1", "9.9")
    with pytest.raises(ValidationError, match="nominal above"):
        req("D1", "11", "9.9", "10.1")


def test_dimension_needs_unit(req):
    with pytest.raises(ValidationError, match="explicit unit"):
        req(unit=None)
    with pytest.raises(ValidationError):
        req(unit=Unit.DEG)  # linear with angular unit


def test_gdt_is_always_flagged(doc_hash):
    r = Requirement(id="G1", type=RequirementType.GDT, original_text="⌖ Ø0.1 A B",
                    source=SourceRef(document_hash=doc_hash, page=1), confidence=0.8,
                    provenance=Provenance.EXTRACTED)
    assert r.reviewer_state is ReviewerState.NEEDS_REVIEW


def test_source_requires_locator(doc_hash):
    with pytest.raises(ValidationError):
        SourceRef(document_hash=doc_hash)


def test_review_approval_rules():
    from datetime import UTC, datetime
    now = datetime.now(UTC)
    with pytest.raises(ValidationError, match="blockers"):
        Review(reviewer_id="qa1", reviewer_role="QA", decision=ReviewDecision.APPROVE,
               reason="ok", critical_blockers=("D3 missing",), source_versions={"r": "A"},
               signed_at=now)
    with pytest.raises(ValidationError, match="pin"):
        Review(reviewer_id="qa1", reviewer_role="QA", decision=ReviewDecision.APPROVE,
               reason="ok", signed_at=now)


def test_capability_unknowns_block():
    c = Capability(id="c1", site_id="s1", machine_id="m1", process="fff", source="vendor")
    assert "approved_by" in c.unknown_fields
    from datetime import UTC, datetime
    assert not c.is_valid_at(datetime.now(UTC))


def test_document_rejects_dangling_feature_refs(part, req):
    r = req().model_copy(update={"feature_refs": ("F9",)})
    with pytest.raises(ValidationError, match="unknown features"):
        MIRDocument(part=part, requirements=(r,))


def test_document_validates_against_json_schema(part, req):
    doc = MIRDocument(part=part, requirements=(req("D1"), req("D2", "5.0", "4.9", "5.1")))
    jsonschema.validate(json.loads(doc.model_dump_json()), mir_json_schema())


def test_committed_schema_is_current():
    path = schema_path(ROOT)
    assert path.exists(), "run `manufac schema`"
    assert path.read_text(encoding="utf-8") == render_schema(), "run `manufac schema`"


def test_frozen(req):
    r = req()
    with pytest.raises(ValidationError):
        r.nominal = Decimal("1")  # type: ignore[misc]
