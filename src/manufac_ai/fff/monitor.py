"""Read-only printer monitoring (spec §06 Monitoring R&D).

Polls a Moonraker server with HTTP GET on an allowlist of read endpoints, logs
temperatures and progress, and raises *warnings only*. There is deliberately no
code path that sends commands: no pause, cancel, G-code or setting change.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

READ_PATHS = ("/printer/info", "/server/info", "/printer/objects/query")
QUERY = "print_stats&extruder&heater_bed&display_status&virtual_sdcard"


class NotAllowed(PermissionError):
    pass


@dataclass(frozen=True)
class MoonrakerReadOnly:
    base_url: str
    timeout_s: float = 5.0

    def _get(self, path: str, query: str = "") -> dict[str, Any]:
        if path not in READ_PATHS:
            raise NotAllowed(f"{path} is not a read-only endpoint")
        u = urllib.parse.urlsplit(self.base_url)
        if u.scheme not in ("http", "https"):
            raise NotAllowed("base_url must be http(s)")
        url = urllib.parse.urlunsplit((u.scheme, u.netloc, path, query, ""))
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:  # noqa: S310
            return json.loads(resp.read(1_000_000))

    def sample(self) -> dict[str, Any]:
        data = self._get("/printer/objects/query", QUERY)["result"]["status"]
        ps, ex, bed = data.get("print_stats", {}), data.get("extruder", {}), data.get(
            "heater_bed", {})
        return {"state": ps.get("state"), "print_duration_s": ps.get("print_duration"),
                "filament_mm": ps.get("filament_used"),
                "progress": data.get("display_status", {}).get("progress"),
                "extruder_c": ex.get("temperature"), "extruder_target_c": ex.get("target"),
                "bed_c": bed.get("temperature"), "bed_target_c": bed.get("target")}


def detect_anomalies(samples: list[dict[str, Any]], *, temp_tol_c: float = 8.0,
                     min_consecutive: int = 3, stall_samples: int = 10) -> list[dict[str, Any]]:
    """Warnings for sustained temperature deviation or stalled progress. Warnings
    only; the operator decides what to do."""
    out: list[dict[str, Any]] = []
    for heater in ("extruder", "bed"):
        run = 0
        for i, s in enumerate(samples):
            t, tgt = s.get(f"{heater}_c"), s.get(f"{heater}_target_c")
            if s.get("state") == "printing" and t is not None and tgt and \
                    abs(t - tgt) > temp_tol_c:
                run += 1
                if run == min_consecutive:
                    out.append({"code": f"{heater}_temperature", "sample": i,
                                "message": f"{heater} {t:.0f} °C vs target {tgt:.0f} °C for "
                                           f"{run} samples", "action": "warning only"})
            else:
                run = 0
    still = 0
    for i in range(1, len(samples)):
        a, b = samples[i - 1], samples[i]
        if b.get("state") == "printing" and b.get("progress") == a.get("progress") and \
                (b.get("print_duration_s") or 0) > (a.get("print_duration_s") or 0):
            still += 1
            if still == stall_samples:
                out.append({"code": "progress_stalled", "sample": i,
                            "message": f"progress unchanged for {still} samples",
                            "action": "warning only"})
        else:
            still = 0
    return out
