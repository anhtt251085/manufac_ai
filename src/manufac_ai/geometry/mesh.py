"""Triangle-mesh intake and analysis for STL and 3MF (spec §03 ingest, §06 DfAM).

Measured, not judged: the report states watertightness, size, volume, overhang
area per candidate orientation and sampled wall thickness. Thresholds (minimum
wall, overhang angle) come from an *approved profile* in the ``fff.v1`` adapter;
nothing here makes a strength claim.

STL has no units. The caller must say what unit the file is in; it is never assumed.
3MF states its unit in the model (the 3MF core spec defines millimetre when the
attribute is absent; that is reported as ``unit_source="3mf default"``).
"""

from __future__ import annotations

import io
import re
import struct
import zipfile
from typing import Any

import numpy as np

from manufac_ai.geometry.sandbox import GeometryError

MAX_TRIANGLES = 2_000_000
MAX_FILE_BYTES = 200 * 1024 * 1024
THICKNESS_SAMPLES = 300
THICKNESS_MAX_FACES = 60_000

_3MF_UNITS = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4,
              "foot": 304.8, "meter": 1000.0}
_UNIT_TO_MM = {"mm": 1.0, "um": 0.001, "in": 25.4, "cm": 10.0, "m": 1000.0}


# --------------------------------------------------------------------- readers
def read_stl(data: bytes) -> np.ndarray:
    """Return triangles as an (n, 3, 3) float64 array in file units."""
    if len(data) > MAX_FILE_BYTES:
        raise GeometryError("mesh file is too large")
    if len(data) >= 84:
        (n,) = struct.unpack_from("<I", data, 80)
        if 84 + 50 * n == len(data):
            if n == 0 or n > MAX_TRIANGLES:
                raise GeometryError(f"STL has {n} triangles (allowed 1–{MAX_TRIANGLES})")
            rec = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")])
            arr = np.frombuffer(data, dtype=rec, count=n, offset=84)
            return arr["v"].astype(np.float64)
    head = data[:512].lstrip().lower()
    if not head.startswith(b"solid"):
        raise GeometryError("not an STL file")
    text = data.decode("ascii", errors="strict") if data.isascii() else None
    if text is None:
        raise GeometryError("ASCII STL contains non-ASCII bytes")
    nums = re.findall(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", text)
    if not nums or len(nums) % 3:
        raise GeometryError("ASCII STL has no complete triangles")
    if len(nums) // 3 > MAX_TRIANGLES:
        raise GeometryError("STL has too many triangles")
    try:
        v = np.array(nums, dtype=np.float64)
    except ValueError as exc:
        raise GeometryError("ASCII STL has a malformed number") from exc
    return v.reshape(-1, 3, 3)


def read_3mf(data: bytes) -> tuple[np.ndarray, str, str]:
    """Return (triangles in mm, unit name, unit source) for all mesh objects of a 3MF
    build. Build-item and component transforms are applied."""
    from xml.etree import ElementTree as ET

    if len(data) > MAX_FILE_BYTES or not data.startswith(b"PK"):
        raise GeometryError("not a 3MF file")
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise GeometryError("not a 3MF file") from exc
    if sum(i.file_size for i in z.infolist()) > 4 * MAX_FILE_BYTES:
        raise GeometryError("3MF expands to too much data")
    name = next((n for n in z.namelist() if n.lower().endswith(".model")), None)
    if name is None:
        raise GeometryError("3MF has no model part")
    xml = z.read(name)
    if b"<!DOCTYPE" in xml[:2000] or b"<!ENTITY" in xml:
        raise GeometryError("3MF model uses DTD/entities, which are not accepted")
    root = ET.fromstring(xml)
    ns = {"m": root.tag[1:].split("}")[0]} if root.tag.startswith("{") else {"m": ""}
    unit = root.get("unit")
    source = "3mf model" if unit else "3mf default"
    unit = unit or "millimeter"
    if unit not in _3MF_UNITS:
        raise GeometryError(f"unsupported 3MF unit {unit!r}")
    k = _3MF_UNITS[unit]

    def q(tag: str) -> str:
        return f"m:{tag}" if ns["m"] else tag

    objects: dict[str, Any] = {o.get("id"): o for o in root.iter(
        f"{{{ns['m']}}}object" if ns["m"] else "object")}

    def matrix(attr: str | None) -> np.ndarray:
        m = np.eye(4)
        if attr:
            vals = [float(x) for x in attr.split()]
            if len(vals) != 12:
                raise GeometryError("bad 3MF transform")
            m[:3, :3] = np.array(vals[:9]).reshape(3, 3).T
            m[:3, 3] = vals[9:]
        return m

    tris: list[np.ndarray] = []
    count = 0

    def emit(oid: str, tf: np.ndarray, depth: int = 0) -> None:
        nonlocal count
        if depth > 8 or oid not in objects:
            raise GeometryError("3MF object reference is invalid or too deep")
        o = objects[oid]
        mesh = o.find(q("mesh"), ns)
        if mesh is not None:
            vs = np.array([[float(v.get("x")), float(v.get("y")), float(v.get("z"))]
                           for v in mesh.find(q("vertices"), ns)], dtype=np.float64)
            idx = np.array([[int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))]
                            for t in mesh.find(q("triangles"), ns)], dtype=np.int64)
            count += len(idx)
            if count > MAX_TRIANGLES:
                raise GeometryError("3MF has too many triangles")
            if len(idx) and (idx.min() < 0 or idx.max() >= len(vs)):
                raise GeometryError("3MF triangle refers to a missing vertex")
            vh = np.c_[vs, np.ones(len(vs))] @ tf.T
            tris.append(vh[:, :3][idx])
        comps = o.find(q("components"), ns)
        if comps is not None:
            for c in comps:
                emit(c.get("objectid"), tf @ matrix(c.get("transform")), depth + 1)

    build = root.find(q("build"), ns)
    if build is None:
        raise GeometryError("3MF has no build")
    for item in build:
        emit(item.get("objectid"), matrix(item.get("transform")))
    if not tris:
        raise GeometryError("3MF build has no triangles")
    return np.concatenate(tris) * k, unit, source


# -------------------------------------------------------------------- analysis
def _weld(tri: np.ndarray, tol: float) -> tuple[np.ndarray, np.ndarray]:
    pts = tri.reshape(-1, 3)
    keys = np.round(pts / tol).astype(np.int64)
    _, first, inv = np.unique(keys, axis=0, return_index=True, return_inverse=True)
    return pts[first], inv.reshape(-1, 3)


def _components(faces: np.ndarray, nverts: int) -> int:
    parent = np.arange(nverts)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, c in faces:
        ra, rb, rc = find(a), find(b), find(c)
        parent[rb] = ra
        parent[find(rc)] = ra
    used = np.unique(faces)
    return len({find(int(v)) for v in used})


def _ray_thickness(tri: np.ndarray, normals: np.ndarray, areas: np.ndarray,
                   samples: int) -> np.ndarray:
    """Distance from sampled face centroids along the inward normal to the next face."""
    if len(tri) > THICKNESS_MAX_FACES:
        return np.array([])
    order = np.argsort(-areas)[:samples]
    v0, e1, e2 = tri[:, 0], tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]
    out = []
    for i in order:
        o = tri[i].mean(axis=0)
        d = -normals[i]
        o = o + d * 1e-6
        p = np.cross(d, e2)
        det = np.einsum("ij,ij->i", e1, p)
        ok = np.abs(det) > 1e-12
        inv = np.where(ok, 1.0 / np.where(ok, det, 1.0), 0.0)
        s = o - v0
        u = np.einsum("ij,ij->i", s, p) * inv
        qv = np.cross(s, e1)
        v = (qv @ d) * inv
        t = np.einsum("ij,ij->i", e2, qv) * inv
        hit = ok & (u >= 0) & (v >= 0) & (u + v <= 1) & (t > 1e-5)
        hit[i] = False
        if hit.any():
            out.append(float(t[hit].min()))
    return np.array(out)


AXES = {"+Z": (0, 0, 1), "-Z": (0, 0, -1), "+X": (1, 0, 0), "-X": (-1, 0, 0),
        "+Y": (0, 1, 0), "-Y": (0, -1, 0)}


def analyze_triangles(tri_mm: np.ndarray, *, overhang_deg: float = 45.0) -> dict[str, Any]:
    """Analyse triangles given in millimetres."""
    if len(tri_mm) == 0:
        raise GeometryError("mesh has no triangles")
    if not np.isfinite(tri_mm).all():
        raise GeometryError("mesh has NaN or infinite coordinates")
    lo, hi = tri_mm.reshape(-1, 3).min(axis=0), tri_mm.reshape(-1, 3).max(axis=0)
    size = hi - lo
    diag = float(np.linalg.norm(size)) or 1.0
    verts, faces = _weld(tri_mm, max(diag * 1e-7, 1e-9))
    t = verts[faces]
    cross = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    dbl = np.linalg.norm(cross, axis=1)
    degenerate = dbl <= (diag * 1e-9) ** 2
    areas = dbl / 2
    normals = np.where(dbl[:, None] > 0, cross / np.where(dbl > 0, dbl, 1)[:, None], 0)

    good = ~degenerate
    f = faces[good]
    directed = np.concatenate([f[:, [0, 1]], f[:, [1, 2]], f[:, [2, 0]]])
    und = np.sort(directed, axis=1)
    _, ucount = np.unique(und, axis=0, return_counts=True)
    _, dcount = np.unique(directed, axis=0, return_counts=True)
    boundary = int((ucount == 1).sum())
    nonmanifold = int((ucount > 2).sum())
    flipped = int((dcount > 1).sum())
    watertight = boundary == 0 and nonmanifold == 0 and flipped == 0

    vol = float(np.einsum("ij,ij->i", t[:, 0], np.cross(t[:, 1], t[:, 2])).sum() / 6.0)
    shells = _components(f, len(verts)) if len(f) else 0

    cos_lim = np.cos(np.radians(90 - overhang_deg))  # faces steeper than this need support
    cents = t.mean(axis=1)
    orient = []
    for name, ax in AXES.items():
        d = np.array(ax, dtype=float)
        h = cents @ d
        zmin = (verts @ d).min()
        zmax = (verts @ d).max()
        nd = normals @ d
        on_bed = (nd < -0.999) & (np.abs(t @ d - zmin).max(axis=1) < max(1e-3, diag * 1e-6))
        over = (nd < -cos_lim) & ~on_bed & good
        proj = areas * np.abs(nd)
        orient.append({
            "up": name, "height_mm": round(float(zmax - zmin), 3),
            "bed_contact_mm2": round(float(areas[on_bed].sum()), 2),
            "overhang_area_mm2": round(float(proj[over].sum()), 2),
            "support_volume_est_mm3": round(float((proj[over] * (h[over] - zmin)).sum()), 1),
        })
    orient.sort(key=lambda o: (o["support_volume_est_mm3"], o["height_mm"],
                               -o["bed_contact_mm2"]))

    thick = _ray_thickness(t[good], normals[good], areas[good], THICKNESS_SAMPLES) \
        if watertight else np.array([])
    return {
        "triangles": int(len(tri_mm)), "vertices": int(len(verts)),
        "degenerate_triangles": int(degenerate.sum()),
        "bbox_min_mm": [round(float(x), 4) for x in lo],
        "bbox_max_mm": [round(float(x), 4) for x in hi],
        "size_mm": [round(float(x), 4) for x in size],
        "surface_area_mm2": round(float(areas.sum()), 3),
        "volume_mm3": round(abs(vol), 3) if watertight else None,
        "inverted_normals": bool(watertight and vol < 0),
        "watertight": watertight, "boundary_edges": boundary,
        "non_manifold_edges": nonmanifold, "inconsistent_orientation_edges": flipped,
        "shells": shells,
        "orientations": orient,
        "overhang_angle_deg": overhang_deg,
        "wall_thickness_mm": None if thick.size == 0 else {
            "samples": int(thick.size), "min": round(float(thick.min()), 3),
            "p05": round(float(np.percentile(thick, 5)), 3),
            "median": round(float(np.median(thick)), 3)},
    }


def analyze_mesh_file(data: bytes, kind: str, unit: str | None) -> dict[str, Any]:
    """Worker entry point (runs inside the sandbox)."""
    if kind == "stl":
        if unit is None:
            raise GeometryError("STL files have no units; choose mm or inch")
        if unit not in _UNIT_TO_MM:
            raise GeometryError(f"unsupported unit {unit!r}")
        tri = read_stl(data) * _UNIT_TO_MM[unit]
        unit_name, source = unit, "chosen by user"
    elif kind == "3mf":
        tri, unit_name, source = read_3mf(data)
        if unit is not None:
            mm = _3MF_UNITS[unit_name]
            if abs(_UNIT_TO_MM.get(unit, -1) - mm) > 1e-12:
                raise GeometryError(f"you chose {unit}, but the 3MF says {unit_name}")
    else:
        raise GeometryError(f"unsupported mesh kind {kind!r}")
    out = analyze_triangles(tri)
    out.update(kind=kind, unit=unit_name, unit_source=source)
    return out


def triangles_to_stl(tri: np.ndarray) -> bytes:
    """Binary STL writer (used for fixtures and STEP tessellation exports)."""
    n = len(tri)
    out = io.BytesIO()
    out.write(b"manufac_ai binary STL".ljust(80, b" "))
    out.write(struct.pack("<I", n))
    rec = np.zeros(n, dtype=np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("a", "<u2")]))
    cr = np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0])
    nn = np.linalg.norm(cr, axis=1)
    rec["n"] = cr / np.where(nn > 0, nn, 1)[:, None]
    rec["v"] = tri
    out.write(rec.tobytes())
    return out.getvalue()


def box_triangles(x: float, y: float, z: float, origin: tuple[float, float, float] = (0, 0, 0)
                  ) -> np.ndarray:
    """Outward-oriented box (fixture helper)."""
    ox, oy, oz = origin
    p = np.array([[ox, oy, oz], [ox + x, oy, oz], [ox + x, oy + y, oz], [ox, oy + y, oz],
                  [ox, oy, oz + z], [ox + x, oy, oz + z], [ox + x, oy + y, oz + z],
                  [ox, oy + y, oz + z]], dtype=float)
    quads = [(0, 3, 2, 1), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
    tris = []
    for a, b, c, d in quads:
        tris += [(a, b, c), (a, c, d)]
    return p[np.array(tris)]
