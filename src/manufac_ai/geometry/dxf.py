"""DXF 2D contour analysis for laser/sheet-metal quoting (spec §09 Laser2D / P1).

Reads LINE, ARC, CIRCLE, ELLIPSE, LWPOLYLINE, POLYLINE and SPLINE entities from model
space (block INSERTs are expanded), chains segments into closed loops by endpoint
matching, and reports per part: outer contour, holes, net area, cut length and
pierce count. Open contours, duplicate segments and self-intersecting loops are
reported as problems, never closed or deleted silently.

Units come from ``$INSUNITS``; a unitless drawing needs the user's explicit choice.
"""

from __future__ import annotations

import io
import math
from collections import defaultdict
from typing import Any

from manufac_ai.geometry.sandbox import GeometryError

MAX_DXF_BYTES = 50 * 1024 * 1024
MAX_SEGMENTS = 200_000
FLATTEN_MM = 0.01
JOIN_TOL_MM = 0.01

_INSUNITS = {1: ("in", 25.4), 2: ("ft", 304.8), 4: ("mm", 1.0), 5: ("cm", 10.0),
             6: ("m", 1000.0), 13: ("um", 0.001)}
_CHOICE = {"mm": 1.0, "in": 25.4}
GEOMETRY_TYPES = {"LINE", "ARC", "CIRCLE", "ELLIPSE", "LWPOLYLINE", "POLYLINE", "SPLINE"}

Pt = tuple[float, float]


def _flatten(e: Any, k: float) -> list[list[Pt]]:
    """Entity -> list of polylines in mm."""
    from ezdxf import path as ezpath

    try:
        p = ezpath.make_path(e)
    except (TypeError, ValueError):
        return []
    out = []
    for sub in p.sub_paths() if p.has_sub_paths else [p]:
        pts = [(v.x * k, v.y * k) for v in sub.flattening(FLATTEN_MM / k)]
        if len(pts) >= 2:
            out.append(pts)
    return out


def _entities(msp: Any, depth: int = 0) -> list[Any]:
    out = []
    for e in msp:
        t = e.dxftype()
        if t in GEOMETRY_TYPES:
            out.append(e)
        elif t == "INSERT" and depth < 6:
            out.extend(_entities(list(e.virtual_entities()), depth + 1))
    return out


def _area(pts: list[Pt]) -> float:
    return 0.5 * sum(pts[i][0] * pts[i + 1][1] - pts[i + 1][0] * pts[i][1]
                     for i in range(len(pts) - 1))


def _length(pts: list[Pt]) -> float:
    return sum(math.dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def _inside(p: Pt, poly: list[Pt]) -> bool:
    x, y = p
    inside = False
    for i in range(len(poly) - 1):
        (x1, y1), (x2, y2) = poly[i], poly[i + 1]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _self_intersects(pts: list[Pt], limit: int = 600) -> bool | None:
    n = len(pts) - 1
    if n > limit:
        return None  # not checked for very dense loops

    def ccw(a: Pt, b: Pt, c: Pt) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    for i in range(n):
        a, b = pts[i], pts[i + 1]
        for j in range(i + 2, n):
            if i == 0 and j == n - 1:
                continue
            c, d = pts[j], pts[j + 1]
            d1, d2, d3, d4 = ccw(c, d, a), ccw(c, d, b), ccw(a, b, c), ccw(a, b, d)
            if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and \
                    min(abs(d1), abs(d2), abs(d3), abs(d4)) > 1e-12:
                return True
    return False


def analyze_dxf_file(data: bytes, unit_choice: str | None = None) -> dict[str, Any]:
    """Worker entry point (runs in the sandbox)."""
    from ezdxf import recover

    if len(data) > MAX_DXF_BYTES:
        raise GeometryError("DXF file is too large")
    if not data.strip():
        raise GeometryError("empty file")
    try:
        doc, auditor = recover.read(io.BytesIO(data))
    except Exception as exc:
        raise GeometryError(f"not a readable DXF file ({type(exc).__name__})") from exc
    code = int(doc.header.get("$INSUNITS", 0) or 0)
    if code in _INSUNITS:
        unit, k = _INSUNITS[code]
        source = "dxf $INSUNITS"
        if unit_choice is not None and abs(_CHOICE[unit_choice] - k) > 1e-12:
            raise GeometryError(f"you chose {unit_choice}, but the DXF says {unit}")
    elif unit_choice is not None:
        unit, k, source = unit_choice, _CHOICE[unit_choice], "chosen by user"
    else:
        raise GeometryError("the DXF does not state its units ($INSUNITS); choose mm or inch")

    ents = _entities(doc.modelspace())
    polylines: list[tuple[str, list[Pt]]] = []
    for e in ents:
        for pts in _flatten(e, k):
            polylines.append((e.dxf.handle or "?", pts))
            if len(polylines) > MAX_SEGMENTS:
                raise GeometryError("DXF has too many segments")

    # Duplicates: same point sequence (either direction) drawn twice.
    def sig(pts: list[Pt]) -> tuple[tuple[float, float], ...]:
        r = tuple((round(x / JOIN_TOL_MM), round(y / JOIN_TOL_MM)) for x, y in pts)
        return min(r, r[::-1])

    seen: dict[Any, str] = {}
    duplicates: list[dict[str, str]] = []
    unique: list[tuple[str, list[Pt]]] = []
    for h, pts in polylines:
        s = sig(pts)
        if s in seen:
            duplicates.append({"handle": h, "duplicate_of": seen[s]})
            continue
        seen[s] = h
        unique.append((h, pts))

    # Chain open pieces into loops by matching endpoints.
    def key(p: Pt) -> tuple[int, int]:
        return (round(p[0] / JOIN_TOL_MM), round(p[1] / JOIN_TOL_MM))

    loops: list[tuple[list[str], list[Pt]]] = []
    pieces: list[tuple[str, list[Pt]]] = []
    for h, pts in unique:
        if key(pts[0]) == key(pts[-1]) and len(pts) > 2:
            loops.append(([h], pts))
        else:
            pieces.append((h, pts))
    ends: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, (_, pts) in enumerate(pieces):
        ends[key(pts[0])].append(i)
        ends[key(pts[-1])].append(i)
    used = [False] * len(pieces)
    open_contours: list[dict[str, Any]] = []
    branch_points = sum(1 for v in ends.values() if len(v) > 2)
    for i in range(len(pieces)):
        if used[i]:
            continue
        used[i] = True
        handles, chain = [pieces[i][0]], list(pieces[i][1])
        for _direction in range(2):
            while True:
                tail = key(chain[-1])
                nxt = next((j for j in ends[tail] if not used[j]), None)
                if nxt is None:
                    break
                used[nxt] = True
                pts = pieces[nxt][1]
                chain += (pts if key(pts[0]) == tail else pts[::-1])[1:]
                handles.append(pieces[nxt][0])
                if key(chain[-1]) == key(chain[0]):
                    break
            if key(chain[-1]) == key(chain[0]):
                break
            chain.reverse()
            handles.reverse()
        if key(chain[-1]) == key(chain[0]) and len(chain) > 3:
            chain[-1] = chain[0]
            loops.append((handles, chain))
        else:
            open_contours.append({"handles": handles,
                                  "start": [round(c, 4) for c in chain[0]],
                                  "end": [round(c, 4) for c in chain[-1]],
                                  "gap_mm": round(math.dist(chain[0], chain[-1]), 4),
                                  "length_mm": round(_length(chain), 4)})

    # Containment tree: depth 0 = outer contour of a part, 1 = hole, 2 = island, ...
    info = []
    for handles, pts in loops:
        a = _area(pts)
        xs, ys = [p[0] for p in pts], [p[1] for p in pts]
        info.append({"handles": handles, "pts": pts, "area": abs(a),
                     "perimeter": _length(pts),
                     "bbox": (min(xs), min(ys), max(xs), max(ys)),
                     "self_intersects": _self_intersects(pts)})
    order = sorted(range(len(info)), key=lambda i: info[i]["area"])
    parent: dict[int, int | None] = {}
    for idx, i in enumerate(order):
        p0 = info[i]["pts"][0]
        parent[i] = next((j for j in order[idx + 1:]
                          if _bbox_in(info[i]["bbox"], info[j]["bbox"])
                          and _inside(p0, info[j]["pts"])), None)

    def depth(i: int) -> int:
        d, p = 0, parent[i]
        while p is not None:
            d, p = d + 1, parent[p]
        return d

    parts = []
    for i in range(len(info)):
        if depth(i) % 2:
            continue
        holes = [j for j in range(len(info)) if parent[j] == i]
        o = info[i]
        x0, y0, x1, y1 = o["bbox"]
        parts.append({
            "id": f"P{len(parts) + 1}", "outer_handles": o["handles"],
            "bbox_mm": [round(v, 4) for v in o["bbox"]],
            "size_mm": [round(x1 - x0, 4), round(y1 - y0, 4)],
            "outer_area_mm2": round(o["area"], 3),
            "holes": [{"handles": info[j]["handles"], "area_mm2": round(info[j]["area"], 3),
                       "perimeter_mm": round(info[j]["perimeter"], 4),
                       "bbox_mm": [round(v, 4) for v in info[j]["bbox"]]} for j in holes],
            "net_area_mm2": round(o["area"] - sum(info[j]["area"] for j in holes), 3),
            "cut_length_mm": round(o["perimeter"] + sum(info[j]["perimeter"] for j in holes), 4),
            "pierces": 1 + len(holes),
            "self_intersecting": bool(o["self_intersects"]) or any(
                info[j]["self_intersects"] for j in holes),
            "island_of": None if parent[i] is None else f"loop{parent[i]}",
        })
    problems = []
    if open_contours:
        problems.append(f"{len(open_contours)} open contour(s): cannot be cut as closed shapes")
    if duplicates:
        problems.append(f"{len(duplicates)} duplicate segment(s): would be cut twice")
    if any(p["self_intersecting"] for p in parts):
        problems.append("self-intersecting contour(s)")
    if branch_points:
        problems.append(f"{branch_points} point(s) where more than two segments meet")
    if not parts:
        problems.append("no closed contours found")
    return {"kind": "dxf", "unit": unit, "unit_source": source, "unit_to_mm": k,
            "entities": len(ents), "segments": len(polylines), "parts": parts,
            "open_contours": open_contours, "duplicates": duplicates,
            "branch_points": branch_points, "problems": problems,
            "recovered_errors": len(auditor.errors)}


def _bbox_in(a: tuple[float, ...], b: tuple[float, ...]) -> bool:
    return a[0] >= b[0] - 1e-9 and a[1] >= b[1] - 1e-9 and a[2] <= b[2] + 1e-9 \
        and a[3] <= b[3] + 1e-9


def plate_dxf(width: float = 120.0, height: float = 80.0, hole_d: float = 10.0,
              unit_code: int = 4, extras: bool = False) -> bytes:
    """Fixture: rectangle with two holes and a slot; ``extras`` adds an open
    contour and a duplicate line."""
    import ezdxf

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = unit_code
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (width, 0), (width, height), (0, height)], close=True)
    msp.add_circle((25, 40), hole_d / 2)
    msp.add_circle((95, 40), hole_d / 2)
    # Slot 30 x 8 made of lines and arcs.
    msp.add_line((45, 36), (75, 36))
    msp.add_line((45, 44), (75, 44))
    msp.add_arc((75, 40), 4, -90, 90)
    msp.add_arc((45, 40), 4, 90, 270)
    if extras:
        msp.add_line((130, 0), (150, 0))
        msp.add_line((150, 0), (150, 20))
        msp.add_line((45, 36), (75, 36))
    buf = io.StringIO()
    doc.write(buf)
    return buf.getvalue().encode("utf-8")
