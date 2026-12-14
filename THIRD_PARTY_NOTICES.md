# Third-party notices

The PolyForm Noncommercial license in this repository covers only TLA's original
work. The components below are used under their own licenses and are **not**
relicensed.

## Runtime / development dependencies (not vendored)

| Package | License | Use |
|---|---|---|
| pydantic | MIT | MIR models and validation |
| FastAPI | MIT | HTTP API (`app` extra) |
| Starlette (via FastAPI) | BSD-3-Clause | HTTP toolkit |
| uvicorn | BSD-3-Clause | ASGI server for `manufac serve` |
| python-multipart | Apache-2.0 | File uploads |
| pdfplumber | MIT | PDF character extraction |
| pdfminer.six (via pdfplumber) | MIT | PDF parsing |
| pypdfium2 | Apache-2.0 or BSD-3-Clause; bundles PDFium (BSD-3-Clause and others) | Page rendering to PNG |
| pypdf | BSD-3-Clause | Merging balloon overlays into PDFs |
| reportlab (open-source edition) | BSD-3-Clause | Balloon overlays, synthetic PDFs |
| openpyxl | MIT | XLSX export |
| Pillow (via pdfplumber/pypdfium2) | MIT-CMU (HPND) | Images |
| cadquery-ocp | Apache-2.0 (bindings); bundles Open CASCADE Technology, LGPL-2.1 with the OCCT exception 1.0 | STEP reading and B-rep analysis (`geometry` extra) |
| VTK (via cadquery-ocp) | BSD-3-Clause | Dependency of the OCCT bindings |
| ezdxf | MIT | DXF reading (`geometry` extra) |
| numpy | BSD-3-Clause | Mesh analysis, surrogate models |
| pytesseract | Apache-2.0 | OCR wrapper (`ocr` extra) |
| Tesseract OCR + eng/vie traineddata (system package) | Apache-2.0 | OCR fallback for image-only pages |
| httpx | BSD-3-Clause | API test client |
| jsonschema | MIT | Schema validation in tests |
| pytest | MIT | Tests |
| ruff | MIT | Lint |

Open CASCADE Technology is used as a dynamically linked library inside the
sandboxed geometry worker and is not modified. Under the LGPL, users may replace
it with another build of OCCT (for example by installing a different
`cadquery-ocp` wheel); its source is available from Open Cascade.

No third-party code, fonts or images are vendored into this repository. The web
UI is plain HTML, CSS and JavaScript written for this project, with no external
scripts or CDN assets.

## Planned / referenced components

The status, permitted purposes and restrictions of datasets, model weights and
tools (OCCT, slicers, research datasets) are tracked in
[`registry/assets.toml`](registry/assets.toml) and checked in CI by
`manufac license-gate`.
