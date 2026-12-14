"""Local-first persistence: SQLite metadata + content-addressed file store.

* One SQLite file plus an ``objects/`` directory per installation; suitable for a
  single site and replaceable by PostgreSQL + object storage behind the same API.
* Every row carries ``tenant_id``; every query filters by it.
* The audit log is append-only (triggers reject UPDATE/DELETE) and hash-chained,
  so tampering with history is detectable (``verify_audit``).
* Jobs carry a ``version`` for optimistic concurrency (``If-Match``).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from manufac_ai.lifecycle import JobState
from manufac_ai.mir.models import Requirement

SCHEMA_VERSION = 2

_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL, role TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL, disabled INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS documents (
  tenant_id TEXT NOT NULL, sha256 TEXT NOT NULL, filename TEXT NOT NULL, size INTEGER NOT NULL,
  page_count INTEGER NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY (tenant_id, sha256));
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, part_id TEXT NOT NULL, title TEXT NOT NULL,
  state TEXT NOT NULL, version INTEGER NOT NULL, pinned TEXT NOT NULL DEFAULT '{}',
  current_revision TEXT, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_tenant ON jobs (tenant_id, updated_at);
CREATE TABLE IF NOT EXISTS revisions (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES jobs(id),
  label TEXT NOT NULL, document_sha256 TEXT NOT NULL, units TEXT NOT NULL,
  parser_version TEXT NOT NULL, summary TEXT NOT NULL, previous TEXT,
  created_by TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE (job_id, label));
CREATE TABLE IF NOT EXISTS requirements (
  revision_id TEXT NOT NULL REFERENCES revisions(id), id TEXT NOT NULL,
  balloon INTEGER, data TEXT NOT NULL, original TEXT NOT NULL, flags TEXT NOT NULL,
  updated_by TEXT, updated_at TEXT, PRIMARY KEY (revision_id, id));
CREATE TABLE IF NOT EXISTS changes (
  revision_id TEXT NOT NULL REFERENCES revisions(id), seq INTEGER NOT NULL,
  kind TEXT NOT NULL, old_id TEXT, new_id TEXT, fields TEXT NOT NULL, candidates TEXT NOT NULL,
  resolved_by TEXT, PRIMARY KEY (revision_id, seq));
CREATE TABLE IF NOT EXISTS reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, job_id TEXT NOT NULL,
  revision_id TEXT NOT NULL, data TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS runs (
  id TEXT NOT NULL, tenant_id TEXT NOT NULL, job_id TEXT NOT NULL, revision_id TEXT NOT NULL,
  comparisons TEXT NOT NULL DEFAULT '[]', created_by TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (tenant_id, id));
CREATE TABLE IF NOT EXISTS idempotency (
  tenant_id TEXT NOT NULL, key TEXT NOT NULL, result TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (tenant_id, key));
CREATE TABLE IF NOT EXISTS audit (
  seq INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT NOT NULL, tenant_id TEXT NOT NULL,
  user_id TEXT, action TEXT NOT NULL, entity TEXT NOT NULL, detail TEXT NOT NULL,
  prev_hash TEXT NOT NULL, hash TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS audit_entity ON audit (tenant_id, entity);
CREATE TABLE IF NOT EXISTS audit_detail (seq INTEGER PRIMARY KEY, detail TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS templates (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, name TEXT NOT NULL, mapping TEXT NOT NULL,
  sha256 TEXT, created_by TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS files (
  tenant_id TEXT NOT NULL, sha256 TEXT NOT NULL, kind TEXT NOT NULL, filename TEXT NOT NULL,
  size INTEGER NOT NULL, analysis TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (tenant_id, sha256));
CREATE TABLE IF NOT EXISTS job_files (
  job_id TEXT NOT NULL REFERENCES jobs(id), tenant_id TEXT NOT NULL, sha256 TEXT NOT NULL,
  kind TEXT NOT NULL, added_by TEXT NOT NULL, added_at TEXT NOT NULL,
  PRIMARY KEY (job_id, sha256));
CREATE TABLE IF NOT EXISTS capabilities (
  tenant_id TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL,
  state TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (tenant_id, id, version));
CREATE TABLE IF NOT EXISTS plans (
  id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, job_id TEXT NOT NULL REFERENCES jobs(id),
  process TEXT NOT NULL, plan_revision INTEGER NOT NULL, data TEXT NOT NULL,
  detail TEXT NOT NULL, state TEXT NOT NULL, pinned TEXT NOT NULL DEFAULT '{}',
  version INTEGER NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS plans_job ON plans (tenant_id, job_id);
CREATE TABLE IF NOT EXISTS plan_reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT, tenant_id TEXT NOT NULL, plan_id TEXT NOT NULL,
  data TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outcomes (
  tenant_id TEXT NOT NULL, id TEXT NOT NULL, job_id TEXT, plan_id TEXT, kind TEXT NOT NULL,
  data TEXT NOT NULL, created_by TEXT NOT NULL, created_at TEXT NOT NULL,
  PRIMARY KEY (tenant_id, id));
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit
  BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


class Role(StrEnum):
    VIEWER = "viewer"  # read only
    ESTIMATOR = "estimator"  # upload, edit requirements
    REVIEWER = "reviewer"  # + confirm requirements, approve, export
    ADMIN = "admin"  # + manage users

    @property
    def rank(self) -> int:
        return list(Role).index(self)

    def allows(self, needed: Role) -> bool:
        return self.rank >= needed.rank


class ConflictError(RuntimeError):
    """Optimistic-concurrency or uniqueness conflict."""


class NotFound(LookupError):
    pass


@dataclass(frozen=True)
class User:
    id: str
    tenant_id: str
    name: str
    role: Role


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      default=str)


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "objects").mkdir(exist_ok=True)
        self.db_path = self.root / "manufac.sqlite3"
        self._lock = threading.RLock()
        c = self._connect()
        try:  # executescript manages its own transaction
            c.executescript(_DDL)
            self._migrate(c)
        finally:
            c.close()

    @staticmethod
    def _migrate(c: sqlite3.Connection) -> None:
        """Additive, idempotent migrations to SCHEMA_VERSION."""
        def cols(table: str) -> set[str]:
            return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}

        if "instrument" not in cols("requirements"):
            c.execute("ALTER TABLE requirements ADD COLUMN instrument TEXT")
        if "fmt" not in cols("audit"):
            # fmt 1: detail hashed inline (v1 rows). fmt 2: the chain hashes the
            # detail's SHA-256, and the detail lives in audit_detail, so it can be
            # redacted for a deletion request without breaking the chain.
            c.execute("ALTER TABLE audit ADD COLUMN fmt INTEGER NOT NULL DEFAULT 1")
            c.execute("ALTER TABLE audit ADD COLUMN detail_sha TEXT")
        c.execute("INSERT INTO meta VALUES ('schema_version', ?) ON CONFLICT (key) "
                  "DO UPDATE SET value = excluded.value", (str(SCHEMA_VERSION),))

    # ------------------------------------------------------------ plumbing
    def _connect(self) -> sqlite3.Connection:
        c = sqlite3.connect(self.db_path, isolation_level=None, check_same_thread=False)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA foreign_keys = ON")
        c.execute("PRAGMA journal_mode = WAL")
        c.execute("PRAGMA busy_timeout = 5000")
        return c

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Serialised write transaction (single-site deployment)."""
        with self._lock:
            c = self._connect()
            try:
                c.execute("BEGIN IMMEDIATE")
                yield c
                c.execute("COMMIT")
            except BaseException:
                c.execute("ROLLBACK")
                raise
            finally:
                c.close()

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        c = self._connect()
        try:
            yield c
        finally:
            c.close()

    # ---------------------------------------------------------------- audit
    def audit(self, c: sqlite3.Connection, tenant: str, user: str | None, action: str,
              entity: str, **detail: Any) -> None:
        row = c.execute("SELECT hash FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
        prev = row["hash"] if row else "0" * 64
        at = now()
        detail_json = _canon(detail)
        detail_sha = hashlib.sha256(detail_json.encode()).hexdigest()
        body = _canon({"at": at, "tenant": tenant, "user": user, "action": action,
                       "entity": entity, "detail_sha": detail_sha})
        h = hashlib.sha256((prev + body).encode()).hexdigest()
        cur = c.execute("INSERT INTO audit (at, tenant_id, user_id, action, entity, detail, "
                        "prev_hash, hash, fmt, detail_sha) VALUES (?,?,?,?,?,?,?,?,2,?)",
                        (at, tenant, user, action, entity, "{}", prev, h, detail_sha))
        c.execute("INSERT INTO audit_detail VALUES (?,?)", (cur.lastrowid, detail_json))

    def audit_log(self, tenant: str, entity_prefix: str | None = None) -> list[dict[str, Any]]:
        with self.read() as c:
            q = ("SELECT a.*, d.detail AS detail2 FROM audit a LEFT JOIN audit_detail d "
                 "ON d.seq = a.seq WHERE a.tenant_id = ?")
            args: list[Any] = [tenant]
            if entity_prefix:
                q += " AND a.entity LIKE ?"
                args.append(entity_prefix + "%")
            rows = c.execute(q + " ORDER BY a.seq", args).fetchall()
        out = []
        for r in rows:
            d = {k: r[k] for k in r.keys() if k != "detail2"}  # noqa: SIM118
            if r["fmt"] == 2:
                d["detail"] = json.loads(r["detail2"]) if r["detail2"] else {"redacted": True}
            else:
                d["detail"] = json.loads(r["detail"])
            out.append(d)
        return out

    def verify_audit(self) -> bool:
        """Check the hash chain. Redacted details do not break it (their hash is kept);
        a detail that is present must still match its hash."""
        prev = "0" * 64
        with self.read() as c:
            for r in c.execute("SELECT a.*, d.detail AS detail2 FROM audit a LEFT JOIN "
                               "audit_detail d ON d.seq = a.seq ORDER BY a.seq"):
                head = {"at": r["at"], "tenant": r["tenant_id"], "user": r["user_id"],
                        "action": r["action"], "entity": r["entity"]}
                if r["fmt"] == 2:
                    if r["detail2"] is not None and hashlib.sha256(
                            r["detail2"].encode()).hexdigest() != r["detail_sha"]:
                        return False
                    body = _canon({**head, "detail_sha": r["detail_sha"]})
                else:
                    body = _canon({**head, "detail": json.loads(r["detail"])})
                if r["prev_hash"] != prev or \
                        hashlib.sha256((prev + body).encode()).hexdigest() != r["hash"]:
                    return False
                prev = r["hash"]
        return True

    # ---------------------------------------------------------------- users
    def add_user(self, tenant: str, name: str, role: Role) -> tuple[User, str]:
        token = "mfa_" + secrets.token_urlsafe(32)
        user = User("u_" + secrets.token_hex(6), tenant, name, role)
        with self.tx() as c:
            c.execute("INSERT INTO users VALUES (?,?,?,?,?,?,0)",
                      (user.id, tenant, name, role.value, _hash_token(token), now()))
            self.audit(c, tenant, None, "user.add", f"user:{user.id}", name=name, role=role)
        return user, token

    def authenticate(self, token: str) -> User | None:
        with self.read() as c:
            r = c.execute("SELECT * FROM users WHERE token_hash = ? AND disabled = 0",
                          (_hash_token(token),)).fetchone()
        return None if r is None else User(r["id"], r["tenant_id"], r["name"], Role(r["role"]))

    def list_users(self, tenant: str) -> list[dict[str, Any]]:
        with self.read() as c:
            return [dict(id=r["id"], name=r["name"], role=r["role"], disabled=bool(r["disabled"]))
                    for r in c.execute("SELECT * FROM users WHERE tenant_id=? ORDER BY created_at",
                                       (tenant,))]

    # ------------------------------------------------------------ documents
    def object_path(self, tenant: str, sha: str, suffix: str = ".pdf") -> Path:
        safe_tenant = hashlib.sha256(tenant.encode()).hexdigest()[:16]
        return self.root / "objects" / safe_tenant / sha[:2] / f"{sha}{suffix}"

    def put_document(self, c: sqlite3.Connection, tenant: str, sha: str, data: bytes,
                     filename: str, page_count: int) -> None:
        path = self.object_path(tenant, sha)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        c.execute("INSERT OR IGNORE INTO documents VALUES (?,?,?,?,?,?)",
                  (tenant, sha, filename[:200], len(data), page_count, now()))

    def get_document(self, tenant: str, sha: str) -> tuple[dict[str, Any], bytes]:
        with self.read() as c:
            r = c.execute("SELECT * FROM documents WHERE tenant_id=? AND sha256=?",
                          (tenant, sha)).fetchone()
        if r is None:
            raise NotFound("document")
        return dict(r), self.object_path(tenant, sha).read_bytes()

    def put_object(self, tenant: str, sha: str, data: bytes, suffix: str) -> None:
        path = self.object_path(tenant, sha, suffix)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(path.suffix + ".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)

    def get_object(self, tenant: str, sha: str, suffix: str) -> bytes:
        path = self.object_path(tenant, sha, suffix)
        if not path.exists():
            raise NotFound("object")
        return path.read_bytes()

    def cached_object(self, tenant: str, sha: str, suffix: str) -> Path:
        return self.object_path(tenant, sha, suffix)

    # ----------------------------------------------------------------- jobs
    def job(self, tenant: str, job_id: str, c: sqlite3.Connection | None = None) -> dict[str, Any]:
        if c is None:
            with self.read() as rc:
                return self.job(tenant, job_id, rc)
        r = c.execute("SELECT * FROM jobs WHERE id=? AND tenant_id=?", (job_id, tenant)).fetchone()
        if r is None:
            raise NotFound("job")
        d = dict(r)
        d["pinned"] = json.loads(d["pinned"])
        return d

    def list_jobs(self, tenant: str) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(
                "SELECT j.*, r.label AS revision_label FROM jobs j LEFT JOIN revisions r "
                "ON r.id = j.current_revision WHERE j.tenant_id=? ORDER BY j.updated_at DESC",
                (tenant,)).fetchall()
        return [{**dict(r), "pinned": json.loads(r["pinned"])} for r in rows]

    def bump(self, c: sqlite3.Connection, tenant: str, job_id: str, expected: int | None,
             **fields: Any) -> int:
        """Update job fields and increment version; enforces If-Match when given."""
        job = self.job(tenant, job_id, c)
        if expected is not None and job["version"] != expected:
            raise ConflictError(f"job changed (version {job['version']}, you had {expected})")
        sets = ", ".join(f"{k} = ?" for k in fields)
        vals = [json.dumps(v) if k == "pinned" else (v.value if isinstance(v, JobState) else v)
                for k, v in fields.items()]
        c.execute(f"UPDATE jobs SET {sets + ', ' if sets else ''}version = version + 1, "
                  "updated_at = ? WHERE id = ? AND tenant_id = ? AND version = ?",
                  (*vals, now(), job_id, tenant, job["version"]))
        return job["version"] + 1

    # ------------------------------------------------------------ revisions
    def revision(self, tenant: str, rev_id: str,
                 c: sqlite3.Connection | None = None) -> dict[str, Any]:
        if c is None:
            with self.read() as rc:
                return self.revision(tenant, rev_id, rc)
        r = c.execute("SELECT * FROM revisions WHERE id=? AND tenant_id=?",
                      (rev_id, tenant)).fetchone()
        if r is None:
            raise NotFound("revision")
        return {**dict(r), "summary": json.loads(r["summary"])}

    def revisions(self, tenant: str, job_id: str) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute("SELECT * FROM revisions WHERE job_id=? AND tenant_id=? "
                             "ORDER BY created_at, rowid", (job_id, tenant)).fetchall()
        return [{**dict(r), "summary": json.loads(r["summary"])} for r in rows]

    def requirements(self, rev_id: str,
                     c: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
        if c is None:
            with self.read() as rc:
                return self.requirements(rev_id, rc)
        rows = c.execute("SELECT * FROM requirements WHERE revision_id=? "
                         "ORDER BY balloon IS NULL, balloon, rowid", (rev_id,)).fetchall()
        return [{"requirement": Requirement.model_validate_json(r["data"]),
                 "original": json.loads(r["original"]), "balloon": r["balloon"],
                 "flags": json.loads(r["flags"]), "updated_by": r["updated_by"],
                 "updated_at": r["updated_at"], "instrument": r["instrument"]} for r in rows]

    def set_instrument(self, c: sqlite3.Connection, rev_id: str, req_id: str,
                       instrument: str | None) -> None:
        c.execute("UPDATE requirements SET instrument=? WHERE revision_id=? AND id=?",
                  (instrument, rev_id, req_id))

    def put_requirement(self, c: sqlite3.Connection, rev_id: str, req: Requirement,
                        balloon: int | None, flags: tuple[str, ...] | list[str],
                        user: str | None) -> None:
        data = req.model_dump_json()
        c.execute("INSERT INTO requirements (revision_id, id, balloon, data, original, flags, "
                  "updated_by, updated_at) VALUES (?,?,?,?,?,?,?,?) "
                  "ON CONFLICT (revision_id, id) DO UPDATE SET balloon=excluded.balloon, "
                  "data=excluded.data, flags=excluded.flags, updated_by=excluded.updated_by, "
                  "updated_at=excluded.updated_at",
                  (rev_id, req.id, balloon, data, data, json.dumps(list(flags)), user, now()))

    def changes(self, rev_id: str, c: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
        if c is None:
            with self.read() as rc:
                return self.changes(rev_id, rc)
        return [{**dict(r), "fields": json.loads(r["fields"]),
                 "candidates": json.loads(r["candidates"])}
                for r in c.execute("SELECT * FROM changes WHERE revision_id=? ORDER BY seq",
                                   (rev_id,))]

    # ---------------------------------------------------------- idempotency
    def idempotent(self, tenant: str, key: str | None) -> dict[str, Any] | None:
        if not key:
            return None
        with self.read() as c:
            r = c.execute("SELECT result FROM idempotency WHERE tenant_id=? AND key=?",
                          (tenant, key)).fetchone()
        return None if r is None else json.loads(r["result"])

    def remember(self, c: sqlite3.Connection, tenant: str, key: str | None,
                 result: dict[str, Any]) -> None:
        if key:
            c.execute("INSERT OR IGNORE INTO idempotency VALUES (?,?,?,?)",
                      (tenant, key[:200], json.dumps(result), now()))
