"""Synthetic CAD fixtures with known answers (tests and demos only)."""

from __future__ import annotations

import os
import tempfile


def plate_step(length: float = 100.0, width: float = 60.0, thick: float = 10.0,
               through_d: float = 10.0, blind_d: float = 6.0, blind_depth: float = 5.0,
               unit: str = "MM") -> bytes:
    """Plate with one through hole and one blind hole; written in ``unit`` (MM or INCH).

    Dimensions are given in mm; with ``unit="INCH"`` the file states inches and
    OCCT converts the coordinates.
    """
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    shape = BRepPrimAPI_MakeBox(length, width, thick).Shape()
    through = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(length * 0.3, width / 2, -1),
                                              gp_Dir(0, 0, 1)), through_d / 2, thick + 2).Shape()
    blind = BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(length * 0.7, width / 2,
                                                   thick - blind_depth), gp_Dir(0, 0, 1)),
                                     blind_d / 2, blind_depth + 1).Shape()
    shape = BRepAlgoAPI_Cut(BRepAlgoAPI_Cut(shape, through).Shape(), blind).Shape()
    w = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", unit)
    w.Transfer(shape, STEPControl_AsIs)
    fd, path = tempfile.mkstemp(suffix=".step")
    os.close(fd)
    try:
        w.Write(path)
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)


def block_step(pocket_r: float = 4.0, tilted_hole: bool = False, side_hole: bool = True
               ) -> bytes:
    """80x50x30 block: top pocket 40x24x10 with corner radius ``pocket_r``, a Ø8 through
    hole along Z, an optional Ø6 side hole along X and an optional tilted hole."""
    import math

    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    from OCP.Interface import Interface_Static
    from OCP.STEPControl import STEPControl_AsIs, STEPControl_Writer

    def box(x, y, z, dx, dy, dz):
        return BRepPrimAPI_MakeBox(gp_Pnt(x, y, z), dx, dy, dz).Shape()

    def cyl(x, y, z, d, r, h):
        return BRepPrimAPI_MakeCylinder(gp_Ax2(gp_Pnt(x, y, z), gp_Dir(*d)), r, h).Shape()

    part = box(0, 0, 0, 80, 50, 30)
    x0, y0, w, h, depth, r = 20.0, 13.0, 40.0, 24.0, 10.0, pocket_r
    z = 30 - depth
    tool = box(x0 + r, y0, z, w - 2 * r, h, depth + 1)
    tool = BRepAlgoAPI_Fuse(tool, box(x0, y0 + r, z, w, h - 2 * r, depth + 1)).Shape()
    for cx, cy in ((x0 + r, y0 + r), (x0 + w - r, y0 + r), (x0 + r, y0 + h - r),
                   (x0 + w - r, y0 + h - r)):
        tool = BRepAlgoAPI_Fuse(tool, cyl(cx, cy, z, (0, 0, 1), r, depth + 1)).Shape()
    part = BRepAlgoAPI_Cut(part, tool).Shape()
    part = BRepAlgoAPI_Cut(part, cyl(10, 10, -1, (0, 0, 1), 4, 32)).Shape()
    if side_hole:
        part = BRepAlgoAPI_Cut(part, cyl(-1, 40, 8, (1, 0, 0), 3, 82)).Shape()
    if tilted_hole:
        s = 1 / math.sqrt(2)
        part = BRepAlgoAPI_Cut(part, cyl(65, 40, 5, (s, 0, s), 2.5, 40)).Shape()
    w_ = STEPControl_Writer()
    Interface_Static.SetCVal_s("write.step.unit", "MM")
    w_.Transfer(part, STEPControl_AsIs)
    fd, path = tempfile.mkstemp(suffix=".step")
    os.close(fd)
    try:
        w_.Write(path)
        with open(path, "rb") as f:
            return f.read()
    finally:
        os.unlink(path)
