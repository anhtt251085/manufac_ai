"""Process adapter contract (Technical Spec v0.2 §03).

Every adapter shares MIR inputs/outputs; physics and validation stay per-process.
Unsupported input yields an explicit :class:`Abstention` -- never a best guess.
Exports are non-executable reviewed artifacts (no G-code, no machine writes).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from manufac_ai.mir.models import CandidatePlan, Capability, PartRevision, Range, Requirement
from manufac_ai.units import Unit


@dataclass(frozen=True)
class Abstention:
    reasons: tuple[str, ...]

    def __bool__(self) -> bool:  # truthy "we abstain"
        return True


@dataclass(frozen=True)
class Scope:
    supported: tuple[str, ...]  # requirement ids in scope
    unsupported: dict[str, str]  # requirement id -> reason

    @property
    def fully_supported(self) -> bool:
        return not self.unsupported


@dataclass(frozen=True)
class Flag:
    code: str
    message: str
    requirement_id: str | None = None
    critical: bool = False


@dataclass(frozen=True)
class Estimate:
    value: Range
    assumptions: tuple[str, ...]


@dataclass(frozen=True)
class ValidationReport:
    checks: dict[str, bool]
    unknowns: tuple[str, ...] = ()

    @property
    def passed(self) -> bool:
        return all(self.checks.values()) and not self.unknowns


@dataclass(frozen=True)
class AdapterManifest:
    key: str  # e.g. "inspect.v1"
    units: tuple[Unit, ...]
    materials: tuple[str, ...] = ()
    operations: tuple[str, ...] = ()
    evidence_requirements: tuple[str, ...] = ()
    notes: tuple[str, ...] = field(default=())


class ProcessAdapter(ABC):
    manifest: AdapterManifest

    @abstractmethod
    def supports(self, part: PartRevision, requirements: list[Requirement],
                 capability: Capability | None) -> Scope | Abstention: ...

    @abstractmethod
    def analyze(self, part: PartRevision, requirements: list[Requirement]) -> list[Flag]: ...

    @abstractmethod
    def propose(self, part: PartRevision, requirements: list[Requirement],
                capability: Capability | None) -> list[CandidatePlan] | Abstention: ...

    @abstractmethod
    def estimate(self, plan: CandidatePlan) -> Estimate | Abstention: ...

    @abstractmethod
    def validate(self, plan: CandidatePlan) -> ValidationReport: ...

    @abstractmethod
    def export(self, plan: CandidatePlan, *, approved: bool) -> dict[str, Any]:
        """Return a non-executable artifact. Must refuse when ``approved`` is False."""
