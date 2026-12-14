"""Lab run plans for the FFF research protocol (spec §07, stages B–D).

* Stage B baseline: printers × coupon geometries × 3 repeats on the locked profile
  (2 × 2 × 3 = 12 runs), randomised within each printer/day block.
* Stage C DOE: a 2^4 full factorial over four approved two-level factors (16
  profile/orientation combinations) × 2 geometries × 2 printers = 64 runs, randomised
  within printer/day blocks, plus 16 replicates (one per combination) = 80.
* Stage D confirmation: 3 unseen geometry families × 2 printers × 2 repeats × 2 arms
  (baseline, recommended) = 24 blind runs. Operators see only run codes; the arm key
  is kept separately for the reviewer.

Every level is checked against the capability's approved bounds before a plan is
produced: an unsafe or unapproved setting can never appear on a run sheet.
"""

from __future__ import annotations

import itertools
import random
import secrets
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from manufac_ai.mir.models import Capability


class DoeError(ValueError):
    pass


@dataclass(frozen=True)
class Factor:
    name: str
    low: Any
    high: Any


def _numeric(value: Any) -> Decimal | None:
    """Numbers arrive as JSON strings too ("0.2"); only non-numeric text is categorical."""
    if isinstance(value, bool):
        return None
    try:
        v = Decimal(str(value).strip())
    except ArithmeticError:
        return None
    return v if v.is_finite() else None


def _check_level(cap: Capability, name: str, value: Any) -> None:
    v = _numeric(value)
    if v is not None and name in cap.permitted_bounds:
        lo, hi = cap.permitted_bounds[name]
        if not lo <= v <= hi:
            raise DoeError(f"{name}={value} is outside the approved range [{lo}, {hi}] "
                           f"of {cap.id}")
    elif v is not None:
        raise DoeError(f"{name} has no approved range in {cap.id}; numeric factors must be "
                       "bounded by the capability")


def _blocks(runs: list[dict[str, Any]], runs_per_day: int, rng: random.Random,
            day0: int = 1) -> list[dict[str, Any]]:
    """Assign days per printer, then shuffle inside each printer/day block."""
    out = []
    by_printer: dict[str, list[dict[str, Any]]] = {}
    for r in runs:
        by_printer.setdefault(r["printer"], []).append(r)
    for printer in sorted(by_printer):
        rs = by_printer[printer]
        rng.shuffle(rs)  # balance factor levels across days
        for i, r in enumerate(rs):
            r["day"] = day0 + i // runs_per_day
        days: dict[int, list[dict[str, Any]]] = {}
        for r in rs:
            days.setdefault(r["day"], []).append(r)
        for d in sorted(days):
            block = days[d]
            rng.shuffle(block)
            for k, r in enumerate(block, start=1):
                r["slot"] = k
            out.extend(block)
    out.sort(key=lambda r: (r["day"], r["printer"], r["slot"]))
    return out


def stage_b(cap: Capability, printers: list[str], geometries: list[str], *, repeats: int = 3,
            seed: int, runs_per_day: int = 6) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    runs = [{"stage": "B", "printer": p, "geometry": g, "repeat": k, "profile": cap.id,
             "profile_version": cap.profile_version, "settings": "locked"}
            for p in printers for g in geometries for k in range(1, repeats + 1)]
    return _label(_blocks(runs, runs_per_day, rng), "B")


def stage_c(cap: Capability, factors: list[Factor], printers: list[str],
            geometries: list[str], *, seed: int, replicates: int = 16,
            runs_per_day: int = 8) -> list[dict[str, Any]]:
    if len(factors) != 4:
        raise DoeError("stage C uses a 2^4 design: give exactly four two-level factors")
    for f in factors:
        _check_level(cap, f.name, f.low)
        _check_level(cap, f.name, f.high)
    combos = [dict(zip([f.name for f in factors], levels, strict=True))
              for levels in itertools.product(*[(f.low, f.high) for f in factors])]
    rng = random.Random(seed)
    runs = [{"stage": "C", "combo": i + 1, "printer": p, "geometry": g, "replicate": False,
             "profile": cap.id, "profile_version": cap.profile_version, "settings": c}
            for i, c in enumerate(combos) for p in printers for g in geometries]
    order = list(range(len(combos)))
    rng.shuffle(order)
    for k, i in enumerate(order[:replicates]):
        runs.append({"stage": "C", "combo": i + 1, "printer": printers[k % len(printers)],
                     "geometry": geometries[(k // len(printers)) % len(geometries)],
                     "replicate": True, "profile": cap.id,
                     "profile_version": cap.profile_version, "settings": combos[i]})
    return _label(_blocks(runs, runs_per_day, rng), "C")


def stage_d(baseline: Capability, recommended: dict[str, Any], rec_cap: Capability,
            printers: list[str], families: list[str], *, repeats: int = 2, seed: int,
            runs_per_day: int = 6) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """Returns (run sheet without the arm, unblinding key run_code -> arm)."""
    if len(families) < 3:
        raise DoeError("confirmation needs at least 3 unseen geometry families")
    for k, v in recommended.items():
        _check_level(rec_cap, k, v)
    rng = random.Random(seed)
    runs, key = [], {}
    for fam in families:
        for p in printers:
            for r in range(1, repeats + 1):
                for arm in ("baseline", "recommended"):
                    code = "D-" + secrets.token_hex(3).upper()
                    key[code] = arm
                    cap = baseline if arm == "baseline" else rec_cap
                    runs.append({"stage": "D", "code": code, "printer": p, "geometry": fam,
                                 "repeat": r, "profile": cap.id,
                                 "profile_version": cap.profile_version,
                                 "settings": "locked" if arm == "baseline" else recommended})
    runs = _blocks(runs, runs_per_day, rng)
    for i, r in enumerate(runs, start=1):
        r["run_no"] = i
    return runs, key


def _label(runs: list[dict[str, Any]], stage: str) -> list[dict[str, Any]]:
    for i, r in enumerate(runs, start=1):
        r["run_no"] = i
        r["code"] = f"{stage}-{i:03d}"
    return runs


LOG_FIELDS = ("ambient_c", "ambient_rh_pct", "filament_lot", "filament_dried",
              "slicer", "profile_hash", "machine_firmware", "operator", "start", "end",
              "energy_wh", "mass_g", "support_removed", "rework", "failure_mode",
              "measurement_instrument", "readings")

FAILURE_MODES = ("none", "warping", "layer_shift", "under_extrusion", "stringing",
                 "bed_adhesion", "nozzle_clog", "support_failure", "dimensional",
                 "other")


def run_sheet_csv(runs: list[dict[str, Any]]) -> str:
    """Operator run sheet with blank protocol-log columns (failed runs are kept)."""
    import csv
    import io

    cols = ["run_no", "code", "day", "slot", "printer", "geometry", "profile",
            "profile_version", "settings", *LOG_FIELDS]
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(cols)
    for r in runs:
        settings = r["settings"] if isinstance(r["settings"], str) else "; ".join(
            f"{k}={v}" for k, v in r["settings"].items())
        w.writerow([r.get("run_no"), r.get("code"), r.get("day"), r.get("slot"),
                    r["printer"], r["geometry"], r["profile"], r["profile_version"], settings,
                    *[""] * len(LOG_FIELDS)])
    return "﻿" + buf.getvalue()
