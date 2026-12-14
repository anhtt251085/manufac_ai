"""``cnc3.v1`` — advisory 3-axis milling plan for simple prismatic parts (spec §09, P2).

From the STEP feature inventory this proposes setup candidates (spindle directions
along ±X/±Y/±Z chosen by greedy set cover of feature access directions) and an
ordered routing *draft* per setup. Estimates use the shop's approved removal and
finishing rates and stay uncalibrated until real runs are recorded.

Scope limits, stated as abstentions or critical flags:

* freeform (B-spline) surfaces and features that are not axis-aligned need 3+2 or
  5-axis work and are out of scope;
* feature recognition is not manufacturability: every plan is reviewed by a CNC
  expert, and no toolpaths, post-processor output or G-code are produced.
"""

from __future__ import annotations

from typing import Any

from manufac_ai.adapters.base import Abstention, AdapterManifest, Flag, ValidationReport
from manufac_ai.adapters.planning_base import (
    Candidate,
    PlanContext,
    PlanningAdapter,
    cost_places,
    currency,
    p,
    rng,
    usable_capabilities,
)
from manufac_ai.mir.models import CandidatePlan, Capability, Operation
from manufac_ai.units import Unit

UNCALIBRATED_SPREAD = 0.40
DIRS = {"+Z": (0, 0, 1), "-Z": (0, 0, -1), "+X": (1, 0, 0), "-X": (-1, 0, 0),
        "+Y": (0, 1, 0), "-Y": (0, -1, 0)}
PREFERENCE = ("+Z", "-Z", "+X", "-X", "+Y", "-Y")
SUPPORTED_SURFACES = {"plane", "cylinder", "cone", "torus"}


def principal(v: list[float] | tuple[float, ...], tol: float = 1e-3) -> str | None:
    for name, d in DIRS.items():
        if sum(abs(a - b) for a, b in zip(v, d, strict=True)) < tol:
            return name
    return None


class CNC3Adapter(PlanningAdapter):
    process = "cnc3"
    manifest = AdapterManifest(
        key="cnc3.v1", units=(Unit.MM, Unit.INCH),
        operations=("feature_inventory", "setup_candidates", "routing_draft", "estimate"),
        evidence_requirements=("valid single-solid STEP", "approved machine profile"),
        notes=("Advisory routing draft only: no toolpaths, no G-code.",
               "Feature recognition is not a manufacturability judgement."))
    required_parameters = (
        "mrr_cm3_min", "finish_rate_cm2_min", "drill_time_s_per_hole", "min_tool_d_mm",
        "max_tool_reach_mm", "max_drill_depth_ratio", "stock_allowance_mm",
        "material_density_g_cm3", "material_price_per_kg", "machine_rate_per_h",
        "setup_min", "labor_rate_per_h")

    def _caps(self, ctx: PlanContext) -> tuple[list[Capability], dict[str, str]]:
        caps, why = usable_capabilities(ctx, self.process, self.required_parameters)
        g = ctx.geometry or {}
        out = []
        for c in caps:
            env = [float(v) for v in c.work_envelope_mm] if c.work_envelope_mm else None
            size = sorted(g.get("size_mm", [0, 0, 0]))
            if env is None or any(a > b for a, b in zip(size, sorted(env), strict=True)):
                why[c.id] = "part does not fit the machine envelope"
                continue
            out.append(c)
        return out, why

    def supports(self, ctx: PlanContext) -> Abstention | dict[str, Any]:
        g = ctx.geometry or {}
        reasons = []
        if g.get("kind") != "step":
            reasons.append("cnc3.v1 needs a STEP B-Rep")
        else:
            if not g["valid"]:
                reasons.append("B-Rep is not valid; repair it in CAD")
            if g["solids"] != 1:
                reasons.append(f"{g['solids']} solids; one part per job")
            other = set(g["face_types"]) - SUPPORTED_SURFACES
            if other:
                reasons.append(f"freeform surfaces ({', '.join(sorted(other))}) are out of scope "
                               "for 3-axis advisory planning")
        caps, why = self._caps(ctx)
        if not caps:
            reasons.append("no approved CNC profile is usable: "
                           + ("; ".join(f"{k}: {v}" for k, v in why.items()) or "none registered"))
        if reasons:
            return Abstention(tuple(reasons))
        return {"capabilities": [c.id for c in caps], "excluded": why}

    # --------------------------------------------------------------- features
    def _needs(self, g: dict[str, Any]) -> tuple[list[dict[str, Any]], list[Flag]]:
        """Each machining need with the set of setups that can do it."""
        needs: list[dict[str, Any]] = []
        flags: list[Flag] = []
        for f in g["features"]:
            if f["type"] == "hole":
                dirs = {principal(d) for d in f["access_directions"]} - {None}
                if not dirs:
                    flags.append(Flag("not_axis_aligned", f"hole {f['id']} axis {f['axis']} "
                                      "needs indexed (3+2) machining", critical=True))
                    continue
                needs.append({"id": f["id"], "kind": "drill", "dirs": dirs, "feature": f})
            elif f["type"] == "internal_fillet":
                ax = principal(f["axis"])
                if ax is None:
                    flags.append(Flag("not_axis_aligned", f"{f['id']} is not axis-aligned",
                                      critical=True))
                    continue
                opp = "-" + ax[1] if ax[0] == "+" else "+" + ax[1]
                needs.append({"id": f["id"], "kind": "pocket_corner", "dirs": {ax, opp},
                              "feature": f})
        for fr in g["face_list"]:
            if fr["type"] != "plane":
                continue
            n = principal(fr["normal"])
            if n is None:
                flags.append(Flag("not_axis_aligned", f"face {fr['id']} normal {fr['normal']} "
                                  "needs indexed (3+2) machining", critical=True))
                continue
            # Floors/tops (normal ±Z) are faced from their own side only; walls can also be
            # flank-milled with the spindle along ±Z.
            is_wall = n[1] != "Z"
            needs.append({"id": fr["id"], "kind": "wall" if is_wall else "face",
                          "dirs": {n, "+Z", "-Z"} if is_wall else {n}, "feature": fr})
        return needs, flags

    def analyze(self, ctx: PlanContext) -> list[Flag]:
        g = ctx.geometry or {}
        if g.get("kind") != "step":
            return [Flag("no_geometry", "no STEP geometry", critical=True)]
        _, flags = self._needs(g)
        caps, _ = self._caps(ctx)
        for c in caps:
            r_min = p(c, "min_tool_d_mm") / 2
            for f in g["features"]:
                if f["type"] == "internal_fillet" and f["radius_mm"] < r_min:
                    flags.append(Flag("radius_below_tool", f"{f['id']} R{f['radius_mm']} is "
                                      f"smaller than the smallest tool radius {r_min} on {c.id}",
                                      critical=True))
                if f["type"] in ("internal_fillet",) and f["length_mm"] > p(c, "max_tool_reach_mm"):
                    flags.append(Flag("reach", f"{f['id']} depth {f['length_mm']} mm exceeds "
                                      f"tool reach {p(c, 'max_tool_reach_mm')} mm on {c.id}",
                                      critical=True))
                if f["type"] == "hole":
                    ratio = f["length_mm"] / f["diameter_mm"]
                    if ratio > p(c, "max_drill_depth_ratio"):
                        flags.append(Flag("deep_hole", f"{f['id']} depth/diameter {ratio:.1f} "
                                          f"exceeds {p(c, 'max_drill_depth_ratio'):g} on {c.id}",
                                          critical=True))
                    if f["diameter_mm"] < p(c, "min_tool_d_mm"):
                        flags.append(Flag("small_hole", f"{f['id']} Ø{f['diameter_mm']} is below "
                                          f"the smallest approved tool on {c.id}", critical=True))
        return flags

    @staticmethod
    def _cover(needs: list[dict[str, Any]]) -> list[tuple[str, list[dict[str, Any]]]]:
        left = list(needs)
        setups: list[tuple[str, list[dict[str, Any]]]] = []
        while left:
            best = max(PREFERENCE, key=lambda d: (sum(d in n["dirs"] for n in left),
                                                  -PREFERENCE.index(d)))
            done = [n for n in left if best in n["dirs"]]
            if not done:
                break
            setups.append((best, done))
            left = [n for n in left if best not in n["dirs"]]
        return setups

    def propose(self, ctx: PlanContext) -> list[Candidate] | Abstention:
        s = self.supports(ctx)
        if isinstance(s, Abstention):
            return s
        g = ctx.geometry
        assert g is not None
        needs, flags = self._needs(g)
        flags = self.analyze(ctx)
        if any(f.code == "not_axis_aligned" for f in flags):
            return Abstention(tuple(f.message for f in flags if f.code == "not_axis_aligned"))
        setups = self._cover(needs)
        caps, _ = self._caps(ctx)
        out = []
        q = ctx.quantity
        for n, c in enumerate(caps, start=1):
            allow = p(c, "stock_allowance_mm")
            sx, sy, sz = (d + 2 * allow for d in g["size_mm"])
            stock = sx * sy * sz
            removed = max(0.0, stock - g["volume_mm3"])
            holes = [f for f in g["features"] if f["type"] == "hole"]
            rough = removed / 1000 / p(c, "mrr_cm3_min")
            finish = g["surface_area_mm2"] / 100 / p(c, "finish_rate_cm2_min")
            drill = len(holes) * p(c, "drill_time_s_per_hole") / 60
            cycle = rough + finish + drill
            setup_t = len(setups) * p(c, "setup_min")
            total = cycle * q + setup_t
            lo, hi = total * (1 - UNCALIBRATED_SPREAD), total * (1 + UNCALIBRATED_SPREAD)
            mass = stock * p(c, "material_density_g_cm3") / 1e6 * q
            mat = mass * p(c, "material_price_per_kg")

            def cost(t: float, mat: float = mat, c: Capability = c, n_set: int = len(setups)
                     ) -> float:
                return mat + t / 60 * p(c, "machine_rate_per_h") + \
                    n_set * p(c, "setup_min") / 60 * p(c, "labor_rate_per_h")

            ops: list[Operation] = []
            prev: str | None = None
            routing = []
            for k, (d, items) in enumerate(setups, start=1):
                kinds: dict[str, list[str]] = {}
                for it in items:
                    kinds.setdefault(it["kind"], []).append(it["id"])
                steps = [("setup", f"setup {k}: spindle {d}; fixture chosen by machinist")]
                if "face" in kinds:
                    steps.append(("face", f"face {len(kinds['face'])} face(s)"))
                if "wall" in kinds or "pocket_corner" in kinds:
                    steps.append(("rough", "rough walls/pockets"))
                if "drill" in kinds:
                    steps.append(("drill", "spot + drill " + ", ".join(kinds["drill"])))
                steps.append(("finish", "finish passes; deburr"))
                for code, name in steps:
                    oid = f"s{k}.{code}"
                    ops.append(Operation(id=oid, name=name, resource_ids=(c.machine_id,),
                                         depends_on=(prev,) if prev else ()))
                    prev = oid
                routing.append({"setup": k, "spindle": d, "steps": [nm for _, nm in steps],
                                "covers": sorted(it["id"] for it in items)})
            plan = CandidatePlan(
                id=f"{ctx.job_id}.cnc3.{n}", job_id=ctx.job_id, process="cnc3", plan_revision=1,
                operations=tuple(ops), predicted_time=rng(lo, hi, "min", 1),
                predicted_cost=rng(cost(lo), cost(hi), currency(ctx), cost_places(ctx)),
                objective="fewest setups covering every machining need",
                assumptions=(
                    f"stock = bounding box + {allow:g} mm per side",
                    f"removal {p(c, 'mrr_cm3_min'):g} cm³/min and finishing "
                    f"{p(c, 'finish_rate_cm2_min'):g} cm²/min from the approved profile; "
                    f"uncalibrated ±{UNCALIBRATED_SPREAD:.0%}",
                    "setups assume axis-aligned access; side walls by flank milling",
                    "a CNC expert reviews tooling, fixturing and sequence before use"),
                blocked_requirements=tuple(sorted({f.requirement_id for f in flags
                                                   if f.critical and f.requirement_id})),
                evidence_refs=tuple(x for x in (ctx.geometry_sha,) if x))
            out.append(Candidate(plan, {
                "profile": c.id, "machine": c.machine_id, "material": c.material_grade,
                "setups": routing, "stock_mm": [round(sx, 3), round(sy, 3), round(sz, 3)],
                "removed_cm3": round(removed / 1000, 3),
                "cycle_min": round(cycle, 2), "holes": len(holes),
                "flags": [f.__dict__ for f in flags if c.id in f.message or
                          f.code == "not_axis_aligned"]}, c.id, 0))
        return out

    def validate(self, ctx: PlanContext, cand: Candidate) -> ValidationReport:
        g = ctx.geometry or {}
        needs, _ = self._needs(g) if g.get("kind") == "step" else ([], [])
        covered = {i for s in cand.detail["setups"] for i in s["covers"]}
        flags = [f for f in self.analyze(ctx) if f.critical and
                 (cand.capability_id in f.message or f.code == "not_axis_aligned")]
        cap = next((c for c in ctx.capabilities if c.id == cand.capability_id), None)
        return ValidationReport(
            {"all_features_covered": {n["id"] for n in needs} <= covered,
             "tools_reach_all_features": not any(
                 f.code in ("reach", "radius_below_tool", "small_hole", "deep_hole")
                 for f in flags),
             "axis_aligned": not any(f.code == "not_axis_aligned" for f in flags)},
            () if cap is not None and cap.is_valid_at(ctx.now) else ("profile not approved",))
