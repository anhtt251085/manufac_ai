"""Operations: backup, restore and deletion requests.

* Backups use SQLite's online backup API (consistent while the server runs) and
  copy the content-addressed object store. A manifest lists every file's SHA-256
  so a restore can be verified before it is used.
* Deleting a job removes its rows and any objects no other job uses, and redacts
  the job's audit details. The audit chain itself is append-only and stays
  verifiable, because each entry hashes its detail's SHA-256, not the detail.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

from manufac_ai.store import NotFound, Role, Store, User, now

MANIFEST = "manifest.json"


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def backup(store: Store, dest: Path) -> dict[str, Any]:
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise FileExistsError(f"{dest} is not empty")
    dest.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(store.db_path)
    dst = sqlite3.connect(dest / store.db_path.name)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    files: dict[str, str] = {store.db_path.name: _sha(dest / store.db_path.name)}
    objects = store.root / "objects"
    for p in sorted(objects.rglob("*")):
        if p.is_file() and not p.name.endswith(".tmp"):
            rel = p.relative_to(store.root)
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, dest / rel)
            files[rel.as_posix()] = _sha(dest / rel)
    manifest = {"created_at": now(), "files": files}
    (dest / MANIFEST).write_text(json.dumps(manifest, indent=1))
    return {"files": len(files), "dest": str(dest)}


def verify_backup(src: Path) -> list[str]:
    src = Path(src)
    manifest = json.loads((src / MANIFEST).read_text())
    bad = []
    for rel, sha in manifest["files"].items():
        p = src / rel
        if not p.is_file() or _sha(p) != sha:
            bad.append(rel)
    return bad


def restore(src: Path, root: Path) -> dict[str, Any]:
    """Restore a verified backup into an empty data directory."""
    src, root = Path(src), Path(root)
    if bad := verify_backup(src):
        raise ValueError("backup is damaged: " + ", ".join(bad[:5]))
    if root.exists() and any(root.iterdir()):
        raise FileExistsError(f"{root} is not empty")
    manifest = json.loads((src / MANIFEST).read_text())
    for rel in manifest["files"]:
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src / rel, root / rel)
    store = Store(root)
    if not store.verify_audit():
        raise ValueError("restored audit chain does not verify")
    return {"files": len(manifest["files"]), "root": str(root)}


# ---------------------------------------------------------------- deletion
_JOB_TABLES_BY_REVISION = ("requirements", "changes")


def _delete_job_rows(c: sqlite3.Connection, tenant: str, job_id: str) -> dict[str, Any]:
    revs = [r["id"] for r in c.execute("SELECT id FROM revisions WHERE tenant_id=? AND job_id=?",
                                       (tenant, job_id))]
    docs = {r["document_sha256"] for r in c.execute(
        "SELECT document_sha256 FROM revisions WHERE tenant_id=? AND job_id=?", (tenant, job_id))}
    files = {(r["sha256"], r["kind"]) for r in c.execute(
        "SELECT sha256, kind FROM job_files WHERE tenant_id=? AND job_id=?", (tenant, job_id))}
    plans = [r["id"] for r in c.execute("SELECT id FROM plans WHERE tenant_id=? AND job_id=?",
                                        (tenant, job_id))]
    for pid in plans:
        c.execute("DELETE FROM plan_reviews WHERE tenant_id=? AND plan_id=?", (tenant, pid))
    c.execute("DELETE FROM plans WHERE tenant_id=? AND job_id=?", (tenant, job_id))
    c.execute("DELETE FROM outcomes WHERE tenant_id=? AND job_id=?", (tenant, job_id))
    for rid in revs:
        for t in _JOB_TABLES_BY_REVISION:
            c.execute(f"DELETE FROM {t} WHERE revision_id=?", (rid,))  # noqa: S608
    for t in ("reviews", "runs"):
        c.execute(f"DELETE FROM {t} WHERE tenant_id=? AND job_id=?", (tenant, job_id))  # noqa: S608
    c.execute("UPDATE jobs SET current_revision=NULL WHERE id=?", (job_id,))
    c.execute("DELETE FROM revisions WHERE tenant_id=? AND job_id=?", (tenant, job_id))
    c.execute("DELETE FROM job_files WHERE tenant_id=? AND job_id=?", (tenant, job_id))
    c.execute("DELETE FROM jobs WHERE tenant_id=? AND id=?", (tenant, job_id))
    orphan_docs = [d for d in docs if c.execute(
        "SELECT 1 FROM revisions WHERE tenant_id=? AND document_sha256=?", (tenant, d)
    ).fetchone() is None]
    for d in orphan_docs:
        c.execute("DELETE FROM documents WHERE tenant_id=? AND sha256=?", (tenant, d))
    orphan_files = [(s, k) for s, k in files if c.execute(
        "SELECT 1 FROM job_files WHERE tenant_id=? AND sha256=?", (tenant, s)).fetchone() is None]
    for s, _ in orphan_files:
        c.execute("DELETE FROM files WHERE tenant_id=? AND sha256=?", (tenant, s))
    # Redact this job's audit details (entries stay, the chain still verifies).
    seqs = [r["seq"] for r in c.execute(
        "SELECT seq FROM audit WHERE tenant_id=? AND (entity=? OR entity LIKE ?) AND fmt=2",
        (tenant, f"job:{job_id}", f"job:{job_id}/%"))]
    for s in seqs:
        c.execute("DELETE FROM audit_detail WHERE seq=?", (s,))
    return {"revisions": len(revs), "plans": len(plans), "documents": orphan_docs,
            "files": orphan_files, "redacted_audit_entries": len(seqs)}


def _remove_objects(store: Store, tenant: str, docs: list[str],
                    files: list[tuple[str, str]]) -> int:
    n = 0
    paths = [store.object_path(tenant, d) for d in docs]
    paths += [store.object_path(tenant, s, f".{k}") for s, k in files]
    for p in paths:
        if p.exists():
            p.unlink()
            n += 1
    for d in docs:  # cached page renders and similar derived files
        for p in store.object_path(tenant, d).parent.glob(f"{d}*"):
            p.unlink()
            n += 1
    return n


def delete_job(store: Store, user: User, job_id: str, *, reason: str) -> dict[str, Any]:
    """Delete a job and everything derived from it (data-owner deletion request)."""
    if not user.role.allows(Role.ADMIN):
        from manufac_ai.service import Forbidden
        raise Forbidden("only an admin can delete a job")
    if not reason.strip():
        from manufac_ai.service import WorkflowError
        raise WorkflowError("a reason is required")
    with store.tx() as c:
        store.job(user.tenant_id, job_id, c)
        out = _delete_job_rows(c, user.tenant_id, job_id)
        store.audit(c, user.tenant_id, user.id, "job.delete", f"deleted:{job_id}",
                    reason=reason, revisions=out["revisions"], plans=out["plans"],
                    redacted=out["redacted_audit_entries"])
    removed = _remove_objects(store, user.tenant_id, out["documents"], out["files"])
    return {"job_id": job_id, "deleted": True, "objects_removed": removed,
            "redacted_audit_entries": out["redacted_audit_entries"]}


def delete_tenant(store: Store, tenant: str, *, reason: str, actor: str = "cli") -> dict[str, Any]:
    """Remove all of a tenant's data (offboarding). Users are disabled, not removed."""
    with store.tx() as c:
        jobs = [r["id"] for r in c.execute("SELECT id FROM jobs WHERE tenant_id=?", (tenant,))]
        if not jobs and c.execute("SELECT 1 FROM users WHERE tenant_id=?",
                                  (tenant,)).fetchone() is None:
            raise NotFound("tenant")
        docs: list[str] = []
        files: list[tuple[str, str]] = []
        for j in jobs:
            out = _delete_job_rows(c, tenant, j)
            docs += out["documents"]
            files += out["files"]
        for t in ("capabilities", "templates", "outcomes", "idempotency", "plan_reviews"):
            c.execute(f"DELETE FROM {t} WHERE tenant_id=?", (tenant,))  # noqa: S608
        for r in c.execute("SELECT sha256, kind FROM files WHERE tenant_id=?", (tenant,)):
            files.append((r["sha256"], r["kind"]))
        c.execute("DELETE FROM files WHERE tenant_id=?", (tenant,))
        for r in c.execute("SELECT sha256 FROM documents WHERE tenant_id=?", (tenant,)):
            docs.append(r["sha256"])
        c.execute("DELETE FROM documents WHERE tenant_id=?", (tenant,))
        seqs = [r["seq"] for r in c.execute(
            "SELECT seq FROM audit WHERE tenant_id=? AND fmt=2", (tenant,))]
        for s in seqs:
            c.execute("DELETE FROM audit_detail WHERE seq=?", (s,))
        c.execute("UPDATE users SET disabled=1 WHERE tenant_id=?", (tenant,))
        store.audit(c, tenant, actor, "tenant.delete", f"tenant:{tenant}", reason=reason,
                    jobs=len(jobs))
    removed = _remove_objects(store, tenant, docs, files)
    tdir = store.object_path(tenant, "00").parent.parent
    if tdir.exists():
        shutil.rmtree(tdir)
    return {"tenant": tenant, "jobs": len(jobs), "objects_removed": removed,
            "redacted_audit_entries": len(seqs)}
