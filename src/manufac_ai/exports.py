"""Reviewed, non-executable exports (FR06): CSV, XLSX, JSON and a ballooned PDF.

Exports are built from an approved revision only (see ``service.export_bundle``).
Each export carries the document hash, revision and approval metadata so that a
printed sheet can be traced back to the exact drawing it came from.
"""

from __future__ import annotations

import csv
import io
import json
from decimal import Decimal
from typing import Any

from manufac_ai.adapters.inspect_v1 import _METHOD_HINTS
from manufac_ai.mir.models import MIRDocument, Requirement

COLUMNS = ["balloon", "requirement_id", "type", "drawing_text", "nominal", "lower", "upper",
           "unit", "qty", "page", "method_suggestion", "instrument", "actual", "result"]


def _s(v: Decimal | None) -> str:
    return "" if v is None else str(v)


def rows(bundle: dict[str, Any]) -> list[list[Any]]:
    out = []
    for r in bundle["rows"]:
        q: Requirement = r["requirement"]
        out.append([r["balloon"], q.id, q.type.value, q.original_text, _s(q.nominal),
                    _s(q.lower), _s(q.upper), "" if q.unit is None else q.unit.value,
                    q.quantity, q.source.page or "", _METHOD_HINTS.get(q.type, ""), "", "", ""])
    return out


def header(bundle: dict[str, Any]) -> list[tuple[str, str]]:
    rev, job, review = bundle["revision"], bundle["job"], bundle["review"] or {}
    approver = (f"{review.get('reviewer_name', '')} ({review.get('reviewer_role', '')}, "
                f"{review.get('reviewer_id', '')})") if review else ""
    return [("Part", job["part_id"]), ("Title", job["title"]), ("Revision", rev["label"]),
            ("Drawing SHA-256", rev["document_sha256"]), ("Units", rev["units"]),
            ("Approved by", approver),
            ("Approved at", review.get("signed_at", "")),
            ("Parser", rev["parser_version"]),
            ("Notice", "Advisory inspection plan. Not a part acceptance or certification.")]


def to_csv(bundle: dict[str, Any]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\r\n")
    for k, v in header(bundle):
        w.writerow([f"# {k}", v])
    w.writerow(COLUMNS)
    w.writerows(rows(bundle))
    return ("﻿" + buf.getvalue()).encode("utf-8")  # BOM: Excel opens UTF-8 correctly


def to_xlsx(bundle: dict[str, Any]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Inspection"
    bold = Font(bold=True)
    for i, (k, v) in enumerate(header(bundle), start=1):
        ws.cell(i, 1, k).font = bold
        ws.cell(i, 2, v)
    top = len(header(bundle)) + 2
    fill = PatternFill("solid", fgColor="DDE5F0")
    for j, name in enumerate(COLUMNS, start=1):
        c = ws.cell(top, j, name)
        c.font, c.fill = bold, fill
    for i, row in enumerate(rows(bundle), start=top + 1):
        for j, v in enumerate(row, start=1):
            cell = ws.cell(i, j, v)
            if COLUMNS[j - 1] in ("nominal", "lower", "upper"):
                cell.number_format = "@"  # keep written precision: stored as text
                cell.alignment = Alignment(horizontal="right")
    widths = [8, 14, 10, 28, 10, 10, 10, 6, 5, 5, 36, 14, 10, 10]
    for j, w in enumerate(widths, start=1):
        ws.column_dimensions[get_column_letter(j)].width = w
    ws.freeze_panes = ws.cell(top + 1, 1)

    if bundle["changes"]:
        ch = wb.create_sheet("Changes")
        ch.append(["kind", "old_id", "new_id", "changed_fields", "candidates"])
        for c in bundle["changes"]:
            ch.append([c["kind"], c["old_id"] or "", c["new_id"] or "",
                       ", ".join(c["fields"]), ", ".join(c["candidates"])])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def to_json(bundle: dict[str, Any]) -> bytes:
    doc = MIRDocument(part=bundle["part"],
                      requirements=tuple(r["requirement"] for r in bundle["rows"]))
    payload = {
        "mir": json.loads(doc.model_dump_json()),
        "balloons": {r["requirement"].id: r["balloon"] for r in bundle["rows"]},
        "review": bundle["review"],
        "changes": bundle["changes"],
        "executable": False,
    }
    return json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")


def to_ballooned_pdf(bundle: dict[str, Any], original: bytes) -> bytes:
    """Overlay numbered balloons and evidence boxes on the original drawing."""
    from pypdf import PdfReader, PdfWriter
    from reportlab.lib.colors import Color
    from reportlab.pdfgen import canvas

    reader = PdfReader(io.BytesIO(original))
    writer = PdfWriter()
    by_page: dict[int, list[tuple[int, tuple[float, float, float, float]]]] = {}
    for r in bundle["rows"]:
        q: Requirement = r["requirement"]
        if q.source.page and q.source.bbox and r["balloon"]:
            by_page.setdefault(q.source.page, []).append((r["balloon"], q.source.bbox))
    blue = Color(0.05, 0.35, 0.75)
    for n, page in enumerate(reader.pages, start=1):
        box = page.cropbox
        x0, y0 = float(box.left), float(box.bottom)
        w, h = float(box.width), float(box.height)
        if n in by_page:
            buf = io.BytesIO()
            cv = canvas.Canvas(buf, pagesize=(w, h))
            cv.setStrokeColor(blue)
            cv.setFillColor(blue)
            cv.setLineWidth(0.6)
            for balloon, (bx0, top, bx1, bottom) in by_page[n]:
                py0, py1 = h - bottom, h - top  # top-left page coords -> PDF
                cv.rect(bx0 - 1, py0 - 1, bx1 - bx0 + 2, py1 - py0 + 2, stroke=1, fill=0)
                rad = 5.5
                cx, cy = bx0 - rad - 3, (py0 + py1) / 2
                cv.circle(cx, cy, rad, stroke=1, fill=0)
                cv.setFont("Helvetica-Bold", 6.5 if balloon < 100 else 5)
                cv.drawCentredString(cx, cy - 2.2, str(balloon))
            cv.setFont("Helvetica", 6)
            cv.drawString(8, 8, f"Ballooned for inspection planning - rev "
                                f"{bundle['revision']['label']} - "
                                f"{bundle['revision']['document_sha256'][:12]} - advisory only")
            cv.save()
            overlay = PdfReader(io.BytesIO(buf.getvalue())).pages[0]
            if x0 or y0:
                from pypdf import Transformation
                overlay.add_transformation(Transformation().translate(x0, y0))
            page.merge_page(overlay)
        writer.add_page(page)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()
