from decimal import Decimal

import pytest

from manufac_ai.units import Unit, UnitError, convert, parse_unit


def test_inch_to_mm_is_exact():
    assert convert(Decimal("1.000"), Unit.INCH, Unit.MM) == Decimal("25.4000")


def test_roundtrip_preserves_value():
    v = Decimal("12.345")
    assert convert(convert(v, Unit.MM, Unit.INCH), Unit.INCH, Unit.MM) == v


def test_incompatible_dimensions_raise():
    with pytest.raises(UnitError):
        convert(Decimal("1"), Unit.MM, Unit.DEG)


def test_float_rejected():
    with pytest.raises(TypeError):
        convert(1.0, Unit.MM, Unit.INCH)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [None, "", "cm", "feet"])
def test_unknown_unit_never_defaults(bad):
    with pytest.raises(UnitError):
        parse_unit(bad)


def test_aliases():
    assert parse_unit("µm") is Unit.UM
    assert parse_unit('"') is Unit.INCH
