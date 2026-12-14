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
| P0 commercial | **Core + Inspect**: PDF/STEP ingestion, requirement extraction, revision diff, inspection draft, export | MIR, vector-PDF parser, revision diff, review UI, approval, ballooned PDF/CSV/XLSX/JSON export, measurement comparison, audit ✅; OCR fallback, STEP/OCCT worker, customer templates ⏳ |
| P0 research | **Additive / FFF**: calibrated profile recommender from our own lab data (116 planned prints) | MIR `Capability`/`Outcome` contracts ✅; `fff.v1` ⏳ |
| P1 | Laser2D / sheet metal: DXF closed contours, estimates, nesting baseline | ⏳ after a validation partner is found |
| P2 | CNC3 advisory planning; 3+2 / five-axis later | ⏳ after a sponsor is found |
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

Done in the P0 app (see README):

1. Vector-PDF callout parser scored against `manufac synth` labels
   (`manufac bench`, run in CI).
2. Persistence (SQLite in WAL mode + content-addressed object store), with an
   immutable, hash-chained audit table. See ADR-0002.
3. Review UI: drawing viewer with evidence boxes, revision changes, and
   confirmation of ambiguous matches. See ADR-0002.
4. Ballooned PDF, CSV, XLSX and JSON export (generic layout).

Next:

1. Measure E1/E3 on real, customer-authorized drawings (with a data agreement
   recorded in `registry/assets.toml`). Synthetic scores are not evidence.
2. OCR fallback for scanned drawings, with every OCR value marked for review.
3. Sandboxed OCCT STEP worker: units, B-Rep face adjacency graph, basic shape
   quantities.
4. Customer FAI template mapping (e.g. AS9102 forms 1–3 layout) for XLSX export.
5. ISO 286 fit tables so `H7`/`g6` limits can be proposed (still reviewed).
6. `fff.v1` adapter skeleton: DOE design generator and logging schema for the
   lab protocol (stages B–D).

## Open questions carried from the spec

Lab site and ventilation; printer and instrument choice; licenses for downloaded
data and weights; advisor availability; whether the inspection workflow is
painful enough to pay for; whether customers will authorize their data; and
whether vendor integration terms allow the planned use.
