from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
from collections.abc import Callable, Mapping
from pathlib import Path

from agent_swarm.models import MemberRecord, PostRecord, ProfileSpec, RuntimeKind, SwarmRecord
from agent_swarm.prompts import build_initial_prompt, build_wakeup_prompt
from agent_swarm.runtimes import AgentRuntime, get_runtime
from agent_swarm.store import SwarmStore
from agent_swarm.worktree import remove_worktree


def _default_notify_human(swarm: SwarmRecord, post: PostRecord) -> None:
    """Best-effort notification via `agent-notify` when a member posts `@human`."""
    notify_bin = os.environ.get("AGENT_SWARM_NOTIFY_BIN", "agent-notify")
    url_file = Path(
        os.environ.get(
            "AGENT_SWARM_NOTIFY_URL_FILE",
            str(Path.home() / ".config" / "contacts" / "serverchan" / "nemo"),
        )
    )
    if not url_file.is_file():
        return
    payload = json.dumps(
        {
            "session_id": swarm.swarm_id,
            "turn_id": str(post.post_id),
            "cwd": str(swarm.repo_root),
            "last_assistant_message": f"[{swarm.title}] {post.author}: {post.body}",
        }
    )
    with contextlib.suppress(OSError):
        subprocess.Popen(
            [
                notify_bin,
                "notify",
                "agent-swarm",
                "--url-file",
                str(url_file),
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        ).communicate(payload, timeout=2)


class SwarmScheduler:
    """Event-driven asyncio scheduler for waking members on unread leading `@mentions`."""

    def __init__(
        self,
        *,
        store: SwarmStore,
        profiles: Mapping[str, ProfileSpec],
        poll_interval: float = 0.25,
        turn_timeout: float | None = 1800.0,
        runtime_factory: Callable[[RuntimeKind], AgentRuntime] = get_runtime,
        on_update: Callable[[], None] | None = None,
        on_human_mention: Callable[[SwarmRecord, PostRecord], None] | None = _default_notify_human,
    ) -> None:
        self.store = store
        self.profiles = dict(profiles)
        self.poll_interval = poll_interval
        self.turn_timeout = turn_timeout
        self._runtime_factory = runtime_factory
        self._on_update = on_update
        self._on_human_mention = on_human_mention

        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._stop_event = asyncio.Event()
        self._notified_post_id = self.store.latest_post_id()

    def _emit_update(self) -> None:
        if self._on_update is not None:
            with contextlib.suppress(Exception):
                self._on_update()

    def stop(self) -> None:
        self._stop_event.set()

    def recover_stale_working_members(self) -> None:
        """Reset any members left `working` after a previous scheduler crash."""
        for member in self.store.list_members(include_killed=False):
            if member.state != "working":
                continue
            alive = False
            if member.pid is not None:
                try:
                    os.kill(member.pid, 0)
                    alive = True
                except OSError:
                    alive = False
            if not alive:
                self.store.update_member_state(member.name, state="waiting", pid=None)

    async def tick(self) -> None:
        """Run one scheduling pass: dispatch notifications and wake ready members."""
        swarm = self.store.get_swarm()
        if swarm.status != "active":
            return

        # Notify human if any new post mentions @human.
        new_posts = self.store.list_posts(since_id=self._notified_post_id)
        for post in new_posts:
            self._notified_post_id = max(self._notified_post_id, post.post_id)
            if (
                "human" in post.mentions
                and post.author != "human"
                and self._on_human_mention is not None
            ):
                with contextlib.suppress(Exception):
                    self._on_human_mention(swarm, post)

        for member, unread in self.store.pending_members_to_wake():
            if member.name in self._tasks and not self._tasks[member.name].done():
                continue
            profile = self.profiles.get(member.profile)
            if profile is None:
                self.store.update_member_state(
                    member.name,
                    state="waiting",
                    pid=None,
                    last_read_post_id=unread[-1].post_id,
                )
                self.store.add_post(
                    author="system",
                    explicit_to=("coordinator", "human"),
                    kind="system",
                    body=(
                        f"@coordinator @human Profile `{member.profile}` for member `{member.name}` "
                        "is missing from agent-swarm config."
                    ),
                )
                self._emit_update()
                continue
            self._tasks[member.name] = asyncio.create_task(
                self._run_member_turn(swarm, member, profile, unread),
                name=f"swarm-turn-{member.name}",
            )

    async def _run_member_turn(
        self,
        swarm: SwarmRecord,
        member: MemberRecord,
        profile: ProfileSpec,
        unread: list[PostRecord],
    ) -> None:
        max_unread_id = unread[-1].post_id
        pre_turn_latest_id = self.store.latest_post_id()
        self.store.update_member_state(
            member.name,
            state="working",
            pid=None,
            last_read_post_id=max_unread_id,
        )
        self._emit_update()

        is_first_turn = not bool(member.session_id)
        prompt = (
            build_initial_prompt(
                swarm=swarm,
                member=member,
                profiles=list(self.profiles.values()),
                unread_posts=unread,
            )
            if is_first_turn
            else build_wakeup_prompt(member=member, unread_posts=unread)
        )

        runtime = self._runtime_factory(profile.runtime)
        extra_env = {
            "SWARM_ID": swarm.swarm_id,
            "SWARM_MEMBER": member.name,
            "SWARM_DB": str(self.store.db_path),
            "SWARM_REPO_ROOT": str(swarm.repo_root),
        }

        def _record_pid(pid: int) -> None:
            self.store.update_member_state(member.name, state="working", pid=pid)
            self._emit_update()

        result = await runtime.run_turn(
            profile=profile,
            member=member,
            prompt=prompt,
            extra_env=extra_env,
            timeout_seconds=self.turn_timeout,
            on_spawn=_record_pid,
        )

        # Refresh member in case it was killed while running.
        latest_member = self.store.get_member(member.name)
        if latest_member is None or latest_member.state == "killed":
            self._emit_update()
            return

        self.store.update_member_state(
            member.name,
            state="waiting",
            pid=None,
            session_id=result.session_id or latest_member.session_id,
        )

        # Check whether the member posted anything to the board during this turn.
        posts_during_turn = self.store.list_posts(since_id=pre_turn_latest_id)
        member_posted = any(p.author == member.name for p in posts_during_turn)

        if result.exit_code != 0:
            # Tier-0 mechanical watchdog: alert coordinator (or human if coordinator failed).
            target = "human" if member.role == "coordinator" else "coordinator"
            reason = "timed out" if result.timed_out else f"exited with code {result.exit_code}"
            detail = f"\n{result.stderr[:400]}" if result.stderr else ""
            self.store.add_post(
                author="system",
                explicit_to=(target,),
                kind="system",
                body=f"@{target} Member `{member.name}` ({member.profile}) {reason}.{detail}",
            )
        elif not member_posted and result.reply_text:
            # Safety fallback: mirror final stdout reply onto the board so work is never lost.
            target = "human" if member.role == "coordinator" else "coordinator"
            self.store.add_post(
                author=member.name,
                explicit_to=(target,),
                body=f"@{target} {result.reply_text}",
            )

        self._emit_update()

    async def run_forever(self) -> None:
        self.recover_stale_working_members()
        while not self._stop_event.is_set():
            await self.tick()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.poll_interval)
        await self.shutdown()

    async def wait_idle(self, *, timeout: float = 30.0) -> None:
        """Drive ticks until no member is working and no pending wakeups remain (useful for tests/CLI)."""
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            await self.tick()
            active = [t for t in self._tasks.values() if not t.done()]
            if not active and not self.store.pending_members_to_wake():
                return
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("swarm did not reach idle state before timeout")
            if active:
                await asyncio.wait(active, timeout=self.poll_interval)
            else:
                await asyncio.sleep(self.poll_interval)

    async def shutdown(self) -> None:
        pending = [t for t in self._tasks.values() if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._tasks.clear()


def kill_member(
    *,
    store: SwarmStore,
    profiles: Mapping[str, ProfileSpec],
    name: str,
    force: bool = False,
    keep_session: bool = False,
    runtime_factory: Callable[[RuntimeKind], AgentRuntime] = get_runtime,
) -> list[str]:
    """Terminate a member, clean its worktree, and reclaim its ephemeral underlying session."""
    member = store.get_member(name)
    if member is None:
        raise KeyError(f"unknown member {name!r}")
    if member.state == "killed":
        return [f"member {name} is already killed"]

    notes: list[str] = []
    swarm = store.get_swarm()

    # Check worktree safety BEFORE terminating/marking killed unless forced.
    if member.workspace_mode == "worktree":
        remove_worktree(
            repo_root=swarm.repo_root,
            worktree_path=member.workdir,
            branch=member.branch,
            force=force,
        )
        notes.append(f"removed worktree {member.workdir.name}")

    if member.pid is not None:
        with contextlib.suppress(OSError):
            os.kill(member.pid, signal.SIGTERM)
            notes.append(f"terminated pid {member.pid}")

    store.update_member_state(member.name, state="killed", pid=None)

    if not keep_session and member.session_id:
        profile = profiles.get(member.profile)
        if profile is not None:
            ok, msg = runtime_factory(profile.runtime).delete_session(
                profile=profile,
                session_id=member.session_id,
            )
            notes.append(msg if ok else f"session cleanup warning: {msg}")

    store.add_post(
        author="system",
        kind="system",
        body=f"Member `{member.name}` killed ({'; '.join(notes) or 'done'}).",
    )
    return notes
