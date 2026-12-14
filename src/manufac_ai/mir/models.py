"""Manufacturing Intermediate Representation (MIR) v0.2.

v0.2 adds (backward-compatible) ``Capability.parameters``, ``Outcome.values``,
``Outcome.observations`` and ``Outcome.failure_mode``.

Vendor- and process-independent contracts from Technical Spec v0.2 §04.

Invariants enforced here (not just documented):

* Unknown is never collapsed into zero: missing quantities are ``None`` with an
  explicit :class:`Provenance` of ``UNKNOWN``.
* An inferred value is never an approved specification: ``Provenance.INFERRED``
  cannot coexist with ``ReviewerState.APPROVED`` on a requirement.
* Limits are consistent (lower <= nominal <= upper) when present.
* The original drawing text is preserved verbatim.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AnyUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    WithJsonSchema,
    model_validator,
)

from manufac_ai.units import Unit, UnitDimension, dimension_of

MIR_VERSION = "0.2.0"

Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=128,
                                              pattern=r"^[A-Za-z0-9._:\-]+$")]


# Decimals are exchanged as JSON strings so written precision survives ("10.10" stays
# "10.10"). The schema is declared here, not left to pydantic, so the committed
# schema does not change between pydantic releases.
DECIMAL_JSON_SCHEMA = {
    "type": "string",
    "pattern": r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$",
    "description": "Decimal number as a string; written precision is significant",
}
DecimalStr = Annotated[Decimal, WithJsonSchema(DECIMAL_JSON_SCHEMA, mode="serialization")]


class _MIRModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, use_enum_values=False)


# --------------------------------------------------------------------------- enums
class Provenance(StrEnum):
    EXTRACTED = "extracted"  # read from a source document/geometry
    INFERRED = "inferred"  # produced by a model/rule, not stated in the source
    APPROVED = "approved"  # confirmed by an authorised reviewer
    UNKNOWN = "unknown"  # not available; blocks downstream recommendations


class ReviewerState(StrEnum):
    UNREVIEWED = "unreviewed"
    NEEDS_REVIEW = "needs_review"  # e.g. GD&T, ambiguous semantics (FR02)
    APPROVED = "approved"
    REJECTED = "rejected"


class RequirementType(StrEnum):
    LINEAR = "linear"
    DIAMETER = "diameter"
    RADIUS = "radius"
    ANGLE = "angle"
    GDT = "gdt"  # always flagged for human review in v0.x
    NOTE = "note"
    MATERIAL = "material"
    FINISH = "finish"


SIMPLE_DIMENSION_TYPES = frozenset(
    {RequirementType.LINEAR, RequirementType.DIAMETER, RequirementType.RADIUS,
     RequirementType.ANGLE}
)


class FeatureType(StrEnum):
    HOLE = "hole"
    POCKET = "pocket"
    SLOT = "slot"
    STEP = "step"
    CHAMFER = "chamfer"
    FILLET = "fillet"
    BOSS = "boss"
    PLANAR_FACE = "planar_face"
    FREEFORM = "freeform"
    UNKNOWN = "unknown"


class ReviewDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"
    REQUEST_CHANGES = "request_changes"


# ---------------------------------------------------------------- source evidence
class SourceRef(_MIRModel):
    """Where a fact came from: a page/box on a drawing or a B-Rep entity."""

    document_hash: Sha256
    page: int | None = Field(default=None, ge=1)
    bbox: tuple[float, float, float, float] | None = Field(
        default=None, description="x0, y0, x1, y1 in PDF points of the source page")
    entity_ref: str | None = Field(default=None, description="B-Rep face/edge id, DXF handle…")

    @model_validator(mode="after")
    def _has_locator(self) -> Self:
        if self.page is None and self.entity_ref is None:
            raise ValueError("SourceRef needs a page or an entity_ref")
        if self.bbox is not None:
            x0, y0, x1, y1 = self.bbox
            if x1 < x0 or y1 < y0:
                raise ValueError("bbox must be (x0, y0, x1, y1) with x1>=x0, y1>=y0")
        return self


# ---------------------------------------------------------------------- entities
class PartRevision(_MIRModel):
    mir_version: Literal["0.1.0", "0.2.0"] = MIR_VERSION
    tenant_id: Identifier
    job_id: Identifier
    part_id: Identifier
    revision: str = Field(min_length=1, max_length=32,
                          description="Revision label as written; unknown revisions are rejected")
    source_hash: Sha256
    units: Unit
    coordinate_frame: str = Field(default="part", max_length=64)
    geometry_uri: AnyUrl | None = None
    transform: tuple[float, ...] | None = Field(
        default=None, description="Row-major 4x4 homogeneous transform to the part frame")
    parser_version: str = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def _check_transform(self) -> Self:
        if self.transform is not None and len(self.transform) != 16:
            raise ValueError("transform must have 16 values (4x4)")
        return self


class Requirement(_MIRModel):
    id: Identifier
    type: RequirementType
    original_text: str = Field(min_length=1, description="Verbatim source text, never normalised")
    nominal: DecimalStr | None = None
    lower: DecimalStr | None = Field(default=None,
                                  description="Lower limit (absolute, not deviation)")
    upper: DecimalStr | None = Field(default=None,
                                  description="Upper limit (absolute, not deviation)")
    unit: Unit | None = None
    datum_refs: tuple[str, ...] = ()
    source: SourceRef
    confidence: float = Field(ge=0.0, le=1.0)
    provenance: Provenance
    reviewer_state: ReviewerState = ReviewerState.UNREVIEWED
    feature_refs: tuple[Identifier, ...] = ()
    quantity: int = Field(default=1, ge=1, description="Instances, e.g. 4 for a '4X' callout")

    @model_validator(mode="before")
    @classmethod
    def _flag_gdt(cls, data: Any) -> Any:
        # FR02: GD&T and datum relations always go to a human reviewer.
        if isinstance(data, dict) and str(data.get("type")) in ("gdt", "RequirementType.GDT"):
            state = data.get("reviewer_state")
            if state is None or str(state) in ("unreviewed", "ReviewerState.UNREVIEWED"):
                data = {**data, "reviewer_state": ReviewerState.NEEDS_REVIEW}
        return data

    @model_validator(mode="after")
    def _invariants(self) -> Self:
        if self.provenance is Provenance.INFERRED and self.reviewer_state is ReviewerState.APPROVED:
            raise ValueError("an inferred value cannot be an approved specification; "
                             "re-record it with provenance=approved after review")
        if self.type in SIMPLE_DIMENSION_TYPES:
            has_value = any(v is not None for v in (self.nominal, self.lower, self.upper))
            if has_value and self.unit is None:
                raise ValueError("dimensional requirement with a value needs an explicit unit")
            if self.unit is not None:
                expected = (UnitDimension.ANGLE if self.type is RequirementType.ANGLE
                            else UnitDimension.LENGTH)
                if dimension_of(self.unit) is not expected:
                    raise ValueError(f"{self.type} requirement cannot use unit {self.unit}")
        if self.type is RequirementType.GDT and self.reviewer_state is ReviewerState.UNREVIEWED:
            raise ValueError("GD&T requirements must be needs_review or reviewed (FR02)")
        lo, nom, hi = self.lower, self.nominal, self.upper
        if lo is not None and hi is not None and lo > hi:
            raise ValueError("lower limit exceeds upper limit")
        if nom is not None:
            if lo is not None and nom < lo:
                raise ValueError("nominal below lower limit")
            if hi is not None and nom > hi:
                raise ValueError("nominal above upper limit")
        if self.provenance is Provenance.UNKNOWN and nom is not None:
            raise ValueError("provenance=unknown requires nominal=None (never invent a value)")
        return self

    @property
    def is_simple_dimension(self) -> bool:
        return self.type in SIMPLE_DIMENSION_TYPES

    @property
    def is_fully_toleranced(self) -> bool:
        """Both limits and the unit are known (limit dimensions have no nominal)."""
        return None not in (self.lower, self.upper, self.unit)


class Feature(_MIRModel):
    id: Identifier = Field(description="Stable within a revision only")
    type: FeatureType
    face_refs: tuple[str, ...] = ()
    edge_refs: tuple[str, ...] = ()
    dimensions: dict[str, DecimalStr] = Field(default_factory=dict)
    unit: Unit | None = None
    accessible_directions: tuple[tuple[float, float, float], ...] = ()
    uncertainty: float = Field(default=1.0, ge=0.0, le=1.0,
                               description="0 = certain, 1 = no confidence")

    @model_validator(mode="after")
    def _unit_if_dims(self) -> Self:
        if self.dimensions and self.unit is None:
            raise ValueError("feature dimensions need an explicit unit")
        return self


class Capability(_MIRModel):
    id: Identifier
    site_id: Identifier
    machine_id: Identifier
    process: Identifier = Field(description="Adapter process key, e.g. 'fff', 'laser2d', 'cnc3'")
    material_grade: str | None = None
    profile_version: str | None = None
    work_envelope_mm: tuple[DecimalStr, DecimalStr, DecimalStr] | None = None
    permitted_bounds: dict[str, tuple[DecimalStr, DecimalStr]] = Field(
        default_factory=dict, description="Parameter name -> (min, max) approved range")
    parameters: dict[str, DecimalStr] = Field(
        default_factory=dict,
        description="Approved fixed values, e.g. kerf_mm, min_wall_mm, machine_rate_per_h")
    source: str = Field(min_length=1, description="Who/what established this capability")
    approved_by: str | None = None
    approved_at: datetime | None = None
    expires_at: datetime | None = None

    @property
    def unknown_fields(self) -> tuple[str, ...]:
        """Unknowns block recommendations (spec §03 Capability registry)."""
        names = ("material_grade", "profile_version", "work_envelope_mm", "approved_by",
                 "approved_at")
        return tuple(n for n in names if getattr(self, n) is None)

    def is_valid_at(self, when: datetime) -> bool:
        if self.approved_at is None or self.approved_by is None:
            return False
        return self.expires_at is None or when < self.expires_at


class Operation(_MIRModel):
    id: Identifier
    name: str
    resource_ids: tuple[Identifier, ...] = ()
    depends_on: tuple[Identifier, ...] = ()


class Range(_MIRModel):
    low: DecimalStr
    high: DecimalStr
    unit: str

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.low > self.high:
            raise ValueError("range low > high")
        return self


class CandidatePlan(_MIRModel):
    id: Identifier
    job_id: Identifier
    process: Identifier
    plan_revision: int = Field(ge=1)
    operations: tuple[Operation, ...] = ()
    predicted_time: Range | None = None
    predicted_cost: Range | None = None
    objective: str | None = None
    assumptions: tuple[str, ...] = ()
    blocked_requirements: tuple[Identifier, ...] = ()
    evidence_refs: tuple[Identifier, ...] = ()


class Measurement(_MIRModel):
    characteristic_id: Identifier
    value: DecimalStr
    unit: Unit
    instrument_id: str | None = None
    uncertainty: DecimalStr | None = Field(default=None, ge=0)
    reading_index: int = Field(default=1, ge=1)


class Outcome(_MIRModel):
    plan_id: Identifier
    plan_revision: int = Field(ge=1)
    run_id: Identifier
    machine_id: Identifier | None = None
    material_batch: str | None = None
    operator_id: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None
    measurements: tuple[Measurement, ...] = ()
    scrap: bool | None = None
    rework: bool | None = None
    deviations: tuple[str, ...] = ()
    values: dict[str, DecimalStr] = Field(
        default_factory=dict, description="Numeric observations, e.g. mass_g, print_time_min")
    observations: dict[str, str] = Field(
        default_factory=dict, description="Protocol log fields, e.g. filament_lot, ambient_c")
    failure_mode: str | None = Field(default=None, max_length=64,
                                     description="Failure taxonomy code; failed runs are kept")
    learning_permitted: bool = Field(
        default=False, description="Opt-in only: data owner must permit use for training")


class Review(_MIRModel):
    reviewer_id: Identifier
    reviewer_role: str = Field(min_length=1)
    decision: ReviewDecision
    reason: str = Field(min_length=1)
    corrections: dict[str, str] = Field(default_factory=dict)
    critical_blockers: tuple[str, ...] = ()
    source_versions: dict[str, str] = Field(
        default_factory=dict, description="e.g. {'part_revision': 'B', 'profile': 'v3'}")
    signed_at: datetime

    @model_validator(mode="after")
    def _approve_without_blockers(self) -> Self:
        if self.decision is ReviewDecision.APPROVE and self.critical_blockers:
            raise ValueError("cannot approve with open critical blockers")
        if self.decision is ReviewDecision.APPROVE and not self.source_versions:
            raise ValueError("approval must pin source_versions so changes can invalidate it")
        return self


class MIRDocument(_MIRModel):
    """Top-level envelope exported as the MIR JSON Schema."""

    mir_version: Literal["0.1.0", "0.2.0"] = MIR_VERSION
    part: PartRevision
    requirements: tuple[Requirement, ...] = ()
    features: tuple[Feature, ...] = ()
    capabilities: tuple[Capability, ...] = ()
    plans: tuple[CandidatePlan, ...] = ()
    outcomes: tuple[Outcome, ...] = ()
    reviews: tuple[Review, ...] = ()

    @model_validator(mode="after")
    def _unique_ids(self) -> Self:
        for name in ("requirements", "features", "capabilities", "plans"):
            ids = [x.id for x in getattr(self, name)]
            if len(ids) != len(set(ids)):
                raise ValueError(f"duplicate ids in {name}")
        feature_ids = {f.id for f in self.features}
        for r in self.requirements:
            missing = set(r.feature_refs) - feature_ids
            if missing:
                raise ValueError(
                    f"requirement {r.id} references unknown features {sorted(missing)}")
        return self
