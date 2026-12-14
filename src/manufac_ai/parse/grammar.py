"""Deterministic grammar for drawing callouts (FR01/FR02).

Design rules:

* Numbers are kept as ``Decimal`` built from the written digits; no float ever.
* A callout that does not match a known form is reported as unparsed, not guessed.
* Limits computed from a general tolerance are marked ``inferred`` by the caller,
  so a reviewer must confirm them.
* Fits (``Ø10 H7``) keep the nominal and leave limits unknown: ISO 286 lookups
  are not implemented yet, and an approximate lookup would be worse than none.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum

from manufac_ai.mir.models import RequirementType
from manufac_ai.units import Unit

GDT_SYMBOLS = set("⌖⏤⏥⌭⌯∥⊥∠◎↗⌓⌒⟂▱")
_NUM = r"(?:\d+(?:\.\d+)?|\.\d+)"
_SNUM = rf"[+\-]?\s*{_NUM}"


class TolSource(StrEnum):
    EXPLICIT = "explicit"
    GENERAL = "general"
    FIT = "fit"
    NONE = "none"


@dataclass(frozen=True)
class Callout:
    type: RequirementType
    nominal: Decimal | None = None
    lower: Decimal | None = None
    upper: Decimal | None = None
    unit: Unit | None = None  # only when the callout itself states a unit
    quantity: int = 1
    tol_source: TolSource = TolSource.NONE
    fit: str | None = None
    flags: tuple[str, ...] = ()
    is_dimension: bool = False


def normalise(text: str) -> tuple[str, tuple[str, ...]]:
    """Normalise typography only; returns the text and flags for what changed."""
    flags: list[str] = []
    t = text.replace("−", "-").replace("–", "-").replace("⌀", "Ø").replace("ø", "Ø")
    t = t.replace("×", "x").replace("+/-", "±").replace("+-", "±")
    if re.search(r"\d,\d", t):
        t = re.sub(r"(?<=\d),(?=\d)", ".", t)
        flags.append("comma_decimal")
    return re.sub(r"\s+", " ", t).strip(), tuple(flags)


# ------------------------------------------------------------ drawing context
@dataclass
class DrawingContext:
    units: Unit | None = None
    units_source: str | None = None
    general_tol: Decimal | None = None  # symmetric ± value
    general_class: str | None = None  # ISO 2768-1 class: f, m, c, v
    general_source: str | None = None
    conflicts: list[str] = field(default_factory=list)

    def general_limits(self, rtype: RequirementType,
                       nominal: Decimal) -> tuple[Decimal, Decimal, str] | None:
        if self.general_class is not None:
            table = ISO2768_RADIUS if rtype is RequirementType.RADIUS else ISO2768_LINEAR
            tol = _lookup(table, self.general_class, nominal)
            if tol is None:
                return None
            return nominal - tol, nominal + tol, f"ISO 2768-{self.general_class}"
        if self.general_tol is not None:
            return (nominal - self.general_tol, nominal + self.general_tol,
                    f"general ±{self.general_tol}")
        return None


_UNIT_PATTERNS = [
    (re.compile(r"(DIMENSIONS?|DIMS?)\s+(ARE\s+)?IN\s+(MM|MILLIMET)", re.I), Unit.MM),
    (re.compile(r"(DIMENSIONS?|DIMS?)\s+(ARE\s+)?IN\s+INCH", re.I), Unit.INCH),
    (re.compile(r"\bUNITS?\s*[:=]?\s*(MM|MILLIMET)", re.I), Unit.MM),
    (re.compile(r"\bUNITS?\s*[:=]?\s*(IN|INCH)", re.I), Unit.INCH),
    (re.compile(r"ĐƠN\s*VỊ\s*[:=]?\s*mm", re.I), Unit.MM),
]
_GEN_TOL = re.compile(r"(TOL(ERANCE)?S?|DUNG\s*SAI)[^±\d]{0,40}±\s*(" + _NUM + r")", re.I)
_ISO2768 = re.compile(r"(ISO\s*2768|JIS\s*B\s*0405)\s*[-(]?\s*([fmcvFMCV])\b", re.I)


def read_context(texts: list[str]) -> DrawingContext:
    ctx = DrawingContext()
    for raw in texts:
        t, _ = normalise(raw)
        for pat, unit in _UNIT_PATTERNS:
            if pat.search(t):
                if ctx.units is not None and ctx.units is not unit:
                    ctx.conflicts.append(f"units: {ctx.units} vs {unit} ({t!r})")
                else:
                    ctx.units, ctx.units_source = unit, t
        if m := _ISO2768.search(t):
            cls = m.group(2).lower()
            if ctx.general_class not in (None, cls):
                ctx.conflicts.append(f"general tolerance class {ctx.general_class} vs {cls}")
            ctx.general_class, ctx.general_source = cls, t
        if m := _GEN_TOL.search(t):
            tol = Decimal(m.group(3))
            if ctx.general_tol not in (None, tol):
                ctx.conflicts.append(f"general tolerance ±{ctx.general_tol} vs ±{tol}")
            ctx.general_tol = tol
            ctx.general_source = ctx.general_source or t
    if ctx.general_tol is not None and ctx.general_class is not None:
        ctx.conflicts.append("both a ± general tolerance and an ISO 2768 class are stated")
    if ctx.conflicts:
        # Never pick one silently: drop the conflicting defaults.
        if any(c.startswith("units") for c in ctx.conflicts):
            ctx.units = None
        if any("general" in c for c in ctx.conflicts):
            ctx.general_tol = ctx.general_class = None
    return ctx


# ISO 2768-1 (= JIS B 0405) permissible deviations, ± mm, by nominal size range.
# Ranges are (lower exclusive, upper inclusive], first range starts at 0.5 inclusive.
_RANGES = [Decimal(x) for x in ("0.5", "3", "6", "30", "120", "400", "1000", "2000", "4000")]
ISO2768_LINEAR: dict[str, list[str | None]] = {
    "f": ["0.05", "0.05", "0.1", "0.15", "0.2", "0.3", "0.5", None],
    "m": ["0.1", "0.1", "0.2", "0.3", "0.5", "0.8", "1.2", "2"],
    "c": ["0.2", "0.3", "0.5", "0.8", "1.2", "2", "3", "4"],
    "v": [None, "0.5", "1", "1.5", "2.5", "4", "6", "8"],
}
# Table 2: external radii and chamfer heights.
_R_RANGES = [Decimal(x) for x in ("0.5", "3", "6", "1000000")]
ISO2768_RADIUS: dict[str, list[str | None]] = {
    "f": ["0.2", "0.5", "1"], "m": ["0.2", "0.5", "1"],
    "c": ["0.4", "1", "2"], "v": ["0.4", "1", "2"],
}


def _lookup(table: dict[str, list[str | None]], cls: str, nominal: Decimal) -> Decimal | None:
    ranges = _R_RANGES if table is ISO2768_RADIUS else _RANGES
    n = abs(nominal)
    if n < ranges[0]:
        return None
    for i in range(len(ranges) - 1):
        if (n >= ranges[i] if i == 0 else n > ranges[i]) and n <= ranges[i + 1]:
            v = table[cls][i]
            return None if v is None else Decimal(v)
    return None


# ------------------------------------------------------------------- callouts
_MATERIAL = re.compile(r"^(MATERIAL|MAT'?L|VẬT\s*LIỆU)\s*[:.]", re.I)
_FINISH = re.compile(r"^(FINISH|COATING|SURFACE\s+TREATMENT|XỬ\s*LÝ\s*BỀ\s*MẶT)\s*[:.]", re.I)
_ROUGHNESS = re.compile(rf"^(Ra|Rz)\s*{_NUM}\b", re.I)
_NOTE = re.compile(r"^(NOTES?|UNLESS|GENERAL|TOL|DUNG\s*SAI|ĐƠN\s*VỊ|DIMENSIONS?)\b", re.I)
_THREAD = re.compile(r"^(?:(\d+)\s*x\s*)?M\d+(?:\.\d+)?(?:\s*x\s*\d+(?:\.\d+)?)?"
                     r"(?:\s*-\s*\d[gGhHe]+)?(?:\s*(?:THRU|DEEP|↧)\s*\d*(?:\.\d+)?)?$", re.I)
_REFERENCE = re.compile(rf"^\(\s*[ØR]?\s*{_NUM}\s*\)$")
_LIMIT = re.compile(rf"^(?:(\d+)\s*x\s*)?(Ø|R)?\s*({_NUM})\s*[-/]\s*({_NUM})$", re.I)
_DIM = re.compile(
    r"^(?:(?P<count>\d+)\s*x\s*)?"
    r"(?P<prefix>Ø|DIA\.?|SR|R|THK\.?|SLOT)?\s*"
    rf"(?P<nom>{_NUM})\s*(?P<unit>mm|in|\"|°)?\s*"
    r"(?:"
    rf"±\s*(?P<pm>{_NUM})\s*°?"
    rf"|(?P<up>{_SNUM}|0)\s*/\s*(?P<lo>{_SNUM}|0)"
    rf"|(?P<up2>\+\s*{_NUM})\s+(?P<lo2>-\s*{_NUM})"
    r"|(?P<fit>[A-Za-z]{1,2}\d{1,2}(?:\s*/\s*[A-Za-z]{1,2}\d{1,2})?)"
    rf"|(?P<one>[+\-]\s*{_NUM})"
    r")?\s*"
    r"(?:\(\s*(?P<count2>\d+)\s*x\s*\)|(?P<count3>\d+)\s*x)?\s*"
    r"(?P<thru>THRU|DEEP)?$",
    re.I,
)


def _d(s: str) -> Decimal:
    return Decimal(s.replace(" ", ""))


def _type_for(prefix: str | None, unit: str | None) -> RequirementType:
    p = (prefix or "").upper().rstrip(".")
    if unit == "°":
        return RequirementType.ANGLE
    if p in ("Ø", "DIA"):
        return RequirementType.DIAMETER
    if p in ("R", "SR"):
        return RequirementType.RADIUS
    return RequirementType.LINEAR


def parse_callout(text: str, ctx: DrawingContext | None = None) -> Callout | None:
    """Parse one text run. Returns ``None`` for text that is not a requirement."""
    t, flags = normalise(text)
    if not t:
        return None
    if any(ch in GDT_SYMBOLS for ch in t):
        return Callout(RequirementType.GDT, flags=(*flags, "gdt"))
    if _MATERIAL.match(t):
        return Callout(RequirementType.MATERIAL, flags=flags)
    if _FINISH.match(t) or _ROUGHNESS.match(t):
        return Callout(RequirementType.FINISH, flags=flags)
    if _NOTE.match(t):
        return Callout(RequirementType.NOTE, flags=flags)
    if m := _THREAD.match(t):
        return Callout(RequirementType.NOTE, quantity=int(m.group(1) or 1),
                       flags=(*flags, "thread"))
    if _REFERENCE.match(t):
        return Callout(RequirementType.NOTE, flags=(*flags, "reference_dimension"))

    if m := _LIMIT.match(t):
        a, b = _d(m.group(3)), _d(m.group(4))
        lo, hi = min(a, b), max(a, b)
        # Limit dimensions have two values of the same size; "6-6H" style text does not.
        if lo > 0 and hi / lo < Decimal("1.25") and "." in m.group(3) + m.group(4):
            return Callout(_type_for(m.group(2), None), None, lo, hi,
                           quantity=int(m.group(1) or 1), tol_source=TolSource.EXPLICIT,
                           flags=(*flags, "limit_dimension"), is_dimension=True)

    m = _DIM.match(t)
    if m is None:
        return None
    g = m.groupdict()
    nominal = _d(g["nom"])
    rtype = _type_for(g["prefix"], g["unit"])
    unit = {"mm": Unit.MM, "in": Unit.INCH, '"': Unit.INCH, "°": Unit.DEG}.get(
        (g["unit"] or "").lower()) if g["unit"] else None
    qty = int(g["count"] or g["count2"] or g["count3"] or 1)
    fl = list(flags)
    if g["thru"]:
        fl.append(g["thru"].lower())

    if g["pm"] is not None:
        tol = _d(g["pm"])
        return Callout(rtype, nominal, nominal - tol, nominal + tol, unit, qty,
                       TolSource.EXPLICIT, flags=tuple(fl), is_dimension=True)
    up, lo = g["up"] or g["up2"], g["lo"] or g["lo2"]
    if up is not None and lo is not None:
        d1, d2 = _d(up), _d(lo)
        return Callout(rtype, nominal, nominal + min(d1, d2), nominal + max(d1, d2), unit, qty,
                       TolSource.EXPLICIT, flags=tuple(fl), is_dimension=True)
    if g["fit"]:
        return Callout(rtype, nominal, None, None, unit, qty, TolSource.FIT,
                       fit=g["fit"].replace(" ", ""), flags=(*fl, "fit_not_resolved"),
                       is_dimension=True)
    if g["one"]:
        return Callout(rtype, nominal, None, None, unit, qty, TolSource.NONE,
                       flags=(*fl, "one_sided_tolerance"), is_dimension=True)

    # No tolerance on the callout itself.
    bare = g["prefix"] is None and g["count"] is None and g["count2"] is None \
        and g["count3"] is None and unit is None
    if bare:
        fl.append("bare_number")
    if ctx is not None and (gl := ctx.general_limits(rtype, nominal)) is not None:
        lo_v, hi_v, src = gl
        return Callout(rtype, nominal, lo_v, hi_v, unit, qty, TolSource.GENERAL,
                       flags=(*fl, f"general_tolerance:{src}"), is_dimension=True)
    return Callout(rtype, nominal, None, None, unit, qty, TolSource.NONE,
                   flags=(*fl, "no_tolerance"), is_dimension=True)
