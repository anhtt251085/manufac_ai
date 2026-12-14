"""Isolated worker for untrusted CAD/mesh files (spec E7: "no network calls from CAD
worker", malicious-file limits).

Each job runs in a fresh ``spawn`` process that, before touching the file:

1. drops into a new, empty network namespace when the OS allows it (Linux,
   unprivileged user namespaces or root), so no interface but a down loopback exists;
2. replaces Python's socket constructors with functions that raise, whatever (1) did;
3. sets CPU-time and address-space limits.

The parent enforces a wall-clock timeout and kills the worker on expiry.
"""

from __future__ import annotations

import multiprocessing as mp
import os
import queue
import time
from collections.abc import Callable
from typing import Any

DEFAULT_TIMEOUT_S = 120.0
DEFAULT_MEM_MB = 4096
DEFAULT_CPU_S = 180


class GeometryError(ValueError):
    """The file is rejected or could not be analysed; the message is safe to show."""


class NetworkBlocked(OSError):
    pass


def _block_network() -> str:
    mode = "python-guard"
    try:
        if hasattr(os, "unshare") and hasattr(os, "CLONE_NEWNET"):
            try:
                os.unshare(os.CLONE_NEWNET)
                mode = "netns+python-guard"
            except PermissionError:
                os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNET)
                mode = "userns+netns+python-guard"
    except OSError:
        pass

    import socket

    def _refuse(*_a: Any, **_k: Any) -> Any:
        raise NetworkBlocked("network access is disabled in the geometry worker")

    socket.socket = _refuse  # type: ignore[assignment,misc]
    socket.create_connection = _refuse  # type: ignore[assignment]
    socket.getaddrinfo = _refuse  # type: ignore[assignment]
    socket.socketpair = _refuse  # type: ignore[assignment]
    return mode


def _limits(mem_mb: int, cpu_s: int) -> None:
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        cap = mem_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
    except (ImportError, ValueError, OSError):
        pass


def _entry(target: Callable[..., Any], args: tuple[Any, ...], mem_mb: int, cpu_s: int,
           out: Any) -> None:
    try:
        mode = _block_network()
        _limits(mem_mb, cpu_s)
        out.put(("ok", (target(*args), mode)))
    except GeometryError as exc:
        out.put(("error", str(exc)))
    except MemoryError:
        out.put(("error", "the file needs more memory than the worker allows"))
    except NetworkBlocked as exc:
        out.put(("error", str(exc)))
    except Exception as exc:  # never crash the parent; never echo file content
        out.put(("error", f"could not analyse file: {type(exc).__name__}"))


def run_isolated(target: Callable[..., Any], *args: Any, timeout: float = DEFAULT_TIMEOUT_S,
                 mem_mb: int = DEFAULT_MEM_MB, cpu_s: int = DEFAULT_CPU_S) -> Any:
    """Run ``target(*args)`` in the sandbox; returns its result.

    ``target`` must be a module-level function (spawn pickles it by name). The
    result's ``_sandbox`` key (if the result is a dict) records the isolation mode.
    """
    ctx = mp.get_context("spawn")
    q = ctx.Queue()
    proc = ctx.Process(target=_entry, args=(target, args, mem_mb, cpu_s, q), daemon=True)
    proc.start()
    deadline = time.monotonic() + timeout
    try:
        while True:
            try:
                status, payload = q.get(timeout=0.2)
                break
            except queue.Empty:
                if not proc.is_alive() and q.empty():
                    raise GeometryError("geometry worker stopped (limit exceeded?)") from None
                if time.monotonic() > deadline:
                    raise GeometryError("geometry analysis timed out") from None
    finally:
        proc.join(timeout=2)
        if proc.is_alive():
            proc.kill()
    if status != "ok":
        raise GeometryError(payload)
    result, mode = payload
    if isinstance(result, dict):
        result["_sandbox"] = mode
    return result


def try_network(host: str = "example.com", port: int = 80) -> str:
    """Test helper: attempts a connection from inside the worker."""
    import socket

    socket.create_connection((host, port), timeout=2)
    return "connected"
