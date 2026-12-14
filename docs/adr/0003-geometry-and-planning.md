# ADR-0003: Geometry worker, capability registry and planning adapters

- Status: accepted
- Date: 2026-12-14

## Context

The spec (§03–§07) asks for STEP/mesh/DXF intake in a sandboxed CAD worker with
no network access, a capability registry where unknowns block recommendations,
and advisory `fff.v1`, `laser2d.v1` and `cnc3.v1` adapters that abstain rather
than guess. Customer CAD is confidential and can be hostile.

## Decision

1. **OCCT through `cadquery-ocp` bindings, in a spawned child process.** The
   child unshares its network namespace (falling back to a user namespace),
   installs a socket guard, and runs under CPU, memory and time limits. A crash,
   timeout or limit kills the child, not the server. OCCT is LGPL-2.1 with the
   OCCT exception: it is dynamically linked, unmodified and replaceable, and its
   notice ships in THIRD_PARTY_NOTICES. Both OCP 7.9 and 8.0 APIs are supported.
2. **Meshes (STL, 3MF) and DXF are parsed by our own code plus ezdxf**, in the
   same sandbox. STL has no units, so the user must choose them; 3MF and DXF
   units are read from the file.
3. **Capabilities are versioned rows.** A new version starts as a draft and
   supersedes the previous one. Approval needs a reviewer who did not write that
   version (admins excepted for one-person labs). Missing material, profile or
   envelope blocks approval. Only approved, unexpired versions reach adapters.
4. **A plan pins the geometry hash, drawing revision, capability id and
   version.** Any change makes it stale: an approval is withdrawn and export is
   refused. An abstention is stored as an `UNSUPPORTED` plan, so the reason is
   kept and reviewable.
5. **Estimates are physics or rule based until our own measured runs exist.**
   Ranges are stated as uncalibrated (±35% FFF, ±30% laser, ±40% CNC). FFF
   calibration uses only this tenant's runs whose owner opted in
   (`learning_permitted`), with split-conformal bias intervals (≥9 runs) and a
   ridge response surface with jackknife+ intervals that refuses extrapolation
   (≥12 runs). There is no cross-customer training.
6. **Exports are non-executable.** No G-code, slicer project or CAM program is
   produced; operators run their own approved slicer or CAM.

## Consequences

- The CAD worker adds a ~100 MB optional dependency (`geometry` extra). Inspect
  works without it.
- CNC planning is axis-aligned only. Tilted features cause an abstention rather
  than a 3+2 guess.
- Nesting is a shelf heuristic, a baseline for comparison, not an optimiser.
