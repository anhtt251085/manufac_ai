"""Gate analyses for the FFF research module (spec §10 E4).

E4: 24 blind matched runs. Target: ≥10% median reduction in time *or* cost per run
at no worse first-pass dimensional conformance. Report paired differences with a
confidence interval; when the interval is inconclusive, say so and recommend more runs.
"""

from __future__ import annotations

import random
from statistics import median
from typing import Any

MIN_RUNS = 24  # matched runs (= 12 baseline/recommended pairs)


def _boot_ci(values: list[float], *, seed: int = 0, n: int = 4000,
             level: float = 0.95) -> tuple[float, float]:
    rng = random.Random(seed)
    meds = sorted(median(rng.choices(values, k=len(values))) for _ in range(n))
    lo = meds[int((1 - level) / 2 * n)]
    hi = meds[min(n - 1, int((1 + level) / 2 * n))]
    return lo, hi


def paired_comparison(runs: list[dict[str, Any]], *, keys: tuple[str, ...] = (
        "geometry", "printer", "repeat"), target: float = 0.10, seed: int = 0) -> dict[str, Any]:
    """``runs`` items: arm ('baseline'|'recommended'), the pairing keys, time_min,
    cost, conforming (bool). Returns paired reductions and the E4 verdict."""
    pairs: dict[tuple[Any, ...], dict[str, dict[str, Any]]] = {}
    for r in runs:
        pairs.setdefault(tuple(r[k] for k in keys), {})[r["arm"]] = r
    complete = [v for v in pairs.values() if "baseline" in v and "recommended" in v]
    out: dict[str, Any] = {"pairs": len(complete), "unpaired": len(pairs) - len(complete)}
    if len(complete) < 6:
        out["verdict"] = "inconclusive: too few complete pairs"
        return out
    for metric in ("time_min", "cost"):
        red = [1 - float(v["recommended"][metric]) / float(v["baseline"][metric])
               for v in complete if float(v["baseline"][metric]) > 0]
        lo, hi = _boot_ci(red, seed=seed)
        out[metric] = {"median_reduction": round(median(red), 4),
                       "ci95": [round(lo, 4), round(hi, 4)], "n": len(red)}
    conf_b = sum(bool(v["baseline"]["conforming"]) for v in complete) / len(complete)
    conf_r = sum(bool(v["recommended"]["conforming"]) for v in complete) / len(complete)
    worse = sum(bool(v["baseline"]["conforming"]) and not bool(v["recommended"]["conforming"])
                for v in complete)
    better = sum(not bool(v["baseline"]["conforming"]) and bool(v["recommended"]["conforming"])
                 for v in complete)
    out["conformance"] = {"baseline": round(conf_b, 4), "recommended": round(conf_r, 4),
                          "pairs_worse": worse, "pairs_better": better}
    hit = any(out[m]["median_reduction"] >= target and out[m]["ci95"][0] > 0
              for m in ("time_min", "cost"))
    no_worse = conf_r >= conf_b
    if hit and no_worse and 2 * len(complete) >= MIN_RUNS:
        out["verdict"] = "pass"
    elif not no_worse:
        out["verdict"] = "fail: first-pass conformance is worse"
    elif any(out[m]["ci95"][0] <= 0 <= out[m]["ci95"][1] for m in ("time_min", "cost")) \
            or 2 * len(complete) < MIN_RUNS:
        out["verdict"] = "inconclusive: expand the confirmation runs"
    else:
        out["verdict"] = "fail: reduction below target"
    return out
