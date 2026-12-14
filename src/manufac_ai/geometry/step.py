"""STEP (ISO 10303-21) intake with Open CASCADE (OCP bindings), run in the sandbox.

Reports units as written in the file, B-Rep validity, solids/shells, volume, area,
bounding box, a face inventory by surface type, the face adjacency graph, simple
features (cylindrical holes and bosses, planar faces with their outward normals)
and a tessellation summary reused by the mesh checks.

Feature recognition here is an inventory, not a manufacturability judgement
(spec §09: "CNC-specific feature recognition ≠ manufacturability"). Every feature
carries an uncertainty, and the CNC adapter treats them as evidence to review.
Geometry is authoritative only within its source (spec §03).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from typing import Any

from manufac_ai.geometry.sandbox import GeometryError

MAX_STEP_BYTES = 100 * 1024 * 1024
MAX_FACES = 20_000

_LENGTH_UNIT = re.compile(
    r"\(\s*LENGTH_UNIT\s*\(\s*\)\s*NAMED_UNIT\s*\(\s*\*\s*\)\s*SI_UNIT\s*\(\s*([.A-Z$]+)\s*,"
    r"\s*\.METRE\.\s*\)\s*\)", re.I)
_CONV_UNIT = re.compile(r"CONVERSION_BASED_UNIT\s*\(\s*'([^']+)'", re.I)
_PREFIX_MM = {".MILLI.": 1.0, "$": 1000.0, ".CENTI.": 10.0, ".MICRO.": 0.001,
              ".KILO.": 1_000_000.0, ".DECI.": 100.0}
_CONV_MM = {"INCH": 25.4, "FOOT": 304.8, "MILLIMETRE": 1.0, "MILLIMETER": 1.0}


def step_units(text: str) -> tuple[str | None, float | None]:
    """Length unit as written in the STEP file: ('mm', 1.0), ('inch', 25.4), or (None, None)."""
    found: set[tuple[str, float]] = set()
    for m in _CONV_UNIT.finditer(text):
        name = m.group(1).strip().upper()
        if name in _CONV_MM:
            found.add((name.lower(), _CONV_MM[name]))
    if not found:
        for m in _LENGTH_UNIT.finditer(text):
            pre = m.group(1).upper()
            if pre in _PREFIX_MM:
                name = {1.0: "mm", 1000.0: "m", 10.0: "cm", 0.001: "um"}.get(
                    _PREFIX_MM[pre], pre)
                found.add((name, _PREFIX_MM[pre]))
    if len(found) == 1:
        return next(iter(found))
    return None, None  # absent or contradictory: never guessed


def check_step(data: bytes) -> str:
    if len(data) > MAX_STEP_BYTES:
        raise GeometryError("STEP file is too large")
    head = data[:200].lstrip()
    if not head.startswith(b"ISO-10303-21"):
        raise GeometryError("not a STEP (ISO 10303-21) file")
    try:
        return data.decode("latin-1")
    except UnicodeDecodeError as exc:  # pragma: no cover - latin-1 decodes everything
        raise GeometryError("STEP text cannot be decoded") from exc


def analyze_step_file(data: bytes, unit_choice: str | None = None,
                      deflection_mm: float = 0.05) -> dict[str, Any]:
    """Worker entry point (runs in the sandbox)."""
    import os
    import tempfile

    import numpy as np
    from OCP.Bnd import Bnd_Box
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBndLib import BRepBndLib
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.BRepGProp import BRepGProp, BRepGProp_Face
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.GeomAbs import GeomAbs_SurfaceType as ST
    from OCP.gp import gp_Pnt, gp_Vec
    from OCP.GProp import GProp_GProps
    from OCP.IFSelect import IFSelect_ReturnStatus
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_Reader
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED, TopAbs_SHELL, TopAbs_SOLID
    from OCP.TopExp import TopExp
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    try:  # OCP 7.x names
        from OCP.TopTools import (  # type: ignore[attr-defined]
            TopTools_IndexedDataMapOfShapeListOfShape,
            TopTools_IndexedMapOfShape,
        )
    except ImportError:  # OCP 8 exposes the NCollection templates directly
        from OCP.OCP.collections import (  # type: ignore[import-not-found]
            IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as TopTools_IndexedDataMapOfShapeListOfShape,  # noqa: E501
        )
        from OCP.OCP.collections import (  # type: ignore[import-not-found]
            IndexedMap_TopoDS_Shape_TopTools_ShapeMapHasher as TopTools_IndexedMapOfShape,
        )

    from manufac_ai.geometry.mesh import analyze_triangles

    text = check_step(data)
    unit, to_mm = step_units(text)
    unit_source = "step file"
    if unit is None:
        if unit_choice is None:
            raise GeometryError("the STEP file does not state one length unit; choose mm or inch")
        unit, to_mm = unit_choice, {"mm": 1.0, "in": 25.4}[unit_choice]
        unit_source = "chosen by user"
    elif unit_choice is not None and abs({"mm": 1.0, "in": 25.4}[unit_choice] - to_mm) > 1e-12:
        raise GeometryError(f"you chose {unit_choice}, but the STEP file says {unit}")

    with tempfile.NamedTemporaryFile(suffix=".step", delete=False) as f:
        f.write(data)
        path = f.name
    try:
        Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
        if unit_source == "chosen by user":
            Interface_Static.SetCVal_s("xstep.cascade.unit", "MM")
        reader = STEPControl_Reader()
        if reader.ReadFile(path) != IFSelect_ReturnStatus.IFSelect_RetDone:
            raise GeometryError("STEP file could not be read")
        reader.TransferRoots()
        shape = reader.OneShape()
    finally:
        os.unlink(path)
    if shape.IsNull():
        raise GeometryError("STEP file has no shape")

    _face = getattr(TopoDS, "Face_s", None) or TopoDS.Face

    faces_map = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces_map)
    nfaces = faces_map.Extent()
    if nfaces == 0:
        raise GeometryError("STEP file has no faces (not a B-Rep solid?)")
    if nfaces > MAX_FACES:
        raise GeometryError(f"STEP has {nfaces} faces; the limit is {MAX_FACES}")
    solids, shells = TopTools_IndexedMapOfShape(), TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_SOLID, solids)
    TopExp.MapShapes_s(shape, TopAbs_SHELL, shells)

    vp, sp = GProp_GProps(), GProp_GProps()
    BRepGProp.VolumeProperties_s(shape, vp)
    BRepGProp.SurfaceProperties_s(shape, sp)
    box = Bnd_Box()
    try:
        BRepBndLib.AddOptimal_s(shape, box, False, False)  # tight box, no gap
    except AttributeError:  # pragma: no cover - older bindings
        BRepBndLib.Add_s(shape, box)
    pmin, pmax = box.CornerMin(), box.CornerMax()
    x0, y0, z0, x1, y1, z1 = pmin.X(), pmin.Y(), pmin.Z(), pmax.X(), pmax.Y(), pmax.Z()

    type_names = {ST.GeomAbs_Plane: "plane", ST.GeomAbs_Cylinder: "cylinder",
                  ST.GeomAbs_Cone: "cone", ST.GeomAbs_Sphere: "sphere",
                  ST.GeomAbs_Torus: "torus", ST.GeomAbs_BSplineSurface: "bspline",
                  ST.GeomAbs_BezierSurface: "bezier",
                  ST.GeomAbs_SurfaceOfRevolution: "revolution",
                  ST.GeomAbs_SurfaceOfExtrusion: "extrusion",
                  ST.GeomAbs_OffsetSurface: "offset"}
    faces: list[dict[str, Any]] = []
    for i in range(1, nfaces + 1):
        face = _face(faces_map.FindKey(i))
        ad = BRepAdaptor_Surface(face)
        st = type_names.get(ad.GetType(), "other")
        u = (ad.FirstUParameter() + ad.LastUParameter()) / 2
        v = (ad.FirstVParameter() + ad.LastVParameter()) / 2
        pnt, vec = gp_Pnt(), gp_Vec()
        BRepGProp_Face(face).Normal(u, v, pnt, vec)  # outward, orientation-aware
        n = (vec.X(), vec.Y(), vec.Z())
        nn = math.sqrt(sum(c * c for c in n)) or 1.0
        n = tuple(c / nn for c in n)
        fp = GProp_GProps()
        BRepGProp.SurfaceProperties_s(face, fp)
        fb = Bnd_Box()
        try:
            BRepBndLib.AddOptimal_s(face, fb, False, False)
        except AttributeError:  # pragma: no cover
            BRepBndLib.Add_s(face, fb)
        fmin, fmax = fb.CornerMin(), fb.CornerMax()
        rec: dict[str, Any] = {"id": f"F{i}", "type": st, "area_mm2": round(fp.Mass(), 4),
                               "normal": [round(c, 6) for c in n],
                               "point": [round(pnt.X(), 4), round(pnt.Y(), 4), round(pnt.Z(), 4)],
                               "bbox": [round(fmin.X(), 4), round(fmin.Y(), 4), round(fmin.Z(), 4),
                                        round(fmax.X(), 4), round(fmax.Y(), 4), round(fmax.Z(), 4)]}
        if st == "cylinder":
            cyl = ad.Cylinder()
            ax = cyl.Axis()
            loc, d = ax.Location(), ax.Direction()
            # Concave (hole) when the outward normal points toward the axis.
            to_axis = (pnt.X() - loc.X(), pnt.Y() - loc.Y(), pnt.Z() - loc.Z())
            dd = (d.X(), d.Y(), d.Z())
            along = sum(a * b for a, b in zip(to_axis, dd, strict=True))
            radial = [to_axis[k] - along * dd[k] for k in range(3)]
            rec.update(radius_mm=round(cyl.Radius(), 6),
                       axis=[round(c, 6) for c in dd],
                       axis_point=[round(loc.X(), 4), round(loc.Y(), 4), round(loc.Z(), 4)],
                       concave=sum(radial[k] * n[k] for k in range(3)) < 0,
                       u_span=round(ad.LastUParameter() - ad.FirstUParameter(), 6))
        if face.Orientation() == TopAbs_REVERSED:
            rec["reversed"] = True
        faces.append(rec)

    # Face adjacency graph: faces sharing an edge.
    emap = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape, TopAbs_EDGE, TopAbs_FACE, emap)
    adj: set[tuple[int, int]] = set()
    for i in range(1, emap.Extent() + 1):
        idx = sorted({faces_map.FindIndex(f) for f in emap.FindFromIndex(i)})
        for a in range(len(idx)):
            for b in range(a + 1, len(idx)):
                adj.add((idx[a], idx[b]))
    neighbours: dict[int, set[int]] = defaultdict(set)
    for a, b in adj:
        neighbours[a].add(b)
        neighbours[b].add(a)

    features = _features(faces, neighbours)

    BRepMesh_IncrementalMesh(shape, deflection_mm, False, 0.3, True)
    tris = []
    for i in range(1, nfaces + 1):
        face = _face(faces_map.FindKey(i))
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(face, loc)
        if tri is None:
            continue
        trsf = loc.Transformation()
        pts = np.array([[p.X(), p.Y(), p.Z()] for p in
                        (tri.Node(k).Transformed(trsf) for k in range(1, tri.NbNodes() + 1))])
        idx = np.array([tri.Triangle(k).Get() for k in range(1, tri.NbTriangles() + 1)]) - 1
        if face.Orientation() == TopAbs_REVERSED:
            idx = idx[:, [0, 2, 1]]
        tris.append(pts[idx])
    mesh = analyze_triangles(np.concatenate(tris)) if tris else None

    counts: dict[str, int] = defaultdict(int)
    for fr in faces:
        counts[fr["type"]] += 1
    return {
        "kind": "step", "unit": unit, "unit_source": unit_source, "unit_to_mm": to_mm,
        "valid": bool(BRepCheck_Analyzer(shape).IsValid()),
        "solids": solids.Extent(), "shells": shells.Extent(), "faces": nfaces,
        "face_types": dict(counts),
        "volume_mm3": round(vp.Mass(), 4), "surface_area_mm2": round(sp.Mass(), 4),
        "bbox_min_mm": [round(x0, 4), round(y0, 4), round(z0, 4)],
        "bbox_max_mm": [round(x1, 4), round(y1, 4), round(z1, 4)],
        "size_mm": [round(x1 - x0, 4), round(y1 - y0, 4), round(z1 - z0, 4)],
        "face_list": faces,
        "adjacency": sorted([f"F{a}", f"F{b}"] for a, b in adj),
        "features": features,
        "mesh": mesh,
    }


def _features(faces: list[dict[str, Any]], nb: dict[int, set[int]]) -> list[dict[str, Any]]:
    """Group coaxial cylinders into holes/bosses; list planar faces."""
    out: list[dict[str, Any]] = []
    cyl = [(i + 1, f) for i, f in enumerate(faces) if f["type"] == "cylinder"]
    groups: list[list[tuple[int, dict[str, Any]]]] = []
    for idx, f in cyl:
        for g in groups:
            g0 = g[0][1]
            if abs(g0["radius_mm"] - f["radius_mm"]) < 1e-4 and g0["concave"] == f["concave"] \
                    and abs(abs(sum(a * b for a, b in zip(g0["axis"], f["axis"], strict=True)))
                            - 1) < 1e-6 and _coaxial(g0, f):
                g.append((idx, f))
                break
        else:
            groups.append([(idx, f)])
    for n, g in enumerate(groups, start=1):
        f0 = g[0][1]
        ids = {i for i, _ in g}
        ax = f0["axis"]
        bottoms = [faces[j - 1] for i in ids for j in nb[i] if j not in ids
                   and faces[j - 1]["type"] in ("plane", "cone")
                   and (faces[j - 1]["type"] == "cone"
                        or abs(abs(sum(a * b for a, b in zip(faces[j - 1]["normal"], ax,
                                                             strict=True))) - 1) < 1e-6)
                   and faces[j - 1]["area_mm2"] <= math.pi * f0["radius_mm"] ** 2 * 1.05]
        full = sum(f["u_span"] for _, f in g) >= 2 * math.pi - 1e-3
        if full:
            kind = "hole" if f0["concave"] else "boss"
        else:
            kind = "internal_fillet" if f0["concave"] else "fillet"
        lo = min(sum(faces[i - 1]["bbox"][k] * ax[k] if ax[k] > 0 else
                     faces[i - 1]["bbox"][k + 3] * ax[k] for k in range(3)) for i in ids)
        hi = max(sum(faces[i - 1]["bbox"][k + 3] * ax[k] if ax[k] > 0 else
                     faces[i - 1]["bbox"][k] * ax[k] for k in range(3)) for i in ids)
        prefix = {"hole": "H", "boss": "B", "internal_fillet": "IF", "fillet": "R"}[kind]
        feat = {"id": f"{prefix}{n}", "type": kind,
                "diameter_mm": round(2 * f0["radius_mm"], 4), "axis": ax,
                "axis_point": f0["axis_point"], "faces": [f"F{i}" for i in sorted(ids)],
                "length_mm": round(hi - lo, 4), "uncertainty": 0.2}
        if kind in ("internal_fillet", "fillet"):
            feat["radius_mm"] = round(f0["radius_mm"], 4)
            out.append(feat)
            continue
        if kind == "hole":
            # access direction = unit vector from the part toward the tool (tool axis).
            feat["through"] = not bottoms
            if not bottoms:
                feat["access_directions"] = [ax, [-c for c in ax]]
            else:
                bn = bottoms[0]["normal"]  # bottom's outward normal points out of the hole
                sign = 1.0 if sum(a * b for a, b in zip(bn, ax, strict=True)) >= 0 else -1.0
                feat["access_directions"] = [[sign * c for c in ax]]
        out.append(feat)
    planes = [(i + 1, f) for i, f in enumerate(faces) if f["type"] == "plane"]
    dirs: dict[tuple[float, ...], float] = defaultdict(float)
    for _, f in planes:
        dirs[tuple(round(c, 3) for c in f["normal"])] += f["area_mm2"]
    out.append({"id": "PLANES", "type": "planar_faces", "count": len(planes),
                "normals_by_area": [{"normal": list(k), "area_mm2": round(v, 3)}
                                    for k, v in sorted(dirs.items(), key=lambda kv: -kv[1])],
                "uncertainty": 0.0})
    return out


def _coaxial(a: dict[str, Any], b: dict[str, Any]) -> bool:
    d = a["axis"]
    w = [b["axis_point"][k] - a["axis_point"][k] for k in range(3)]
    along = sum(w[k] * d[k] for k in range(3))
    off = [w[k] - along * d[k] for k in range(3)]
    return math.sqrt(sum(c * c for c in off)) < 1e-3
