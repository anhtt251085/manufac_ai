"""Asset/license register and gate (Technical Spec v0.2 §08–§09)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass
from pathlib import Path

VALID_STATUS = {"approved", "quarantine", "excluded"}
VALID_PURPOSES = {"research", "commercial_training", "commercial_runtime", "benchmark", "docs"}
COMMERCIAL = {"commercial_training", "commercial_runtime"}
NONCOMMERCIAL_MARKERS = ("-NC", "NONCOMMERCIAL")
COPYLEFT_NETWORK = ("AGPL",)
REQUIRED = ("id", "kind", "url", "license", "license_verified", "status", "permitted_purposes",
            "owner", "deletion_policy")
# Assets owned by the licensor are exempt from the NC rule (TLA can grant itself rights).
SELF_OWNERS = {"TLA"}


@dataclass(frozen=True)
class Asset:
    id: str
    kind: str
    url: str
    license: str
    license_verified: bool
    status: str
    permitted_purposes: tuple[str, ...]
    owner: str
    deletion_policy: str
    ref: str = ""
    notes: str = ""


def load(path: Path) -> list[Asset]:
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    assets = []
    for raw in data.get("asset", []):
        missing = [k for k in REQUIRED if k not in raw]
        if missing:
            raise ValueError(f"asset {raw.get('id', '?')}: missing {missing}")
        assets.append(Asset(**{**raw, "permitted_purposes": tuple(raw["permitted_purposes"])}))
    return assets


def check(assets: list[Asset]) -> list[str]:
    """Return a list of violations; empty means the gate passes."""
    errors: list[str] = []
    seen: set[str] = set()
    for a in assets:
        if a.id in seen:
            errors.append(f"{a.id}: duplicate id")
        seen.add(a.id)
        if a.status not in VALID_STATUS:
            errors.append(f"{a.id}: invalid status {a.status!r}")
        bad = set(a.permitted_purposes) - VALID_PURPOSES
        if bad:
            errors.append(f"{a.id}: unknown purposes {sorted(bad)}")
        lic = a.license.upper()
        commercial = set(a.permitted_purposes) & COMMERCIAL
        if (not a.license_verified or lic == "VERIFY") and a.status == "approved":
            errors.append(f"{a.id}: unverified license cannot be approved (quarantine it)")
        if (not a.license_verified or lic == "VERIFY") and commercial:
            errors.append(f"{a.id}: unverified license cannot allow {sorted(commercial)}")
        if any(m in lic for m in NONCOMMERCIAL_MARKERS) and commercial \
                and a.owner not in SELF_OWNERS:
            errors.append(f"{a.id}: non-commercial license allows {sorted(commercial)}")
        if any(m in lic for m in COPYLEFT_NETWORK) and a.status != "excluded":
            errors.append(f"{a.id}: AGPL component must stay excluded until legal review")
        if a.status == "excluded" and commercial:
            errors.append(f"{a.id}: excluded asset cannot allow {sorted(commercial)}")
    return errors


def allowed(assets: list[Asset], asset_id: str, purpose: str) -> bool:
    """Runtime check used by training/ingest code before touching an asset."""
    for a in assets:
        if a.id == asset_id:
            return a.status != "excluded" and purpose in a.permitted_purposes and (
                a.status == "approved" or purpose in {"research", "benchmark"})
    return False
