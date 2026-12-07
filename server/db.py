"""SQLite persistence for projects (one video each) and dubbing jobs.

A connection is opened per call: the pipeline runs on worker threads and
event-loop tasks, and sqlite connections must not be shared between them.
"""

from __future__ import annotations

import json
import os
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Iterator, Optional

from server import paths

_PROJECT_COLUMNS = (
    "name",
    "description",
    "source_lang",
    "target_langs",
    "subtitles",
    "output_type",
    "start_time",
    "end_time",
    "source_url",
    "video_filename",
    "video_path",
    "video_size",
    "last_job_id",
    "analysis",
    "dub",
    "spoken_langs",
    "dubbing_model",
    "v1_watermark",
    "tts_model",
    "voice_consent",
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    description    TEXT NOT NULL DEFAULT '',
    source_lang    TEXT NOT NULL DEFAULT 'ml',
    target_langs   TEXT NOT NULL DEFAULT '["en"]',
    subtitles      INTEGER NOT NULL DEFAULT 1,
    output_type    TEXT NOT NULL DEFAULT 'video',
    start_time     REAL,
    end_time       REAL,
    source_url     TEXT,
    video_filename TEXT,
    video_path     TEXT,
    video_size     INTEGER,
    last_job_id    TEXT,
    analysis       TEXT,
    dub            TEXT,
    spoken_langs   TEXT NOT NULL DEFAULT '[]',
    dubbing_model  TEXT NOT NULL DEFAULT 'v2',
    v1_watermark   INTEGER NOT NULL DEFAULT 0,
    tts_model      TEXT NOT NULL DEFAULT 'auto',
    voice_consent  INTEGER NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id         TEXT PRIMARY KEY,
    project_id TEXT REFERENCES projects(id) ON DELETE CASCADE,
    status     TEXT NOT NULL,
    data       TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS jobs_project ON jobs(project_id);
"""

_TERMINAL = ("completed", "failed", "cancelled")


@contextmanager
def _conn() -> Iterator[sqlite3.Connection]:
    os.makedirs(paths.DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(paths.DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init_db() -> None:
    with _conn() as c:
        c.execute("PRAGMA journal_mode = WAL")
        c.executescript(_SCHEMA)
        # Databases created before the analysis column existed.
        cols = {r["name"] for r in c.execute("PRAGMA table_info(projects)")}
        if "analysis" not in cols:
            c.execute("ALTER TABLE projects ADD COLUMN analysis TEXT")
        if "dub" not in cols:
            c.execute("ALTER TABLE projects ADD COLUMN dub TEXT")
        if "dubbing_model" not in cols:
            c.execute("ALTER TABLE projects ADD COLUMN dubbing_model TEXT NOT NULL DEFAULT 'v2'")
        if "tts_model" not in cols:
            c.execute("ALTER TABLE projects ADD COLUMN tts_model TEXT NOT NULL DEFAULT 'auto'")
        if "voice_consent" not in cols:
            c.execute("ALTER TABLE projects ADD COLUMN voice_consent INTEGER NOT NULL DEFAULT 0")
        if "v1_watermark" not in cols:
            c.execute("ALTER TABLE projects ADD COLUMN v1_watermark INTEGER NOT NULL DEFAULT 0")
        if "spoken_langs" not in cols:
            c.execute("ALTER TABLE projects ADD COLUMN spoken_langs TEXT NOT NULL DEFAULT '[]'")


def fail_interrupted_jobs() -> int:
    """Jobs still running when the server stopped will never finish."""
    marks = ",".join("?" for _ in _TERMINAL)
    with _conn() as c:
        rows = c.execute(
            f"SELECT id, data FROM jobs WHERE status NOT IN ({marks})", _TERMINAL
        ).fetchall()
        for row in rows:
            data = json.loads(row["data"])
            data["status"] = "failed"
            data["error"] = "Interrupted by a server restart"
            c.execute(
                "UPDATE jobs SET status='failed', data=?, updated_at=? WHERE id=?",
                (json.dumps(data), _now(), row["id"]),
            )
    return len(rows)


def fail_interrupted_analyses() -> int:
    """A transcription running when the server stopped will never finish."""
    n = 0
    for p in list_projects():
        a = p.get("analysis")
        if a and a.get("status") == "running":
            a.update(status="failed", error="Interrupted by a server restart")
            update_project(p["id"], analysis=a)
            n += 1
    return n


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


def _project_from_row(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["target_langs"] = json.loads(d["target_langs"])
    d["spoken_langs"] = json.loads(d.get("spoken_langs") or "[]")
    d["subtitles"] = bool(d["subtitles"])
    d["v1_watermark"] = bool(d.get("v1_watermark"))
    d["voice_consent"] = bool(d.get("voice_consent"))
    d["analysis"] = json.loads(d["analysis"]) if d.get("analysis") else None
    d["dub"] = json.loads(d["dub"]) if d.get("dub") else None
    return d


def _encode(field: str, value: Any) -> Any:
    if field in ("target_langs", "spoken_langs"):
        return json.dumps(value)
    if field in ("subtitles", "v1_watermark", "voice_consent"):
        return 1 if value else 0
    if field in ("analysis", "dub"):
        return json.dumps(value) if value is not None else None
    return value


def create_project(name: str, **fields: Any) -> dict[str, Any]:
    project_id = str(uuid.uuid4())
    now = _now()
    cols = ["id", "name", "created_at", "updated_at"]
    vals: list[Any] = [project_id, name, now, now]
    for k, v in fields.items():
        if k not in _PROJECT_COLUMNS or k == "name" or v is None:
            continue
        cols.append(k)
        vals.append(_encode(k, v))
    with _conn() as c:
        c.execute(
            f"INSERT INTO projects ({','.join(cols)}) VALUES ({','.join('?' for _ in cols)})",
            vals,
        )
    return get_project(project_id)  # type: ignore[return-value]


def get_project(project_id: str) -> Optional[dict[str, Any]]:
    with _conn() as c:
        row = c.execute("SELECT * FROM projects WHERE id=?", (project_id,)).fetchone()
    return _project_from_row(row) if row else None


def list_projects() -> list[dict[str, Any]]:
    with _conn() as c:
        rows = c.execute("SELECT * FROM projects ORDER BY updated_at DESC").fetchall()
    return [_project_from_row(r) for r in rows]


def update_project(project_id: str, **fields: Any) -> Optional[dict[str, Any]]:
    """Set the given fields. Pass None to clear a nullable one."""
    unknown = set(fields) - set(_PROJECT_COLUMNS)
    if unknown:
        raise ValueError(f"Unknown project fields: {sorted(unknown)}")
    sets = [f"{k}=?" for k in fields] + ["updated_at=?"]
    vals = [_encode(k, v) if v is not None else None for k, v in fields.items()]
    with _conn() as c:
        cur = c.execute(
            f"UPDATE projects SET {','.join(sets)} WHERE id=?",
            [*vals, _now(), project_id],
        )
        if cur.rowcount == 0:
            return None
    return get_project(project_id)


def delete_project(project_id: str) -> bool:
    with _conn() as c:
        cur = c.execute("DELETE FROM projects WHERE id=?", (project_id,))
    return cur.rowcount > 0


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------


def save_job(job_id: str, project_id: Optional[str], status: str, data_json: str) -> None:
    now = _now()
    with _conn() as c:
        c.execute(
            """
            INSERT INTO jobs (id, project_id, status, data, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                status=excluded.status, data=excluded.data, updated_at=excluded.updated_at
            """,
            (job_id, project_id, status, data_json, now, now),
        )


def load_job_json(job_id: str) -> Optional[str]:
    with _conn() as c:
        row = c.execute("SELECT data FROM jobs WHERE id=?", (job_id,)).fetchone()
    return row["data"] if row else None
