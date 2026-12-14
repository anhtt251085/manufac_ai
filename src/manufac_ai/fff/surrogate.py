"""Calibrated, constrained prediction for FFF (spec §06 Surrogate, E5).

* :class:`BiasModel` corrects slicer estimates (time, mass) with this site's measured
  runs: multiplicative bias on the log scale with a split-conformal interval.
* :class:`ResponseSurface` is a small ridge-regularised RSM (linear, then quadratic
  and interaction terms when the data allow) with jackknife+ prediction intervals
  (Barber et al., 2021). It refuses to extrapolate: every numeric input must lie
  inside the range seen in training, and every categorical level must have been seen.
* :func:`grouped_coverage` measures interval coverage with whole groups held out
  (print run, printer or geometry family), as spec §08 requires for claims.

Too little data gives an explicit abstention, never a confident number.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

import numpy as np

MIN_BIAS_RUNS = 9  # smallest n for which a 90% split-conformal interval is finite
MIN_RSM_RUNS = 12


class NotCalibrated(ValueError):
    """Abstention: not enough independent data, or the input is out of range."""


def _conformal_q(residuals: np.ndarray, alpha: float) -> float:
    n = len(residuals)
    k = math.ceil((n + 1) * (1 - alpha))
    if k > n:
        raise NotCalibrated(f"{n} runs are too few for a {100 * (1 - alpha):.0f}% interval")
    return float(np.sort(residuals)[k - 1])


@dataclass
class BiasModel:
    """actual = slicer × exp(b); interval from absolute log-residuals."""

    alpha: float = 0.1
    log_bias: float = 0.0
    q: float = math.inf
    n: int = 0

    def fit(self, slicer: list[float], actual: list[float]) -> BiasModel:
        s, a = np.asarray(slicer, float), np.asarray(actual, float)
        ok = (s > 0) & (a > 0)
        s, a = s[ok], a[ok]
        self.n = len(s)
        if self.n < MIN_BIAS_RUNS:
            raise NotCalibrated(f"{self.n} measured runs; at least {MIN_BIAS_RUNS} are needed")
        r = np.log(a / s)
        self.log_bias = float(np.median(r))
        self.q = _conformal_q(np.abs(r - self.log_bias), self.alpha)
        return self

    def predict(self, slicer_value: float) -> tuple[float, float, float]:
        if self.n < MIN_BIAS_RUNS:
            raise NotCalibrated("bias model is not fitted")
        mid = slicer_value * math.exp(self.log_bias)
        return (slicer_value * math.exp(self.log_bias - self.q), mid,
                slicer_value * math.exp(self.log_bias + self.q))

    def to_dict(self) -> dict[str, Any]:
        return {"n": self.n, "bias_factor": round(math.exp(self.log_bias), 4),
                "interval_factor": [round(math.exp(self.log_bias - self.q), 4),
                                    round(math.exp(self.log_bias + self.q), 4)],
                "coverage_target": 1 - self.alpha}


@dataclass
class ResponseSurface:
    numeric: tuple[str, ...]
    categorical: tuple[str, ...] = ()
    alpha: float = 0.1
    ridge: float = 1e-3
    terms: str = "auto"  # "linear" | "quadratic" | "auto"
    _levels: dict[str, list[Any]] = field(default_factory=dict)
    _lo: np.ndarray | None = None
    _hi: np.ndarray | None = None
    _mu: np.ndarray | None = None
    _sd: np.ndarray | None = None
    _loo: list[np.ndarray] = field(default_factory=list)
    _res: np.ndarray | None = None
    _beta: np.ndarray | None = None
    _quad: bool = False
    n: int = 0

    # ------------------------------------------------------------- features
    def _raw(self, rows: list[dict[str, Any]]) -> np.ndarray:
        return np.array([[float(r[k]) for k in self.numeric] for r in rows], float).reshape(
            len(rows), len(self.numeric))

    def _design(self, rows: list[dict[str, Any]]) -> np.ndarray:
        z = (self._raw(rows) - self._mu) / self._sd
        cols = [np.ones(len(rows)), *z.T]
        if self._quad:
            m = z.shape[1]
            cols += [z[:, i] ** 2 for i in range(m)]
            cols += [z[:, i] * z[:, j] for i in range(m) for j in range(i + 1, m)]
        for c in self.categorical:
            for lev in self._levels[c][1:]:
                cols.append(np.array([1.0 if r[c] == lev else 0.0 for r in rows]))
        return np.column_stack(cols)

    def _solve(self, X: np.ndarray, y: np.ndarray) -> np.ndarray:
        reg = self.ridge * np.eye(X.shape[1])
        reg[0, 0] = 0.0
        return np.linalg.solve(X.T @ X + reg, X.T @ y)

    # ------------------------------------------------------------------ fit
    def fit(self, rows: list[dict[str, Any]], y: list[float]) -> ResponseSurface:
        self.n = len(rows)
        if self.n < MIN_RSM_RUNS:
            raise NotCalibrated(f"{self.n} runs; at least {MIN_RSM_RUNS} are needed")
        yv = np.asarray(y, float)
        raw = self._raw(rows)
        self._lo, self._hi = raw.min(axis=0), raw.max(axis=0)
        self._mu = raw.mean(axis=0)
        self._sd = np.where(raw.std(axis=0) > 0, raw.std(axis=0), 1.0)
        self._levels = {c: sorted({r[c] for r in rows}, key=str) for c in self.categorical}
        m = len(self.numeric)
        n_quad = 1 + 2 * m + m * (m - 1) // 2 + sum(len(v) - 1 for v in self._levels.values())
        self._quad = self.terms == "quadratic" or (self.terms == "auto" and self.n >= 3 * n_quad)
        X = self._design(rows)
        if X.shape[1] >= self.n:
            raise NotCalibrated("more model terms than runs")
        self._beta = self._solve(X, yv)
        self._loo, res = [], []
        for i in range(self.n):
            keep = np.arange(self.n) != i
            b = self._solve(X[keep], yv[keep])
            self._loo.append(b)
            res.append(abs(yv[i] - X[i] @ b))
        self._res = np.asarray(res)
        _conformal_q(self._res, self.alpha)  # raises if n is too small for alpha
        return self

    def check_domain(self, row: dict[str, Any]) -> None:
        x = self._raw([row])[0]
        span = self._hi - self._lo
        tol = 1e-9 + 1e-6 * np.abs(span)
        for k, v, lo, hi, t in zip(self.numeric, x, self._lo, self._hi, tol, strict=True):
            if v < lo - t or v > hi + t:
                raise NotCalibrated(f"{k}={v:g} is outside the calibrated range "
                                    f"[{lo:g}, {hi:g}]; no extrapolation")
        for c in self.categorical:
            if row[c] not in self._levels[c]:
                raise NotCalibrated(f"{c}={row[c]!r} was not in the calibration data")

    def predict(self, row: dict[str, Any]) -> tuple[float, float, float]:
        """(low, point, high) jackknife+ interval at nominal 1 - alpha."""
        if self._beta is None:
            raise NotCalibrated("model is not fitted")
        self.check_domain(row)
        x = self._design([row])[0]
        loo = np.array([x @ b for b in self._loo])
        lo_set, hi_set = loo - self._res, loo + self._res
        n = self.n
        k_hi = math.ceil((1 - self.alpha) * (n + 1))
        k_lo = math.floor(self.alpha * (n + 1))
        if k_hi > n or k_lo < 1:
            raise NotCalibrated("too few runs for this interval")
        return (float(np.sort(lo_set)[k_lo - 1]), float(x @ self._beta),
                float(np.sort(hi_set)[k_hi - 1]))


def grouped_coverage(rows: list[dict[str, Any]], y: list[float], groups: list[Any], *,
                     numeric: tuple[str, ...], categorical: tuple[str, ...] = (),
                     alpha: float = 0.1) -> dict[str, Any]:
    """Leave-one-group-out coverage of ResponseSurface intervals (spec E5)."""
    levels = sorted(set(groups), key=str)
    hits = total = abstained = 0
    widths: list[float] = []
    for g in levels:
        tr = [i for i, gg in enumerate(groups) if gg != g]
        te = [i for i, gg in enumerate(groups) if gg == g]
        try:
            m = ResponseSurface(numeric, categorical, alpha=alpha).fit(
                [rows[i] for i in tr], [y[i] for i in tr])
        except NotCalibrated:
            abstained += len(te)
            continue
        for i in te:
            try:
                lo, _, hi = m.predict(rows[i])
            except NotCalibrated:
                abstained += 1
                continue
            total += 1
            widths.append(hi - lo)
            hits += lo <= y[i] <= hi
    cov = hits / total if total else None
    sufficient = total >= 30 and len(levels) >= 5
    target = (0.85, 0.95)
    if cov is None or not sufficient:
        verdict = "exploratory: not enough independent runs; gather more data"
    elif target[0] <= cov <= target[1]:
        verdict = "pass"
    else:
        verdict = "fail: intervals are mis-calibrated; abstain and gather more data"
    return {"nominal": 1 - alpha, "coverage": None if cov is None else round(cov, 4),
            "evaluated": total, "abstained": abstained, "groups": len(levels),
            "median_width": None if not widths else round(float(np.median(widths)), 6),
            "target": list(target), "verdict": verdict}


def pareto_ranks(points: list[tuple[float, ...]]) -> list[int]:
    """Non-dominated sorting (all objectives minimised); rank 0 is the Pareto front."""
    n = len(points)
    ranks = [-1] * n
    remaining = set(range(n))
    r = 0
    while remaining:
        front = [i for i in remaining if not any(
            all(a <= b for a, b in zip(points[j], points[i], strict=True))
            and any(a < b for a, b in zip(points[j], points[i], strict=True))
            for j in remaining if j != i)]
        for i in front:
            ranks[i] = r
        remaining -= set(front)
        r += 1
    return ranks
