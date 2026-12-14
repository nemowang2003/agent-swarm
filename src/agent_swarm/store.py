from __future__ import annotations

import json
import sqlite3
import time
import uuid
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from agent_swarm.mentions import parse_leading_mentions
from agent_swarm.models import (
    MemberRecord,
    MemberState,
    PostRecord,
    RuntimeKind,
    SwarmRecord,
    SwarmStatus,
    WorkspaceMode,
)

_SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS swarm (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    goal TEXT NOT NULL,
    repo_root TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS members (
    name TEXT PRIMARY KEY,
    role TEXT NOT NULL,
    profile TEXT NOT NULL,
    runtime TEXT NOT NULL,
    model TEXT NOT NULL DEFAULT '',
    effort TEXT NOT NULL DEFAULT '',
    workspace_mode TEXT NOT NULL,
    workdir TEXT NOT NULL,
    branch TEXT NOT NULL DEFAULT '',
    session_id TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'waiting',
    pid INTEGER,
    last_read_post_id INTEGER NOT NULL DEFAULT 0,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at REAL NOT NULL,
    author TEXT NOT NULL,
    mentions_json TEXT NOT NULL,
    body TEXT NOT NULL,
    kind TEXT NOT NULL DEFAULT 'message'
);
"""


def generate_swarm_id() -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


class SwarmStore:
    """Transactional SQLite WAL store for a single swarm's board and roster."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        return conn

    def init_swarm(
        self,
        *,
        swarm_id: str,
        title: str,
        goal: str,
        repo_root: Path,
    ) -> SwarmRecord:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO swarm (id, title, goal, repo_root, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'active', ?, ?)
                """,
                (swarm_id, title, goal, str(repo_root.resolve()), now, now),
            )
        return self.get_swarm()

    def get_swarm(self) -> SwarmRecord:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM swarm LIMIT 1").fetchone()
        if row is None:
            raise RuntimeError(f"swarm metadata missing in {self.db_path}")
        return SwarmRecord(
            swarm_id=row["id"],
            title=row["title"],
            goal=row["goal"],
            repo_root=Path(row["repo_root"]),
            status=row["status"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            db_path=self.db_path,
        )

    def set_swarm_status(self, status: SwarmStatus) -> None:
        now = time.time()
        with self._connect() as conn:
            conn.execute("UPDATE swarm SET status = ?, updated_at = ?", (status, now))

    def _row_to_member(self, row: sqlite3.Row) -> MemberRecord:
        return MemberRecord(
            name=row["name"],
            role=row["role"],
            profile=row["profile"],
            runtime=row["runtime"],
            model=row["model"],
            effort=row["effort"],
            workspace_mode=row["workspace_mode"],
            workdir=Path(row["workdir"]),
            branch=row["branch"],
            session_id=row["session_id"],
            state=row["state"],
            pid=row["pid"],
            last_read_post_id=row["last_read_post_id"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def add_member(
        self,
        *,
        name: str,
        role: Literal["coordinator", "worker"],
        profile: str,
        runtime: RuntimeKind,
        model: str = "",
        effort: str = "",
        workspace_mode: WorkspaceMode = "inherit",
        workdir: Path,
        branch: str = "",
    ) -> MemberRecord:
        now = time.time()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO members (
                    name, role, profile, runtime, model, effort,
                    workspace_mode, workdir, branch, session_id, state,
                    pid, last_read_post_id, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '', 'waiting', NULL, 0, ?, ?)
                """,
                (
                    name,
                    role,
                    profile,
                    runtime,
                    model,
                    effort,
                    workspace_mode,
                    str(workdir.resolve()),
                    branch,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM members WHERE name = ?", (name,)).fetchone()
        assert row is not None
        return self._row_to_member(row)

    def get_member(self, name: str) -> MemberRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM members WHERE name = ?", (name,)).fetchone()
        return self._row_to_member(row) if row is not None else None

    def list_members(self, *, include_killed: bool = True) -> list[MemberRecord]:
        sql = "SELECT * FROM members ORDER BY CASE role WHEN 'coordinator' THEN 0 ELSE 1 END, created_at ASC"
        if not include_killed:
            sql = "SELECT * FROM members WHERE state != 'killed' ORDER BY CASE role WHEN 'coordinator' THEN 0 ELSE 1 END, created_at ASC"
        with self._connect() as conn:
            rows = conn.execute(sql).fetchall()
        return [self._row_to_member(r) for r in rows]

    def update_member_state(
        self,
        name: str,
        *,
        state: MemberState,
        pid: int | None = None,
        session_id: str | None = None,
        last_read_post_id: int | None = None,
    ) -> None:
        now = time.time()
        fields = ["state = ?", "pid = ?", "updated_at = ?"]
        params: list[object] = [state, pid, now]
        if session_id is not None:
            fields.append("session_id = ?")
            params.append(session_id)
        if last_read_post_id is not None:
            fields.append("last_read_post_id = ?")
            params.append(last_read_post_id)
        params.append(name)
        with self._connect() as conn:
            conn.execute(f"UPDATE members SET {', '.join(fields)} WHERE name = ?", params)

    def update_member_model(
        self,
        name: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        profile: str | None = None,
        runtime: RuntimeKind | None = None,
        reset_session: bool = False,
    ) -> MemberRecord:
        now = time.time()
        fields = ["updated_at = ?"]
        params: list[object] = [now]
        if model is not None:
            fields.append("model = ?")
            params.append(model)
        if effort is not None:
            fields.append("effort = ?")
            params.append(effort)
        if profile is not None:
            fields.append("profile = ?")
            params.append(profile)
        if runtime is not None:
            fields.append("runtime = ?")
            params.append(runtime)
        if reset_session:
            fields.append("session_id = ''")
        params.append(name)
        with self._connect() as conn:
            conn.execute(f"UPDATE members SET {', '.join(fields)} WHERE name = ?", params)
            row = conn.execute("SELECT * FROM members WHERE name = ?", (name,)).fetchone()
        if row is None:
            raise KeyError(f"unknown member {name!r}")
        return self._row_to_member(row)

    def _row_to_post(self, row: sqlite3.Row) -> PostRecord:
        raw_mentions = json.loads(row["mentions_json"])
        mentions = tuple(m for m in raw_mentions if isinstance(m, str))
        return PostRecord(
            post_id=row["id"],
            created_at=row["created_at"],
            author=row["author"],
            mentions=mentions,
            body=row["body"],
            kind=row["kind"],
        )

    def add_post(
        self,
        *,
        author: str,
        body: str,
        explicit_to: Sequence[str] = (),
        kind: Literal["message", "system"] = "message",
    ) -> PostRecord:
        now = time.time()
        active_names = [m.name for m in self.list_members(include_killed=False)]
        mentions = parse_leading_mentions(body, known_names=active_names, explicit_to=explicit_to)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO posts (created_at, author, mentions_json, body, kind)
                VALUES (?, ?, ?, ?, ?)
                """,
                (now, author, json.dumps(list(mentions)), body, kind),
            )
            post_id = cur.lastrowid
            conn.execute("UPDATE swarm SET updated_at = ?", (now,))
            row = conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone()
        assert row is not None
        return self._row_to_post(row)

    def list_posts(self, *, since_id: int = 0, limit: int | None = None) -> list[PostRecord]:
        params: list[object] = [since_id]
        if limit is not None:
            # Return the most recent `limit` posts with id > since_id in chronological order.
            sql = """
                SELECT * FROM (
                    SELECT * FROM posts WHERE id > ? ORDER BY id DESC LIMIT ?
                ) ORDER BY id ASC
            """
            params.append(limit)
        else:
            sql = "SELECT * FROM posts WHERE id > ? ORDER BY id ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_post(r) for r in rows]

    def latest_post_id(self) -> int:
        with self._connect() as conn:
            row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM posts").fetchone()
        return int(row["max_id"]) if row is not None else 0

    def pending_members_to_wake(self) -> list[tuple[MemberRecord, list[PostRecord]]]:
        """Return waiting members that have at least one unread post mentioning them."""
        members = self.list_members(include_killed=False)
        ready: list[tuple[MemberRecord, list[PostRecord]]] = []
        for member in members:
            if member.state != "waiting":
                continue
            unread = self.list_posts(since_id=member.last_read_post_id)
            if not unread:
                continue
            triggered = any(
                (member.name in post.mentions or "all" in post.mentions)
                and post.author != member.name
                for post in unread
            )
            if triggered:
                ready.append((member, unread))
        return ready
