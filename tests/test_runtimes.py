from __future__ import annotations

import json
import unittest
from pathlib import Path

from agent_swarm.models import MemberRecord, ProfileSpec
from agent_swarm.runtimes import AntigravityRuntime, ClaudeRuntime, CodexRuntime


class RuntimeTests(unittest.TestCase):
    def _member(
        self, runtime: str, session_id: str = "", model: str = "", effort: str = ""
    ) -> MemberRecord:
        return MemberRecord(
            name="coder",
            role="worker",
            profile=runtime,
            runtime=runtime,  # type: ignore[arg-type]
            model=model,
            effort=effort,
            workspace_mode="inherit",
            workdir=Path("/tmp/repo"),
            branch="",
            session_id=session_id,
            state="waiting",
            pid=None,
            last_read_post_id=0,
            created_at=0.0,
            updated_at=0.0,
        )

    def test_codex_commands_and_parser(self) -> None:
        rt = CodexRuntime()
        profile = ProfileSpec(name="codex-wcy", runtime="codex", command="codex-wcy")
        argv, stdin = rt.build_turn_command(
            profile=profile,
            member=self._member("codex", model="gpt-6", effort="high"),
            prompt="hello",
        )
        self.assertEqual(
            argv,
            [
                "codex-wcy",
                "exec",
                "--json",
                "-C",
                "/tmp/repo",
                "-m",
                "gpt-6",
                "-c",
                "model_reasoning_effort=high",
                "-",
            ],
        )
        self.assertEqual(stdin, "hello")

        resume_argv, _ = rt.build_turn_command(
            profile=profile,
            member=self._member("codex", session_id="tid-123"),
            prompt="next",
        )
        self.assertEqual(resume_argv, ["codex-wcy", "exec", "resume", "--json", "tid-123", "-"])

        ndjson = "\n".join(
            [
                json.dumps({"type": "thread.started", "thread_id": "tid-123"}),
                json.dumps(
                    {"type": "item.completed", "item": {"type": "agent_message", "text": "done!"}}
                ),
            ]
        )
        self.assertEqual(rt.parse_output(ndjson, previous_session_id=""), ("tid-123", "done!"))

    def test_claude_commands_and_parser(self) -> None:
        rt = ClaudeRuntime()
        profile = ProfileSpec(name="claude-ccswitch", runtime="claude", command="claude-ccswitch")
        argv, stdin = rt.build_turn_command(
            profile=profile,
            member=self._member("claude", session_id="cid-1", model="sonnet", effort="medium"),
            prompt="hi",
        )
        self.assertEqual(
            argv,
            [
                "claude-ccswitch",
                "-p",
                "--output-format",
                "json",
                "--resume",
                "cid-1",
                "--model",
                "sonnet",
                "--effort",
                "medium",
            ],
        )
        self.assertEqual(stdin, "hi")
        out = json.dumps({"session_id": "cid-1", "result": "ok"})
        self.assertEqual(rt.parse_output(out, previous_session_id=""), ("cid-1", "ok"))

    def test_antigravity_commands_and_parser(self) -> None:
        rt = AntigravityRuntime()
        profile = ProfileSpec(name="antigravity", runtime="antigravity", command="agy")
        argv, stdin = rt.build_turn_command(
            profile=profile,
            member=self._member("antigravity", session_id="ag-1", effort="high"),
            prompt="check this",
        )
        self.assertEqual(
            argv,
            [
                "agy",
                "--output-format",
                "json",
                "--disable-slash-commands",
                "--resume",
                "ag-1",
                "--effort",
                "high",
                "-p",
                "check this",
            ],
        )
        self.assertIsNone(stdin)
        out = json.dumps({"conversation_id": "ag-1", "status": "SUCCESS", "response": "ok\n"})
        self.assertEqual(rt.parse_output(out, previous_session_id=""), ("ag-1", "ok"))


if __name__ == "__main__":
    unittest.main()
