# Project understanding (from Technical Spec v0.2 and Business Plan v0.2)

This is a summary of the technical direction for contributors. Commercial
figures, budgets and named prospects from the internal business plan are left
out on purpose, because this repository is public.

## What we are building

An **engineering-evidence engine** for high-mix Vietnamese manufacturers. It is
*advisory software*: it reads drawings and CAD, structures their requirements,
detects revision changes and drafts traceable inspection records. A qualified
customer engineer signs off every manufacturing decision. It is **not** a
factory, a marketplace, an autonomous CAM system or a quality certifier.

Positioning (VI): *Trợ lý kỹ thuật sản xuất: kiểm tra bản vẽ, quản lý thay đổi,
chuẩn bị hồ sơ kiểm tra và hỗ trợ lựa chọn phương án sản xuất có căn cứ.*

## Staged scope

| Priority | Module | Status in this repo |
|---|---|---|
| P0 commercial | **Core + Inspect**: PDF/STEP ingestion, requirement extraction, revision diff, inspection draft, export | Vector-PDF parser, OCR fallback (always reviewed), ISO 286 fit limits (inferred, reviewed), `/Rotate` handling, drawing checks, revision diff, review UI, balloon renumbering, instruments, customer XLSX templates, exports, measurement comparison, redactable audit ✅ |
| P0 research | **Additive / FFF**: calibrated profile recommender from our own lab data (116 planned prints) | `fff.v1` (orientation, support, physics estimate, bias/deviation models once ≥9/≥12 own runs exist), stage B/C/D run plans (12 + 80 + 24), blinded stage D, E4 and E5 analyses, read-only Moonraker monitor ✅; lab runs ⏳ |
| P1 | Laser2D / sheet metal: DXF closed contours, estimates, nesting baseline | `laser2d.v1`: DXF contour checks, shelf nesting, uncalibrated estimates ✅; validation partner ⏳ |
| P2 | CNC3 advisory planning; 3+2 / five-axis later | `cnc3.v1`: STEP features (holes, bosses, fillets), axis-aligned setup cover, tool reach and radius checks, abstains on tilted features ✅; sponsor ⏳ |
| Backlog | Injection molding, welding, metal AM, robotics | Not planned |

## Non-negotiable rules (enforced in code)

| Rule | Where |
|---|---|
| Unknown is never turned into zero; an inferred value never becomes an approved spec | `mir/models.py` validators |
| Never silently change decimals, signs, units or tolerances; unit conversion is always explicit | `units.py` (Decimal only, no default unit) |
| GD&T and datum relations always go to a human | `Requirement._flag_gdt`, `inspect.v1.supports` |
| Unsupported input gets an explicit **abstention**, never a best guess | `adapters/base.py` (`Abstention`) |
| Lifecycle `DRAFT → NEEDS_INPUT/UNSUPPORTED → REVIEW_READY → APPROVED_ADVISORY → EXPORTED`; no `ACCEPTED` part state | `lifecycle.py` |
| Any change to a revision or profile invalidates approval; a stale revision cannot be exported | `Lifecycle.notify_source_change`, `can_export` |
| Measurements are compared only for confirmed, fully toleranced simple dimensions; the result is a range comparison, not acceptance | `InspectAdapter.compare` |
| No machine-write endpoints; exports are non-executable | API + test `test_no_machine_write_endpoints` |
| Tenant isolation, idempotent creates, optimistic concurrency | `api/app.py` + tests |
| Data/license register with source, license, purpose, owner and deletion policy; ambiguous assets quarantined | `registry/assets.toml` + `manufac license-gate` |
| The LLM extracts and explains; it never overrides constraints | the P0 parser is deterministic (no LLM); rule kept for later work |
| Inferred values (general tolerance, bare numbers) are never bulk-confirmed | `service._bulk_ok`, provenance `INFERRED` |
| Approval is pinned to a revision and document hash; audit log is hash-chained and append-only (DB triggers) | `service.approve`, `store.py`, `manufac audit-verify` |

## Architecture target

Modular monolith: FastAPI/Python, React/TypeScript, PostgreSQL and an object
store. A sandboxed C++/OCCT CAD worker with no network access, plus asynchronous
ML jobs. Local-first deployment for confidential data. No Kubernetes and no
foundation-model pretraining.

```
ingest+revision ─► evidence & geometry ─► capability registry
        │                  │                      │
        └──────► MIR (versioned JSON Schema) ◄────┘
                           │
       process adapters: inspect.v1 | fff.v1 | laser2d.v1 | cnc3.v1
       supports → analyze → propose → estimate → validate → export
                           │
             review & feedback (human approval, audit)
                           │
         execution boundary: humans run slicer/CAM; no machine writes
```

## Acceptance gates (proposed, not yet measured)

- E1 parsing: ≥95% precision and ≥90% recall on supported fields.
- E2 geometry: ≥95% correct units and shape quantities, zero silent unit errors.
- E3 revision: ≥95% recall of changed fields, zero critical misses in 50 blind drawings.
- E4 FFF: ≥10% median time or cost reduction with no worse first-pass conformance.
- E5 prediction intervals: 90% interval coverage between 85% and 95%.
- E6 shop pilot: ≥30% review time saved over ≥50 paired jobs.
- E7 security: tenant isolation, malicious-file limits, backup and restore tested.

The synthetic generator (`manufac synth`) supports E1–E3 development only.
Synthetic scores must never be presented as factory accuracy.

## Progress against spec §11

Software built (see README and ADR-0002/0003): everything in the staged scope
table marked ✅, plus the capability registry (versioned, four-eyes approval),
plans pinned to geometry/revision/capability with automatic invalidation, MIR
0.2.0, verified backup/restore, job and tenant deletion, a Dockerfile and an
EN/VI interface switch for the planning screens.

Not done, and not doable in software alone:

1. Measure E1/E3 on real, customer-authorized drawings (with a data agreement
   recorded in `registry/assets.toml`). Synthetic scores are not evidence.
2. Run the FFF lab protocol (stages B–D) and record the runs; until then every
   FFF estimate is an uncalibrated ±35% physics estimate, and E4/E5 cannot be
   evaluated.
3. Validate laser and CNC estimates with a partner shop; until then they are
   uncalibrated (±30% / ±40%).
4. E6 shop pilot. E7: the security tests run in CI, but no external penetration
   test has been done.
5. Translate the inspection review screens to Vietnamese (the planning screens
   and navigation are translated).

## Open questions carried from the spec

Lab site and ventilation; printer and instrument choice; licenses for downloaded
data and weights; advisor availability; whether the inspection workflow is
painful enough to pay for; whether customers will authorize their data; and
whether vendor integration terms allow the planned use.
