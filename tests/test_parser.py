from decimal import Decimal as D

import pytest

from manufac_ai.ingest.pdf import Char, IntakeError, Page, check_upload, extract
from manufac_ai.mir.models import RequirementType as T
from manufac_ai.parse.grammar import TolSource, parse_callout, read_context
from manufac_ai.parse.text import runs_for_page
from manufac_ai.units import Unit

ISO_M = read_context(["GENERAL TOLERANCES ISO 2768-m"])
PM02 = read_context(["UNLESS OTHERWISE SPECIFIED: TOL ±0.2"])


@pytest.mark.parametrize("text, type_, nom, lo, hi, qty", [
    ("Ø6.6 ±0.10", T.DIAMETER, "6.6", "6.50", "6.70", 1),
    ("195 ±0.2", T.LINEAR, "195", "194.8", "195.2", 1),
    ("12 +0.10/-0.05", T.LINEAR, "12", "11.95", "12.10", 1),
    ("12 +0.10 -0.05", T.LINEAR, "12", "11.95", "12.10", 1),
    ("Ø20 -0.02/-0.05", T.DIAMETER, "20", "19.95", "19.98", 1),
    ("SLOT 8 +0.1/0", T.LINEAR, "8", "8", "8.1", 1),
    ("10.00-10.05", T.LINEAR, None, "10.00", "10.05", 1),
    ("Ø6.60/6.70", T.DIAMETER, None, "6.60", "6.70", 1),
    ("45° ±0.5°", T.ANGLE, "45", "44.5", "45.5", 1),
    ("4X Ø5.5 ±0.1 THRU", T.DIAMETER, "5.5", "5.4", "5.6", 4),
    ("R2 ±0.1 (4X)", T.RADIUS, "2", "1.9", "2.1", 4),
    ("6,5 ±0,1", T.LINEAR, "6.5", "6.4", "6.6", 1),
    ("10 +/- 0.05", T.LINEAR, "10", "9.95", "10.05", 1),
])
def test_explicit_callouts(text, type_, nom, lo, hi, qty):
    c = parse_callout(text, ISO_M)
    assert c is not None and c.type is type_ and c.quantity == qty
    assert c.tol_source is TolSource.EXPLICIT
    assert (c.nominal, c.lower, c.upper) == (None if nom is None else D(nom), D(lo), D(hi))


def test_written_precision_is_kept():
    c = parse_callout("Ø6.60 ±0.050")
    assert str(c.nominal) == "6.60" and str(c.lower) == "6.550"


def test_comma_decimal_is_flagged():
    assert "comma_decimal" in parse_callout("6,5 ±0,1").flags


@pytest.mark.parametrize("nominal, tol", [("2", "0.1"), ("5.5", "0.1"), ("25", "0.2"),
                                          ("30", "0.2"), ("30.1", "0.3"), ("150", "0.5"),
                                          ("1500", "1.2")])
def test_iso2768_m_linear(nominal, tol):
    c = parse_callout(nominal, ISO_M)
    assert c.tol_source is TolSource.GENERAL
    assert (c.lower, c.upper) == (D(nominal) - D(tol), D(nominal) + D(tol))


def test_iso2768_radius_table_and_out_of_range():
    assert parse_callout("R3", ISO_M).upper == D("3.2")
    assert parse_callout("R10", ISO_M).upper == D("11")
    below = parse_callout("0.3", ISO_M)  # below the table's first range
    assert below.lower is None and "no_tolerance" in below.flags


def test_general_tolerance_values_are_marked():
    c = parse_callout("Ø5.5 THRU", PM02)
    assert c.tol_source is TolSource.GENERAL and c.upper == D("5.7")
    assert any(f.startswith("general_tolerance") for f in c.flags)
    assert "bare_number" in parse_callout("95", PM02).flags


def test_no_general_tolerance_leaves_limits_unknown():
    c = parse_callout("95")
    assert c.lower is None and c.upper is None and "no_tolerance" in c.flags


@pytest.mark.parametrize("text, type_, flag", [
    ("⌖ Ø0.1 A B", T.GDT, "gdt"), ("M6x1.0-6H", T.NOTE, "thread"),
    ("(25)", T.NOTE, "reference_dimension"), ("Ra 1.6", T.FINISH, None),
    ("MATERIAL: SS400", T.MATERIAL, None), ("VẬT LIỆU: SS400", T.MATERIAL, None),
    ("XỬ LÝ BỀ MẶT: Mạ kẽm", T.FINISH, None),
    ("Ø10 H7", T.DIAMETER, "fit_not_resolved"), ("25 +0.1", T.LINEAR, "one_sided_tolerance"),
])
def test_special_callouts(text, type_, flag):
    c = parse_callout(text)
    assert c.type is type_
    if flag:
        assert flag in c.flags


def test_fit_keeps_nominal_but_not_limits():
    c = parse_callout("Ø10 H7")
    assert c.nominal == D("10") and c.lower is None and c.fit == "H7"


@pytest.mark.parametrize("noise", ["2026-12-14", "1:2", "SHEET 1 OF 2", "PART P-1 REV A",
                                   "DRAWN BY", "-0.02/-0.05"])
def test_title_block_noise_is_ignored(noise):
    assert parse_callout(noise) is None


def test_context_units_and_conflicts():
    assert read_context(["ALL DIMENSIONS ARE IN INCHES"]).units is Unit.INCH
    assert read_context(["ĐƠN VỊ: mm"]).units is Unit.MM
    assert read_context(["JIS B 0405-m"]).general_class == "m"
    ctx = read_context(["DIMENSIONS IN MM", "DIMENSIONS IN INCHES"])
    assert ctx.units is None and ctx.conflicts
    ctx = read_context(["TOL ±0.1", "TOLERANCE ±0.2"])
    assert ctx.general_tol is None and ctx.conflicts


def _chars(text, x, y, size, matrix):
    """Fake characters laid out along the matrix direction (page coords, top-left)."""
    a, b = matrix[0], matrix[1]
    out = []
    for i, ch in enumerate(text):
        w = 0.55 * size
        if (a, b) == (1, 0):
            cx0, top = x + i * w, y
            out.append(Char(ch, cx0, top, cx0 + w, top + size, (1, 0, 0, 1, 0, 0), size))
        else:  # rotated 90° CCW: text runs upwards on the page
            ctop = y - (i + 1) * w
            out.append(Char(ch, x, ctop, x + size, ctop + w, (0, 1, -1, 0, 0, 0), size))
    return out


def test_runs_handle_rotation_and_stacking():
    chars = (_chars("100 ±0.2", 50, 300, 9, (1, 0)) + _chars("40 ±0.1", 20, 300, 9, (0, 1))
             + _chars("25.00", 200, 100, 9, (1, 0)) + _chars("+0.10", 226, 97, 6, (1, 0))
             + _chars("-0.05", 226, 104, 6, (1, 0)))
    runs = runs_for_page(Page(1, 842, 595, 0, tuple(chars)))
    texts = {r.full_text: r for r in runs}
    assert "100 ±0.2" in texts
    assert texts["40 ±0.1"].angle == 90
    assert "25.00 +0.10/-0.05" in texts


def test_intake_limits():
    with pytest.raises(IntakeError, match="not a PDF"):
        check_upload(b"<html>")
    with pytest.raises(IntakeError, match="empty"):
        check_upload(b"")
    with pytest.raises(IntakeError, match="larger"):
        check_upload(b"%PDF-" + b"0" * 100, max_bytes=50)
    with pytest.raises(IntakeError):
        extract(b"%PDF-1.4\n garbage that is not a pdf")
