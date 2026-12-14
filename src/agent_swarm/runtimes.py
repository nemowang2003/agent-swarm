from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping

from agent_swarm.models import MemberRecord, ProfileSpec, RuntimeKind, TurnResult


class AgentRuntime(ABC):
    """Uniform adapter over a headless coding-agent CLI (Codex, Claude, Antigravity)."""

    kind: RuntimeKind

    @abstractmethod
    def build_turn_command(
        self,
        *,
        profile: ProfileSpec,
        member: MemberRecord,
        prompt: str,
    ) -> tuple[list[str], str | None]:
        """Return `(argv, stdin_text)` for starting or resuming one turn."""

    @abstractmethod
    def parse_output(self, stdout: str, *, previous_session_id: str) -> tuple[str, str]:
        """Extract `(session_id, reply_text)` from CLI stdout."""

    @abstractmethod
    def delete_session(self, *, profile: ProfileSpec, session_id: str) -> tuple[bool, str]:
        """Delete an ephemeral session created by this swarm member."""

    def build_env(
        self,
        *,
        profile: ProfileSpec,
        extra_env: Mapping[str, str],
    ) -> dict[str, str]:
        env = dict(os.environ)
        env.update(dict(profile.env))
        if profile.home_path is not None:
            if profile.runtime == "codex":
                env["CODEX_HOME"] = str(profile.home_path)
            elif profile.runtime == "claude":
                env["CLAUDE_CONFIG_DIR"] = str(profile.home_path)
        env.update(extra_env)
        # Prevent worker turns from double-posting to WeCom; swarm handles @human alerts.
        env["AGENT_NOTIFY_SKIP_WECOM"] = "1"
        return env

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
        argv, stdin_text = self.build_turn_command(profile=profile, member=member, prompt=prompt)
        env = self.build_env(profile=profile, extra_env=extra_env)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(member.workdir),
                env=env,
                stdin=asyncio.subprocess.PIPE
                if stdin_text is not None
                else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            return TurnResult(
                session_id=member.session_id,
                reply_text="",
                exit_code=127,
                stderr=f"Failed to launch {argv[0]}: {exc}",
            )

        if on_spawn is not None and proc.pid is not None:
            on_spawn(proc.pid)

        stdin_bytes = stdin_text.encode("utf-8") if stdin_text is not None else None
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(stdin_bytes),
                timeout=timeout_seconds,
            )
        except TimeoutError:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except TimeoutError:
                proc.kill()
                await proc.wait()
            return TurnResult(
                session_id=member.session_id,
                reply_text="",
                exit_code=124,
                stderr=f"turn timed out after {timeout_seconds}s",
                timed_out=True,
            )

        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        session_id, reply_text = self.parse_output(stdout, previous_session_id=member.session_id)
        return TurnResult(
            session_id=session_id,
            reply_text=reply_text,
            exit_code=proc.returncode if proc.returncode is not None else 1,
            stderr=stderr.strip(),
        )


def _last_json_object(text: str) -> dict[str, object] | None:
    stripped = text.strip()
    if not stripped:
        return None
    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    for line in reversed(stripped.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            parsed = json.loads(line)
        except ValueError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


class CodexRuntime(AgentRuntime):
    kind: RuntimeKind = "codex"

    def build_turn_command(
        self,
        *,
        profile: ProfileSpec,
        member: MemberRecord,
        prompt: str,
    ) -> tuple[list[str], str | None]:
        model = member.model or profile.default_model
        effort = member.effort or profile.default_effort
        if member.session_id:
            argv = [profile.command, "exec", "resume", "--json"]
            if model:
                argv.extend(["-m", model])
            if effort:
                argv.extend(["-c", f"model_reasoning_effort={effort}"])
            argv.extend([member.session_id, "-"])
            return argv, prompt

        argv = [profile.command, "exec", "--json", "-C", str(member.workdir)]
        if model:
            argv.extend(["-m", model])
        if effort:
            argv.extend(["-c", f"model_reasoning_effort={effort}"])
        argv.append("-")
        return argv, prompt

    def parse_output(self, stdout: str, *, previous_session_id: str) -> tuple[str, str]:
        session_id = previous_session_id
        messages: list[str] = []
        for raw_line in stdout.splitlines():
            line = raw_line.strip()
            if not line.startswith("{"):
                continue
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not isinstance(event, dict):
                continue
            ev_type = event.get("type")
            if ev_type == "thread.started" and isinstance(event.get("thread_id"), str):
                session_id = event["thread_id"]
            elif ev_type == "item.completed":
                item = event.get("item")
                if (
                    isinstance(item, dict)
                    and item.get("type") == "agent_message"
                    and isinstance(item.get("text"), str)
                    and item["text"].strip()
                ):
                    messages.append(item["text"].strip())
        return session_id, messages[-1] if messages else ""

    def delete_session(self, *, profile: ProfileSpec, session_id: str) -> tuple[bool, str]:
        if not session_id:
            return True, "no codex session to delete"
        env = self.build_env(profile=profile, extra_env={})
        try:
            res = subprocess.run(
                [profile.command, "delete", "--force", session_id],
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"codex delete failed: {exc}"
        if res.returncode == 0:
            return True, f"deleted codex session {session_id[:8]}"
        detail = (res.stderr or res.stdout).strip().splitlines()
        return False, detail[0] if detail else f"exit={res.returncode}"


class ClaudeRuntime(AgentRuntime):
    kind: RuntimeKind = "claude"

    def build_turn_command(
        self,
        *,
        profile: ProfileSpec,
        member: MemberRecord,
        prompt: str,
    ) -> tuple[list[str], str | None]:
        model = member.model or profile.default_model
        effort = member.effort or profile.default_effort
        argv = [profile.command, "-p", "--output-format", "json"]
        if member.session_id:
            argv.extend(["--resume", member.session_id])
        if model:
            argv.extend(["--model", model])
        if effort:
            argv.extend(["--effort", effort])
        return argv, prompt

    def parse_output(self, stdout: str, *, previous_session_id: str) -> tuple[str, str]:
        obj = _last_json_object(stdout)
        if obj is None:
            return previous_session_id, stdout.strip()
        sid = obj.get("session_id")
        session_id = sid if isinstance(sid, str) and sid else previous_session_id
        result = obj.get("result")
        reply = result.strip() if isinstance(result, str) else ""
        return session_id, reply

    def delete_session(self, *, profile: ProfileSpec, session_id: str) -> tuple[bool, str]:
        if not session_id or profile.home_path is None:
            return True, "no claude session to delete"
        home = profile.home_path
        removed = 0
        try:
            projects_dir = home / "projects"
            if projects_dir.is_dir():
                for jsonl in projects_dir.glob(f"*/{session_id}.jsonl"):
                    jsonl.unlink(missing_ok=True)
                    removed += 1
                    sibling = jsonl.parent / session_id
                    if sibling.is_dir():
                        shutil.rmtree(sibling)
            env_dir = home / "session-env" / session_id
            if env_dir.is_dir():
                shutil.rmtree(env_dir)
            meta = home / "sessions" / f"{session_id}.json"
            if meta.is_file():
                meta.unlink()
        except OSError as exc:
            return False, f"claude session cleanup failed: {exc}"
        return True, f"deleted claude session {session_id[:8]} ({removed} transcript)"


class AntigravityRuntime(AgentRuntime):
    kind: RuntimeKind = "antigravity"

    def build_turn_command(
        self,
        *,
        profile: ProfileSpec,
        member: MemberRecord,
        prompt: str,
    ) -> tuple[list[str], str | None]:
        model = member.model or profile.default_model
        effort = member.effort or profile.default_effort
        argv = [profile.command, "--output-format", "json", "--disable-slash-commands"]
        if member.session_id:
            argv.extend(["--resume", member.session_id])
        if model:
            argv.extend(["--model", model])
        if effort:
            argv.extend(["--effort", effort])
        argv.extend(["-p", prompt])
        return argv, None

    def parse_output(self, stdout: str, *, previous_session_id: str) -> tuple[str, str]:
        obj = _last_json_object(stdout)
        if obj is None:
            return previous_session_id, stdout.strip()
        cid = obj.get("conversation_id")
        session_id = cid if isinstance(cid, str) and cid else previous_session_id
        resp = obj.get("response")
        reply = resp.strip() if isinstance(resp, str) else ""
        return session_id, reply

    def delete_session(self, *, profile: ProfileSpec, session_id: str) -> tuple[bool, str]:
        if not session_id:
            return True, "no antigravity session to delete"
        env = self.build_env(profile=profile, extra_env={})
        try:
            res = subprocess.run(
                [profile.command, "conversations", "clean", "--yes", session_id],
                env=env,
                text=True,
                capture_output=True,
                timeout=20,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, f"agy clean failed: {exc}"
        if res.returncode == 0:
            return True, f"deleted agy conversation {session_id[:8]}"
        detail = (res.stderr or res.stdout).strip().splitlines()
        return False, detail[0] if detail else f"exit={res.returncode}"


def get_runtime(kind: RuntimeKind) -> AgentRuntime:
    if kind == "codex":
        return CodexRuntime()
    if kind == "claude":
        return ClaudeRuntime()
    if kind == "antigravity":
        return AntigravityRuntime()
    raise ValueError(f"unsupported runtime kind: {kind!r}")
