"""Process adapters: inspect.v1 (P0); fff.v1, laser2d.v1, cnc3.v1 planned."""

from manufac_ai.adapters.base import Abstention, ProcessAdapter, Scope
from manufac_ai.adapters.inspect_v1 import InspectAdapter

REGISTRY: dict[str, type[ProcessAdapter]] = {InspectAdapter.manifest.key: InspectAdapter}

__all__ = ["REGISTRY", "Abstention", "InspectAdapter", "ProcessAdapter", "Scope"]
