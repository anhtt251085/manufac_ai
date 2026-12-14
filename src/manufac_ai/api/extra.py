"""Routes beyond Core + Inspect: geometry, capabilities, plans, outcomes, ops.

Registered by :func:`manufac_ai.api.app.create_app`.
"""

from typing import Any

from fastapi import FastAPI

from manufac_ai.store import Store


def register(app: FastAPI, store: Store, U: Any, IfMatch: Any) -> None:  # noqa: N803
    return None
