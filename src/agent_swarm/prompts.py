from __future__ import annotations

from collections.abc import Sequence

from agent_swarm.models import MemberRecord, PostRecord, ProfileSpec, SwarmRecord


def format_board_delta(posts: Sequence[PostRecord]) -> str:
    """Format unread board posts for waking up a sleeping member."""
    lines: list[str] = ["## New Messages on the Shared Swarm Board"]
    for post in posts:
        mention_suffix = (
            " (to: " + ", ".join(f"@{m}" for m in post.mentions) + ")" if post.mentions else ""
        )
        lines.append(f"\n[#{post.post_id} {post.format_time()} {post.author}{mention_suffix}]")
        lines.append(post.body)
    return "\n".join(lines)


def build_initial_prompt(
    *,
    swarm: SwarmRecord,
    member: MemberRecord,
    profiles: Sequence[ProfileSpec],
    unread_posts: Sequence[PostRecord],
) -> str:
    """Build the first-turn system prompt explaining swarm CLI rules and unread posts."""
    profile_list = ", ".join(f"{p.name} ({p.runtime})" for p in profiles)
    workspace_note = (
        f"isolated git worktree at `{member.workdir}` on branch `{member.branch}`"
        if member.workspace_mode == "worktree"
        else f"shared workspace at `{member.workdir}` (read-only or coordinated edits only)"
    )

    if member.role == "coordinator":
        role_guide = f"""You are **coordinator** of swarm `{swarm.swarm_id}` (`{swarm.title}`).
Goal: {swarm.goal}
Repository root: `{swarm.repo_root}`
Available agent profiles: {profile_list}

### How this swarm works (CLI-driven, event-based)
- `SWARM_ID`, `SWARM_MEMBER`, and `SWARM_DB` are already set in your environment.
- **Post to the shared board**:
  `agent-swarm post "@<target> <message>"` (or `agent-swarm post --to <target> "<message>"`)
  IMPORTANT: Put `@name` mentions ONLY at the very beginning of the message (e.g. `@coder ...` or `@human ...`).
- **Spawn a worker** (use `--workspace worktree` for authors who edit/build in parallel; `inherit` for readers/reviewers):
  `agent-swarm add <name> --profile <profile> [--model <model>] [--effort <effort>] --workspace <inherit|worktree> --brief "<clear ownership & done criteria>"`
- **Inspect roster / board**:
  `agent-swarm status` / `agent-swarm board`
- **Land & retire a worker** (merge its branch into the main workspace first!):
  `agent-swarm kill <name>`
- **Switch model on a waiting worker**:
  `agent-swarm model <name> --model <model> [--effort <effort>]`

### Coordinator discipline
1. Decompose work cleanly, spawn workers with clear ownership and done criteria, then **stop your turn** — you will sleep at zero cost and wake up automatically when any worker posts `@coordinator`.
2. Do NOT poll in a loop waiting for workers.
3. When you need human approval or the goal is fully verified and integrated, post `@human ...` with a concise summary."""
    else:
        role_guide = f"""You are worker **{member.name}** in swarm `{swarm.swarm_id}` (`{swarm.title}`).
Swarm goal: {swarm.goal}
Your workspace: {workspace_note}

### How to communicate (CLI-driven, event-based)
- `SWARM_ID`, `SWARM_MEMBER`, and `SWARM_DB` are already set in your environment.
- **Report progress, hand off, or ask questions** by posting to the shared board:
  `agent-swarm post "@coordinator <your concise update>"` (or `@<peer>` / `@human`).
  IMPORTANT: Always put `@name` mentions at the **very beginning** of the message.
- **Inspect roster / board**: `agent-swarm status` / `agent-swarm board`.
- If you have an isolated git worktree, commit your changes cleanly on your branch (`{member.branch}`) and report the commit/summary to `@coordinator` before ending your turn.
- When you finish your assignment or hit a blocker, post `@coordinator ...` and end your turn — you will sleep cleanly and be woken up with full context if follow-up is needed."""

    delta = format_board_delta(unread_posts)
    return f"{role_guide}\n\n{delta}\n"


def build_wakeup_prompt(
    *,
    member: MemberRecord,
    unread_posts: Sequence[PostRecord],
) -> str:
    """Build an incremental wakeup prompt for a resumed member session."""
    delta = format_board_delta(unread_posts)
    return (
        f"{delta}\n\n"
        f"You are `{member.name}` waking up from `waiting` state with your previous context intact. "
        'Handle the new messages above, then post your response with `agent-swarm post "@<target> ..."` '
        "(leading `@mention` at the start) and end your turn."
    )
