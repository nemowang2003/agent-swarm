from __future__ import annotations

import tempfile
import unittest
from collections.abc import Callable, Mapping
from pathlib import Path

from agent_swarm.models import MemberRecord, ProfileSpec, RuntimeKind, TurnResult
from agent_swarm.runtimes import AgentRuntime
from agent_swarm.scheduler import SwarmScheduler, kill_member
from agent_swarm.store import SwarmStore


class FakeRuntime(AgentRuntime):
    kind: RuntimeKind = "codex"

    def __init__(
        self, handler: Callable[[MemberRecord, str], TurnResult], deleted: list[str]
    ) -> None:
        self._handler = handler
        self._deleted = deleted

    def build_turn_command(
        self, *, profile: ProfileSpec, member: MemberRecord, prompt: str
    ) -> tuple[list[str], str | None]:
        return [profile.command], prompt

    def parse_output(self, stdout: str, *, previous_session_id: str) -> tuple[str, str]:
        return previous_session_id, stdout

    def delete_session(self, *, profile: ProfileSpec, session_id: str) -> tuple[bool, str]:
        self._deleted.append(session_id)
        return True, f"deleted {session_id}"

    async def run_turn(
        self,
        *,
        profile: ProfileSpec,
        member: MemberRecord,
        prompt: str,
        extra_env: Mapping[str, str],
        timeout_seconds: float | None = None,
        on_spawn: Callable[[int], None] | None = None,
    ) -> TurnResult:
        return self._handler(member, prompt)


class SchedulerTests(unittest.IsolatedAsyncioTestCase):
    async def test_event_driven_multi_turn_wakeup_fallback_and_kill(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SwarmStore(root / "board.sqlite")
            store.init_swarm(swarm_id="s1", title="Demo", goal="Build feature", repo_root=root)

            profiles = {
                "antigravity": ProfileSpec(
                    name="antigravity", runtime="antigravity", command="agy"
                ),
                "codex-wcy": ProfileSpec(name="codex-wcy", runtime="codex", command="codex-wcy"),
            }
            store.add_member(
                name="coordinator",
                role="coordinator",
                profile="antigravity",
                runtime="antigravity",
                workdir=root,
            )
            store.add_member(
                name="coder",
                role="worker",
                profile="codex-wcy",
                runtime="codex",
                workdir=root,
            )

            turns: list[tuple[str, str]] = []
            deleted: list[str] = []
            human_alerts: list[int] = []

            def handle_turn(member: MemberRecord, prompt: str) -> TurnResult:
                turns.append((member.name, member.session_id))
                if member.name == "coordinator" and not member.session_id:
                    store.add_post(author="coordinator", body="@coder Implement X")
                    return TurnResult(session_id="coord-sess-1", reply_text="", exit_code=0)
                if member.name == "coder":
                    # Simulate worker forgetting to call `agent-swarm post` -> fallback post to @coordinator!
                    return TurnResult(
                        session_id="coder-sess-1", reply_text="Implemented X cleanly", exit_code=0
                    )
                if member.name == "coordinator" and member.session_id == "coord-sess-1":
                    store.add_post(author="coordinator", body="@human All done!")
                    return TurnResult(session_id="coord-sess-1", reply_text="", exit_code=0)
                return TurnResult(session_id=member.session_id, reply_text="", exit_code=0)

            fake_rt = FakeRuntime(handle_turn, deleted)
            scheduler = SwarmScheduler(
                store=store,
                profiles=profiles,
                poll_interval=0.02,
                runtime_factory=lambda _kind: fake_rt,
                on_human_mention=lambda _swarm, post: human_alerts.append(post.post_id),
            )

            store.add_post(author="human", body="@coordinator Build feature")
            await scheduler.wait_idle(timeout=5.0)
            await scheduler.tick()

            # Coordinator ran turn 1 -> woke coder -> coder fallback-posted -> woke coordinator turn 2 (resumed!).
            self.assertEqual(
                turns,
                [
                    ("coordinator", ""),
                    ("coder", ""),
                    ("coordinator", "coord-sess-1"),
                ],
            )
            self.assertEqual(len(human_alerts), 1)

            # Killing coder reclaims its ephemeral session.
            kill_member(
                store=store,
                profiles=profiles,
                name="coder",
                runtime_factory=lambda _kind: fake_rt,
            )
            self.assertEqual(deleted, ["coder-sess-1"])
            coder = store.get_member("coder")
            assert coder is not None
            self.assertEqual(coder.state, "killed")

    async def test_watchdog_alerts_coordinator_on_worker_crash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SwarmStore(root / "board.sqlite")
            store.init_swarm(swarm_id="s2", title="Crash", goal="Test crash", repo_root=root)
            profiles = {
                "codex-wcy": ProfileSpec(name="codex-wcy", runtime="codex", command="codex-wcy")
            }
            store.add_member(
                name="coordinator",
                role="coordinator",
                profile="codex-wcy",
                runtime="codex",
                workdir=root,
            )
            store.add_member(
                name="coder", role="worker", profile="codex-wcy", runtime="codex", workdir=root
            )

            def handle_turn(member: MemberRecord, _prompt: str) -> TurnResult:
                if member.name == "coder":
                    return TurnResult(session_id="", reply_text="", exit_code=1, stderr="boom")
                return TurnResult(session_id="c1", reply_text="noted failure", exit_code=0)

            fake_rt = FakeRuntime(handle_turn, [])
            scheduler = SwarmScheduler(
                store=store,
                profiles=profiles,
                poll_interval=0.02,
                runtime_factory=lambda _kind: fake_rt,
                on_human_mention=None,
            )
            store.add_post(author="human", body="@coder Run task")
            await scheduler.wait_idle(timeout=5.0)

            posts = store.list_posts()
            self.assertTrue(
                any(p.author == "system" and "exited with code 1" in p.body for p in posts)
            )


if __name__ == "__main__":
    unittest.main()
