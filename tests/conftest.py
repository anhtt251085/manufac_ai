from __future__ import annotations

from decimal import Decimal

import pytest

from manufac_ai.mir.models import (
    PartRevision,
    Provenance,
    Requirement,
    RequirementType,
    ReviewerState,
    SourceRef,
)
from manufac_ai.units import Unit

H = "a" * 64


@pytest.fixture
def doc_hash() -> str:
    return H


@pytest.fixture
def part() -> PartRevision:
    return PartRevision(tenant_id="t1", job_id="j1", part_id="P-100", revision="A",
                        source_hash=H, units=Unit.MM, parser_version="test/0")


def make_req(rid: str = "D1", nominal: str | None = "10.00", lo: str | None = "9.95",
             hi: str | None = "10.05", *, type: RequirementType = RequirementType.LINEAR,
             unit: Unit | None = Unit.MM, bbox=(100.0, 100.0, 140.0, 110.0),
             state: ReviewerState = ReviewerState.APPROVED,
             prov: Provenance = Provenance.APPROVED, text: str | None = None,
             confidence: float = 0.99) -> Requirement:
    dec = lambda v: None if v is None else Decimal(v)  # noqa: E731
    return Requirement(id=rid, type=type, original_text=text or f"{nominal} {lo}/{hi}",
                       nominal=dec(nominal), lower=dec(lo), upper=dec(hi), unit=unit,
                       source=SourceRef(document_hash=H, page=1, bbox=bbox),
                       confidence=confidence, provenance=prov, reviewer_state=state)


@pytest.fixture
def req():
    return make_req
