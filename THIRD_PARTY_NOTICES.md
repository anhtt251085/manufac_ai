# Third-party notices

The PolyForm Noncommercial license in this repository covers only TLA's original
work. The components below are used under their own licenses and are **not**
relicensed.

## Runtime / development dependencies (not vendored)

| Package | License | Use |
|---|---|---|
| pydantic | MIT | MIR models and validation |
| FastAPI | MIT | HTTP API (`api` extra) |
| httpx | BSD-3-Clause | API test client |
| reportlab (open-source edition) | BSD-3-Clause | Synthetic PDF rendering (`synthetic` extra) |
| pdfplumber | MIT | Test-time PDF text verification |
| jsonschema | MIT | Schema validation in tests |
| pytest | MIT | Tests |
| ruff | MIT | Lint |

## Planned / referenced components

The status, permitted purposes and restrictions of datasets, model weights and
tools (OCCT, slicers, research datasets) are tracked in
[`registry/assets.toml`](registry/assets.toml) and checked in CI by
`manufac license-gate`.
