"""ISO 286-1/-2 limits for common fits, nominal sizes above 0 up to 500 mm.

Scope is deliberately limited to the fits used on most general machining drawings:

* shafts ``d e f g h js k m n p`` and holes ``D E F G H JS`` for IT4–IT13;
* holes ``K M N`` for IT6–IT8 and ``P`` for IT6–IT7 (the ``+Δ`` rule of ISO 286-1).

Anything outside that scope returns ``None``: the callout then stays
"fit not resolved" for a person to enter. Limits found here are still marked as
*inferred* by the parser, so every one is confirmed by a reviewer before use.
Values are exact integers in micrometres taken from ISO 286-1 Table 1 (IT grades)
and Tables 2–3 (fundamental deviations).
"""

from __future__ import annotations

import re
from decimal import Decimal

# Upper bounds (inclusive) of the nominal size steps, mm. Lower bound is exclusive
# (the first step is 0 < D <= 3).
_STEPS = (3, 6, 10, 18, 30, 50, 80, 120, 180, 250, 315, 400, 500)

IT: dict[int, tuple[int, ...]] = {
    4: (3, 4, 4, 5, 6, 7, 8, 10, 12, 14, 16, 18, 20),
    5: (4, 5, 6, 8, 9, 11, 13, 15, 18, 20, 23, 25, 27),
    6: (6, 8, 9, 11, 13, 16, 19, 22, 25, 29, 32, 36, 40),
    7: (10, 12, 15, 18, 21, 25, 30, 35, 40, 46, 52, 57, 63),
    8: (14, 18, 22, 27, 33, 39, 46, 54, 63, 72, 81, 89, 97),
    9: (25, 30, 36, 43, 52, 62, 74, 87, 100, 115, 130, 140, 155),
    10: (40, 48, 58, 70, 84, 100, 120, 140, 160, 185, 210, 230, 250),
    11: (60, 75, 90, 110, 130, 160, 190, 220, 250, 290, 320, 360, 400),
    12: (100, 120, 150, 180, 210, 250, 300, 350, 400, 460, 520, 570, 630),
    13: (140, 180, 220, 270, 330, 390, 460, 540, 630, 720, 810, 890, 970),
}

# Shaft upper deviation es (a..h), micrometres.
_SHAFT_ES: dict[str, tuple[int, ...]] = {
    "d": (-20, -30, -40, -50, -65, -80, -100, -120, -145, -170, -190, -210, -230),
    "e": (-14, -20, -25, -32, -40, -50, -60, -72, -85, -100, -110, -125, -135),
    "f": (-6, -10, -13, -16, -20, -25, -30, -36, -43, -50, -56, -62, -68),
    "g": (-2, -4, -5, -6, -7, -9, -10, -12, -14, -15, -17, -18, -20),
    "h": (0,) * 13,
}
# Shaft lower deviation ei (k..p), micrometres. ``k`` applies to IT4–IT7 only.
_SHAFT_EI: dict[str, tuple[int, ...]] = {
    "k": (0, 1, 1, 1, 2, 2, 2, 3, 3, 4, 4, 4, 5),
    "m": (2, 4, 6, 7, 8, 9, 11, 13, 15, 17, 20, 21, 23),
    "n": (4, 8, 10, 12, 15, 17, 20, 23, 27, 31, 34, 37, 40),
    "p": (6, 12, 15, 18, 22, 26, 32, 37, 43, 50, 56, 62, 68),
}

_FIT = re.compile(r"^([A-Za-z]{1,2})(\d{1,2})$")


def _step(nominal: Decimal) -> int | None:
    if nominal <= 0 or nominal > 500:
        return None
    for i, top in enumerate(_STEPS):
        if nominal <= top:
            return i
    return None


def deviations_um(nominal: Decimal, code: str) -> tuple[int, int] | None:
    """(lower, upper) deviation in micrometres for e.g. ``H7`` or ``g6``; None if unsupported."""
    m = _FIT.match(code.strip())
    if m is None:
        return None
    letter, grade = m.group(1), int(m.group(2))
    i = _step(nominal)
    if i is None or grade not in IT:
        return None
    it = IT[grade][i]
    low = letter.lower()
    is_hole = letter[0].isupper()
    if letter not in (low, low.upper()):  # mixed case such as "Js" is not a valid symbol
        return None

    if low == "js":
        half = (it - 1 if grade in range(7, 12) and it % 2 else it) // 2
        return (-half, half)
    if not is_hole:
        if low in _SHAFT_ES:
            es = _SHAFT_ES[low][i]
            return (es - it, es)
        if low in _SHAFT_EI:
            if low == "k" and grade > 7:
                return None
            ei = _SHAFT_EI[low][i]
            return (ei, ei + it)
        return None
    # Holes: A..H mirror the shaft deviation (EI = -es).
    if low in _SHAFT_ES:
        ei = -_SHAFT_ES[low][i]
        return (ei, ei + it)
    if low in ("k", "m", "n", "p"):
        max_grade = 7 if low == "p" else 8
        if grade < 6 or grade > max_grade:
            return None
        if low == "m" and grade == 6 and i == _STEPS.index(315):
            es = -9  # ISO 286-2 special case for M6, 250 < D <= 315
        else:
            delta = 0 if i == 0 else it - IT[grade - 1][i]
            es = -_SHAFT_EI[low][i] + delta
        return (es - it, es)
    return None


def fit_limits(nominal: Decimal, fit: str) -> tuple[Decimal, Decimal] | None:
    """Absolute (lower, upper) limits in mm for a single tolerance class on a mm drawing.

    Fit pairs such as ``H7/g6`` return None: on a part drawing it is not certain which
    half applies, so a person must decide.
    """
    if "/" in fit:
        return None
    dev = deviations_um(nominal, fit)
    if dev is None:
        return None
    k = Decimal("0.001")
    return nominal + dev[0] * k, nominal + dev[1] * k
