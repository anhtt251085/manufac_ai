"""Export MIR as a versioned JSON Schema (committed at ``schemas/mir-v<version>.json``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from manufac_ai.mir.models import MIR_VERSION, MIRDocument

SCHEMA_ID = f"https://github.com/anhtt251085/manufac_ai/schemas/mir-v{MIR_VERSION}.json"


def mir_json_schema() -> dict[str, Any]:
    schema = MIRDocument.model_json_schema(mode="serialization")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", "$id": SCHEMA_ID,
            "title": f"TLA Manufacturing IR v{MIR_VERSION}", **schema}


def schema_path(root: Path) -> Path:
    return root / "schemas" / f"mir-v{MIR_VERSION}.json"


def render_schema() -> str:
    return json.dumps(mir_json_schema(), indent=2, sort_keys=True) + "\n"
