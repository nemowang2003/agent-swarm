from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

RuntimeKind = Literal["codex", "claude", "antigravity"]
WorkspaceMode = Literal["inherit", "worktree"]
MemberState = Literal["waiting", "working", "stopped", "killed"]
SwarmStatus = Literal["active", "closed"]


@dataclass(frozen=True, slots=True)
class ProfileSpec:
    """Declarative configuration for one callable CLI agent profile/home."""

    name: str
    runtime: RuntimeKind
    command: str
    home_path: Path | None = None
    default_model: str = ""
    default_effort: str = ""
    env: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class SwarmRecord:
    """Top-level metadata for a swarm session."""

    swarm_id: str
    title: str
    goal: str
    repo_root: Path
    status: SwarmStatus
    created_at: float
    updated_at: float
    db_path: Path


@dataclass(frozen=True, slots=True)
class MemberRecord:
    """A single named member on the swarm roster."""

    name: str
    role: Literal["coordinator", "worker"]
    profile: str
    runtime: RuntimeKind
    model: str
    effort: str
    workspace_mode: WorkspaceMode
    workdir: Path
    branch: str
    session_id: str
    state: MemberState
    pid: int | None
    last_read_post_id: int
    created_at: float
    updated_at: float


@dataclass(frozen=True, slots=True)
class PostRecord:
    """A single public message posted on the shared swarm board."""

    post_id: int
    created_at: float
    author: str
    mentions: tuple[str, ...]
    body: str
    kind: Literal["message", "system"] = "message"

    def format_time(self) -> str:
        return datetime.fromtimestamp(self.created_at).strftime("%H:%M:%S")


@dataclass(frozen=True, slots=True)
class TurnResult:
    """Structured outcome of a single headless agent CLI invocation."""

    session_id: str
    reply_text: str
    exit_code: int
    stderr: str = ""
    timed_out: bool = False
