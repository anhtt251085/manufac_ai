"""Customer Excel templates for inspection reports and measured results (FR04–FR06).

A template is the customer's own ``.xlsx`` plus a *mapping* that says where things
go: which cells take the header fields, which row the characteristic table starts
on and which column holds each field. Export fills a copy of the workbook and keeps
its formatting. Import reads measured values back from the same layout.

Mapping example::

    {"sheet": "FAI",
     "header": {"part_id": "C3", "revision": "C4", "approved_by": "C5"},
     "first_row": 10,
     "columns": {"balloon": "A", "drawing_text": "B", "nominal": "C", "lower": "D",
                 "upper": "E", "unit": "F", "method": "G", "actual": "H"},
     "measurement_unit": null}

``measurement_unit`` may name the unit of every value in the ``actual`` column when
the sheet has no unit column. It is an explicit choice made when the template is
registered, never a default (FR05).

Untrusted workbooks are size-checked and zip-bomb-checked before openpyxl opens them.
"""

from __future__ import annotations

import io
import re
import zipfile
from copy import copy
from decimal import Decimal, InvalidOperation
from typing import Any

from manufac_ai.units import UnitError, parse_unit

MAX_XLSX_BYTES = 5 * 1024 * 1024
MAX_XLSX_UNCOMPRESSED = 60 * 1024 * 1024
MAX_ROWS = 5000

HEADER_FIELDS = ("part_id", "title", "revision", "document_sha256", "units", "approved_by",
                 "approved_at", "parser", "notice", "report_date")
COLUMN_FIELDS = ("balloon", "requirement_id", "type", "drawing_text", "nominal", "lower",
                 "upper", "unit", "quantity", "page", "method", "instrument", "actual", "result")
_CELL = re.compile(r"^[A-Z]{1,3}[1-9]\d{0,5}$")
_COL = re.compile(r"^[A-Z]{1,3}$")


class TemplateError(ValueError):
    pass


def check_xlsx(data: bytes) -> None:
    if not data or len(data) > MAX_XLSX_BYTES:
        raise TemplateError(f"workbook must be between 1 byte and {MAX_XLSX_BYTES // 2**20} MB")
    if not data.startswith(b"PK\x03\x04"):
        raise TemplateError("not an .xlsx workbook")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = z.infolist()
            if len(infos) > 2000:
                raise TemplateError("workbook has too many parts")
            total = sum(i.file_size for i in infos)
            if total > MAX_XLSX_UNCOMPRESSED:
                raise TemplateError("workbook expands to too much data")
            names = {i.filename for i in infos}
            if "xl/workbook.xml" not in names:
                raise TemplateError("not an .xlsx workbook")
            if any(n.lower().endswith("vbaproject.bin") for n in names):
                raise TemplateError("macro-enabled workbooks are not accepted")
    except zipfile.BadZipFile as exc:
        raise TemplateError("not an .xlsx workbook") from exc


def validate_mapping(mapping: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(mapping, dict):
        raise TemplateError("mapping must be an object")
    out: dict[str, Any] = {"sheet": mapping.get("sheet")}
    if out["sheet"] is not None and not isinstance(out["sheet"], str):
        raise TemplateError("sheet must be a sheet name")
    header = mapping.get("header", {}) or {}
    cols = mapping.get("columns", {}) or {}
    for k, v in header.items():
        if k not in HEADER_FIELDS:
            raise TemplateError(f"unknown header field {k!r}; use one of {HEADER_FIELDS}")
        if not isinstance(v, str) or not _CELL.match(v.upper()):
            raise TemplateError(f"header {k}: {v!r} is not a cell like 'C4'")
    for k, v in cols.items():
        if k not in COLUMN_FIELDS:
            raise TemplateError(f"unknown column field {k!r}; use one of {COLUMN_FIELDS}")
        if not isinstance(v, str) or not _COL.match(v.upper()):
            raise TemplateError(f"column {k}: {v!r} is not a column letter like 'B'")
    if "balloon" not in cols and "requirement_id" not in cols:
        raise TemplateError("columns must include balloon or requirement_id")
    first = mapping.get("first_row")
    if not isinstance(first, int) or not 1 <= first <= 1000:
        raise TemplateError("first_row must be a row number between 1 and 1000")
    unit = mapping.get("measurement_unit")
    if unit is not None:
        try:
            unit = parse_unit(unit).value
        except UnitError as exc:
            raise TemplateError(str(exc)) from exc
    out.update(header={k: v.upper() for k, v in header.items()},
               columns={k: v.upper() for k, v in cols.items()}, first_row=first,
               measurement_unit=unit)
    return out


def _sheet(wb: Any, mapping: dict[str, Any]) -> Any:
    name = mapping.get("sheet")
    if name is None:
        return wb.worksheets[0]
    if name not in wb.sheetnames:
        raise TemplateError(f"sheet {name!r} not found (has {wb.sheetnames})")
    return wb[name]


def _load(data: bytes) -> Any:
    from openpyxl import load_workbook

    check_xlsx(data)
    try:
        return load_workbook(io.BytesIO(data))
    except Exception as exc:  # malformed workbook
        raise TemplateError(f"could not read workbook: {type(exc).__name__}") from exc


def fill(template: bytes, mapping: dict[str, Any], header: dict[str, str],
         rows: list[dict[str, Any]]) -> bytes:
    """Write header values and one row per characteristic into a copy of the template."""
    wb = _load(template)
    ws = _sheet(wb, mapping)
    for field, ref in mapping["header"].items():
        if field in header:
            ws[ref] = header[field]
    first = mapping["first_row"]
    style_row = {col: ws[f"{col}{first}"] for col in mapping["columns"].values()}
    for i, row in enumerate(rows):
        r = first + i
        for field, col in mapping["columns"].items():
            cell = ws[f"{col}{r}"]
            if i and not cell.has_style and style_row[col].has_style:
                cell._style = copy(style_row[col]._style)
            v = row.get(field)
            cell.value = "" if v is None else v
            if field in ("nominal", "lower", "upper", "actual"):
                cell.number_format = "@"  # keep written precision
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def read_measurements(workbook: bytes, mapping: dict[str, Any]) -> list[dict[str, str]]:
    """Rows with a value in the ``actual`` column, as text: balloon/requirement_id,
    value, unit. Reading stops at the first row with no balloon/id."""
    if "actual" not in mapping["columns"]:
        raise TemplateError("this template has no 'actual' column to read")
    wb = _load(workbook)
    ws = _sheet(wb, mapping)
    cols = mapping["columns"]
    key = "balloon" if "balloon" in cols else "requirement_id"
    out: list[dict[str, str]] = []
    for r in range(mapping["first_row"], mapping["first_row"] + MAX_ROWS):
        k = ws[f"{cols[key]}{r}"].value
        if k in (None, ""):
            break
        actual = ws[f"{cols['actual']}{r}"].value
        if actual in (None, ""):
            continue
        unit = ws[f"{cols['unit']}{r}"].value if "unit" in cols else None
        unit = unit or mapping.get("measurement_unit")
        if not unit:
            raise TemplateError(f"row {r}: no unit for the measured value (FR05: units are "
                                "explicit); add a unit column or set measurement_unit")
        text = str(actual).strip()
        if isinstance(actual, float):
            # Excel stores typed numbers as binary floats; keep the shortest exact repr
            # and record that the cell was numeric so a reviewer can check precision.
            text = repr(actual)
        try:
            Decimal(text.replace(",", "."))
        except InvalidOperation as exc:
            raise TemplateError(f"row {r}: {actual!r} is not a number") from exc
        out.append({key: str(k).strip(), "value": text, "unit": str(unit).strip(),
                    "row": str(r), "numeric_cell": str(isinstance(actual, float))})
    return out


def default_template() -> tuple[bytes, dict[str, Any]]:
    """A built-in first-article layout (part header + characteristic accountability
    table), used when a customer has not supplied their own."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = Workbook()
    ws = wb.active
    ws.title = "FAI"
    thin = Side(style="thin", color="888888")
    box = Border(left=thin, right=thin, top=thin, bottom=thin)
    ws["A1"] = "First article inspection report (advisory draft)"
    ws["A1"].font = Font(bold=True, size=14)
    labels = [("Part number", "C3"), ("Title", "C4"), ("Revision", "C5"),
              ("Drawing SHA-256", "C6"), ("Units", "C7"), ("Approved by", "C8"),
              ("Approved at", "C9"), ("Report date", "C10")]
    for i, (lab, _) in enumerate(labels, start=3):
        ws.cell(i, 1, lab).font = Font(bold=True)
    heads = ["Char. no.", "Drawing text", "Type", "Nominal", "Lower", "Upper", "Unit", "Qty",
             "Sheet", "Method (suggested)", "Instrument (reviewer)", "Actual", "Result"]
    fill_h = PatternFill("solid", fgColor="DDE5F0")
    for j, h in enumerate(heads, start=1):
        c = ws.cell(12, j, h)
        c.font, c.fill, c.border = Font(bold=True), fill_h, box
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for j in range(1, len(heads) + 1):
        ws.cell(13, j).border = box
    for col, w in zip("ABCDEFGHIJKLM", (8, 30, 10, 10, 10, 10, 6, 5, 6, 40, 22, 10, 12),
                      strict=True):
        ws.column_dimensions[col].width = w
    ws["A40"] = "Advisory inspection plan. Not a part acceptance or certification."
    ws.freeze_panes = "A13"
    buf = io.BytesIO()
    wb.save(buf)
    mapping = validate_mapping({
        "sheet": "FAI", "first_row": 13,
        "header": {"part_id": "C3", "title": "C4", "revision": "C5", "document_sha256": "C6",
                   "units": "C7", "approved_by": "C8", "approved_at": "C9",
                   "report_date": "C10"},
        "columns": {"balloon": "A", "drawing_text": "B", "type": "C", "nominal": "D",
                    "lower": "E", "upper": "F", "unit": "G", "quantity": "H", "page": "I",
                    "method": "J", "instrument": "K", "actual": "L", "result": "M"}})
    return buf.getvalue(), mapping
