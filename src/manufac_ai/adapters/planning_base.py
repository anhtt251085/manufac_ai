"""Shared contract for geometry-driven process adapters (fff.v1, laser2d.v1, cnc3.v1).

Same six verbs as :class:`manufac_ai.adapters.base.ProcessAdapter` (spec §03), with
one input object, :class:`PlanContext`, so adapters receive geometry evidence,
confirmed requirements and approved capabilities together.

Rules every adapter follows:

* A capability that is not approved, has expired, or lacks a required parameter
  is *unknown*. Unknowns block recommendations; they are never filled with defaults.
* Proposals are candidates only. A person approves one; the software never
  starts a machine, slicer or CAM program, and exports are not executable.
* Every estimate is a range with its assumptions. An estimate that is not
  calibrated on this site's measured runs says so.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from manufac_ai.adapters.base import Abstention, AdapterManifest, Flag, ValidationReport
from manufac_ai.mir.models import CandidatePlan, Capability, Range, Requirement


@dataclass(frozen=True)
class PlanContext:
    job_id: str
    part_id: str
    geometry: dict[str, Any] | None  # sandbox analysis of the job's geometry file
    geometry_sha: str | None
    requirements: tuple[Requirement, ...] = ()  # confirmed requirements only
    capabilities: tuple[Capability, ...] = ()
    quantity: int = 1
    options: dict[str, Any] = field(default_factory=dict)
    calibration: dict[str, Any] = field(default_factory=dict)  # per capability id
    now: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass(frozen=True)
class Candidate:
    plan: CandidatePlan
    detail: dict[str, Any]  # adapter-specific evidence shown to the reviewer
    capability_id: str
    capability_version: int


def usable_capabilities(ctx: PlanContext, process: str,
                        required: tuple[str, ...]) -> tuple[list[Capability], dict[str, str]]:
    """Split capabilities into usable ones and reasons for the rest."""
    ok: list[Capability] = []
    why: dict[str, str] = {}
    for c in ctx.capabilities:
        if c.process != process:
            continue
        if not c.is_valid_at(ctx.now):
            why[c.id] = "not approved or expired"
            continue
        missing = [p for p in required if p not in c.parameters]
        unknown = [u for u in c.unknown_fields if u not in ("material_grade",)]
        if missing or unknown:
            why[c.id] = "unknown: " + ", ".join(missing + unknown)
            continue
        ok.append(c)
    return ok, why


def rng(low: float, high: float, unit: str, places: int = 2) -> Range:
    q = Decimal(1).scaleb(-places)
    lo, hi = Decimal(str(low)).quantize(q), Decimal(str(high)).quantize(q)
    return Range(low=min(lo, hi), high=max(lo, hi), unit=unit)


def currency(ctx: PlanContext) -> str:
    """Currency label for cost ranges; rates in capabilities are in this currency."""
    return str(ctx.options.get("currency", "VND"))[:8]


def cost_places(ctx: PlanContext) -> int:
    return 0 if currency(ctx) in ("VND", "JPY", "KRW") else 2


def p(c: Capability, name: str) -> float:
    return float(c.parameters[name])


class PlanningAdapter(ABC):
    manifest: AdapterManifest
    process: str
    required_parameters: tuple[str, ...] = ()

    @abstractmethod
    def supports(self, ctx: PlanContext) -> Abstention | dict[str, Any]: ...

    @abstractmethod
    def analyze(self, ctx: PlanContext) -> list[Flag]: ...

    @abstractmethod
    def propose(self, ctx: PlanContext) -> list[Candidate] | Abstention: ...

    @abstractmethod
    def validate(self, ctx: PlanContext, cand: Candidate) -> ValidationReport: ...

    def estimate(self, ctx: PlanContext, cand: Candidate) -> tuple[Range | None, Range | None]:
        return cand.plan.predicted_time, cand.plan.predicted_cost

    def export(self, cand: Candidate, *, approved: bool) -> dict[str, Any]:
        if not approved:
            raise PermissionError("export requires an approved, current plan")
        return {"format": self.manifest.key, "executable": False,
                "notice": "Advisory plan. A qualified person transfers settings to the "
                          "machine software and approves every manufacturing decision.",
                "plan": cand.plan.model_dump(mode="json"), "detail": cand.detail}
