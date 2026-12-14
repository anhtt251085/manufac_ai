"""Job/plan lifecycle (Technical Spec v0.2 §04).

DRAFT -> NEEDS_INPUT | UNSUPPORTED -> REVIEW_READY -> APPROVED_ADVISORY -> EXPORTED

* There is deliberately no ACCEPTED part state: the software never accepts parts.
* Any change to a pinned source version (part revision, profile, capability)
  invalidates an approval and sends the job back to REVIEW_READY.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum


class JobState(StrEnum):
    DRAFT = "DRAFT"
    NEEDS_INPUT = "NEEDS_INPUT"
    UNSUPPORTED = "UNSUPPORTED"
    REVIEW_READY = "REVIEW_READY"
    APPROVED_ADVISORY = "APPROVED_ADVISORY"
    EXPORTED = "EXPORTED"


ALLOWED: dict[JobState, frozenset[JobState]] = {
    JobState.DRAFT: frozenset({JobState.NEEDS_INPUT, JobState.UNSUPPORTED,
                               JobState.REVIEW_READY}),
    JobState.NEEDS_INPUT: frozenset({JobState.DRAFT, JobState.REVIEW_READY,
                                     JobState.UNSUPPORTED}),
    JobState.UNSUPPORTED: frozenset({JobState.DRAFT}),
    JobState.REVIEW_READY: frozenset({JobState.APPROVED_ADVISORY, JobState.NEEDS_INPUT,
                                      JobState.DRAFT}),
    JobState.APPROVED_ADVISORY: frozenset({JobState.EXPORTED, JobState.REVIEW_READY}),
    JobState.EXPORTED: frozenset({JobState.REVIEW_READY}),
}


class TransitionError(RuntimeError):
    pass


@dataclass(frozen=True)
class Transition:
    src: JobState
    dst: JobState
    actor: str
    reason: str
    at: datetime


@dataclass
class Lifecycle:
    """In-memory lifecycle with an append-only audit trail."""

    state: JobState = JobState.DRAFT
    pinned_versions: dict[str, str] = field(default_factory=dict)
    history: list[Transition] = field(default_factory=list)

    def transition(self, dst: JobState, *, actor: str, reason: str) -> None:
        if dst not in ALLOWED[self.state]:
            raise TransitionError(f"{self.state} -> {dst} is not allowed")
        self.history.append(Transition(self.state, dst, actor, reason, datetime.now(UTC)))
        self.state = dst

    def approve(self, *, actor: str, source_versions: dict[str, str], reason: str) -> None:
        if not source_versions:
            raise TransitionError("approval must pin source versions")
        self.transition(JobState.APPROVED_ADVISORY, actor=actor, reason=reason)
        self.pinned_versions = dict(source_versions)

    def notify_source_change(self, key: str, new_version: str, *, actor: str = "system") -> bool:
        """Report a new version of a source. Returns True if an approval was invalidated."""
        if self.state not in (JobState.APPROVED_ADVISORY, JobState.EXPORTED):
            return False
        if self.pinned_versions.get(key) == new_version:
            return False
        old = self.pinned_versions.get(key, "<unpinned>")
        self.transition(JobState.REVIEW_READY, actor=actor,
                        reason=f"approval invalidated: {key} changed {old} -> {new_version}")
        self.pinned_versions = {}
        return True

    def can_export(self, current_versions: dict[str, str]) -> bool:
        """Stale revisions cannot export (FR03)."""
        return (self.state in (JobState.APPROVED_ADVISORY, JobState.EXPORTED)
                and bool(self.pinned_versions)
                and all(current_versions.get(k) == v for k, v in self.pinned_versions.items()))
