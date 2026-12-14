# manufac_ai — TLA Manufacturing Intelligence

An engineering-evidence engine for manufacturing. It ingests drawings and CAD,
structures their requirements into a vendor-neutral **Manufacturing
Intermediate Representation (MIR)**, detects revision changes and drafts
evidence-linked inspection records. It is **advisory only**: a qualified engineer
approves every decision, the software never accepts parts, and it never writes
to machines.

See [docs/PROJECT_UNDERSTANDING.md](docs/PROJECT_UNDERSTANDING.md) for scope,
rules and roadmap.

## What's here (v0.1)

| Component | Path | Spec ref |
|---|---|---|
| MIR v0.1 models + JSON Schema | `src/manufac_ai/mir/`, `schemas/mir-v0.1.0.json` | §04 |
| Exact Decimal unit handling | `src/manufac_ai/units.py` | FR01, FR05 |
| Job lifecycle with approval invalidation | `src/manufac_ai/lifecycle.py` | §04 |
| Revision diff with ambiguity detection | `src/manufac_ai/revision.py` | FR03 |
| Adapter contract + `inspect.v1` | `src/manufac_ai/adapters/` | §03, FR04–FR05 |
| REST API (tenant-scoped, idempotent, ETag) | `src/manufac_ai/api/app.py` | §04, E7 |
| Data/license register + CI gate | `registry/assets.toml`, `src/manufac_ai/registry/` | §08–§09 |
| Synthetic labelled drawing generator | `src/manufac_ai/synthetic/` | §05 |

## Quick start

```bash
pip install -e ".[dev]"
```

```bash
pytest
```

```bash
manufac synth --count 100 --out out/synthetic
```

```bash
manufac license-gate
```

```bash
uvicorn manufac_ai.api.app:app --reload
```

`manufac synth` writes vector PDFs plus `.labels.json` ground truth (MIR
requirements with exact text bounding boxes) for revisions A and B. Revision B
contains one labelled edit, which you can use to test FR03.

## License

**Source-available, noncommercial.** Licensed under the
[PolyForm Noncommercial License 1.0.0](LICENSE.md). Personal, research,
educational, charitable and government use is permitted. **Commercial use
requires a separate license from TLA.** See [NOTICE](NOTICE) and
[ADR-0001](docs/adr/0001-noncommercial-license.md). Contributions are accepted
only under the terms in [CONTRIBUTING.md](CONTRIBUTING.md).

Third-party components keep their own licenses; see
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
