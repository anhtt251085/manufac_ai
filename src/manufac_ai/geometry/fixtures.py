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
