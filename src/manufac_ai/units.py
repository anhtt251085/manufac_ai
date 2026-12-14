"""Explicit, lossless unit handling.

Spec FR01/FR05: never silently change a decimal, sign, unit or tolerance; unit
conversion must be explicit. All values are ``Decimal`` so that ``0.10`` stays
``0.10`` (number of written decimals is significant on drawings).
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum


class Unit(StrEnum):
    MM = "mm"
    UM = "um"
    INCH = "in"
    DEG = "deg"


class UnitDimension(StrEnum):
    LENGTH = "length"
    ANGLE = "angle"


_DIMENSION: dict[Unit, UnitDimension] = {
    Unit.MM: UnitDimension.LENGTH,
    Unit.UM: UnitDimension.LENGTH,
    Unit.INCH: UnitDimension.LENGTH,
    Unit.DEG: UnitDimension.ANGLE,
}

# Exact factors to the base unit of each dimension (mm, deg). 1 in = 25.4 mm exactly.
_TO_BASE: dict[Unit, Decimal] = {
    Unit.MM: Decimal("1"),
    Unit.UM: Decimal("0.001"),
    Unit.INCH: Decimal("25.4"),
    Unit.DEG: Decimal("1"),
}


class UnitError(ValueError):
    """Raised for incompatible or missing units. Never guessed."""


def dimension_of(unit: Unit) -> UnitDimension:
    return _DIMENSION[unit]


def convert(value: Decimal, src: Unit, dst: Unit) -> Decimal:
    """Convert exactly between compatible units.

    Raises ``UnitError`` for incompatible dimensions. The result is exact for the
    supported factors; callers decide how to present precision.
    """
    if not isinstance(value, Decimal):
        raise TypeError("convert() requires Decimal input; floats lose drawing precision")
    if _DIMENSION[src] is not _DIMENSION[dst]:
        raise UnitError(f"cannot convert {src} ({_DIMENSION[src]}) to {dst} ({_DIMENSION[dst]})")
    if src is dst:
        return value
    return value * _TO_BASE[src] / _TO_BASE[dst]


def parse_unit(text: str | None) -> Unit:
    """Parse a unit token. ``None`` / unknown tokens raise instead of defaulting."""
    if text is None:
        raise UnitError("unit is missing; explicit units are required")
    token = text.strip().lower().replace("µ", "u").replace('"', "in")
    aliases = {"mm": Unit.MM, "um": Unit.UM, "micron": Unit.UM, "in": Unit.INCH,
               "inch": Unit.INCH, "deg": Unit.DEG, "°": Unit.DEG}
    try:
        return aliases[token]
    except KeyError as exc:
        raise UnitError(f"unsupported unit {text!r}") from exc
