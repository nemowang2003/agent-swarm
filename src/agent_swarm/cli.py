from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_swarm import __version__
from agent_swarm.config import default_state_dir, resolve_profiles
from agent_swarm.mentions import validate_member_name
from agent_swarm.scheduler import SwarmScheduler, kill_member
from agent_swarm.store import SwarmStore, generate_swarm_id
from agent_swarm.tui import SwarmWatchApp
from agent_swarm.worktree import create_worktree, find_git_root


def _swarm_dir(state_dir: Path, swarm_id: str) -> Path:
    return state_dir / "swarms" / swarm_id


def _resolve_store(swarm_id: str | None, state_dir: Path) -> SwarmStore:
    env_db = os.environ.get("SWARM_DB")
    if swarm_id is None and env_db:
        path = Path(env_db)
        if path.is_file():
            return SwarmStore(path)

    sid = swarm_id or os.environ.get("SWARM_ID")
    if not sid:
        # Fallback to most recently updated active swarm if unambiguous.
        swarms_root = state_dir / "swarms"
        if swarms_root.is_dir():
            dbs = sorted(
                swarms_root.glob("*/board.sqlite"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if dbs:
                return SwarmStore(dbs[0])
        raise SystemExit("agent-swarm: no swarm specified (pass --swarm or run inside a swarm)")

    db_path = _swarm_dir(state_dir, sid) / "board.sqlite"
    if not db_path.is_file():
        raise SystemExit(f"agent-swarm: swarm {sid!r} not found at {db_path}")
    return SwarmStore(db_path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="agent-swarm",
        description="Heterogeneous local coding-agent swarm with a shared message board and git worktrees.",
    )
    parser.add_argument("--config", type=Path, default=None, help="Explicit path to config.toml")
    parser.add_argument("--auto", action="store_true", help="Auto-discover local CLI profiles")
    parser.add_argument(
        "--state-dir", type=Path, default=None, help="Override swarm state directory"
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)

    p_start = sub.add_parser("start", help="Create a new swarm and launch the coordinator")
    p_start.add_argument("goal", help="Initial goal posted to @coordinator")
    p_start.add_argument("--coordinator", default=None, help="Profile name for coordinator")
    p_start.add_argument("--model", default="", help="Optional model override for coordinator")
    p_start.add_argument("--effort", default="", help="Optional effort override for coordinator")
    p_start.add_argument("--dir", type=Path, default=Path.cwd(), help="Target repository directory")
    p_start.add_argument("--title", default="", help="Short swarm title")
    p_start.add_argument("--no-tui", action="store_true", help="Create swarm without launching TUI")

    p_watch = sub.add_parser("watch", help="Open live TUI dashboard (and run scheduler)")
    p_watch.add_argument("swarm_id", nargs="?", default=None, help="Swarm ID (default: latest)")
    p_watch.add_argument("--readonly", action="store_true", help="Watch only, do not run scheduler")

    p_run = sub.add_parser("run", help="Run the swarm scheduler headlessly without TUI")
    p_run.add_argument("swarm_id", nargs="?", default=None, help="Swarm ID (default: latest)")

    sub.add_parser("list", help="List swarms and their status")
    sub.add_parser("profiles", help="List configured or auto-discovered agent profiles")

    p_post = sub.add_parser("post", help="Post a message to the shared board")
    p_post.add_argument("body", help="Message body (put @name mentions at the very start)")
    p_post.add_argument(
        "--to", action="append", default=[], help="Explicit target member(s), comma-separated"
    )
    p_post.add_argument("--swarm", default=None, help="Swarm ID (default: $SWARM_ID)")
    p_post.add_argument(
        "--as", dest="author", default=None, help="Author name (default: $SWARM_MEMBER or human)"
    )

    p_add = sub.add_parser("add", help="Add a worker to the swarm and post its initial brief")
    p_add.add_argument("name", help="Worker roster name (lowercase a-z0-9-_)")
    p_add.add_argument(
        "--profile", required=True, help="Agent profile name (e.g. codex-wcy, claude-ccswitch)"
    )
    p_add.add_argument("--model", default="", help="Optional model override")
    p_add.add_argument("--effort", default="", help="Optional reasoning effort override")
    p_add.add_argument(
        "--workspace",
        choices=("inherit", "worktree"),
        default="inherit",
        help="inherit (shared workspace) or worktree (isolated git worktree)",
    )
    p_add.add_argument(
        "--brief", required=True, help="Worker assignment (ownership + done criteria)"
    )
    p_add.add_argument("--swarm", default=None, help="Swarm ID (default: $SWARM_ID)")
    p_add.add_argument(
        "--as", dest="author", default=None, help="Brief author (default: $SWARM_MEMBER or human)"
    )

    p_status = sub.add_parser("status", help="Show swarm roster and states")
    p_status.add_argument("--swarm", default=None, help="Swarm ID")

    p_board = sub.add_parser("board", help="Print shared message board posts")
    p_board.add_argument("--swarm", default=None, help="Swarm ID")
    p_board.add_argument("--since", type=int, default=0, help="Show posts after this post ID")
    p_board.add_argument("--limit", type=int, default=None, help="Limit number of recent posts")

    p_model = sub.add_parser("model", help="Switch model/effort on a waiting member")
    p_model.add_argument("name", help="Member name")
    p_model.add_argument("--model", default=None, help="New model name")
    p_model.add_argument("--effort", default=None, help="New reasoning effort")
    p_model.add_argument(
        "--profile", default=None, help="Optional new profile (resets session if runtime changes)"
    )
    p_model.add_argument("--swarm", default=None, help="Swarm ID")

    p_kill = sub.add_parser(
        "kill", help="Permanently retire a worker, clean worktree & ephemeral session"
    )
    p_kill.add_argument("name", help="Worker name")
    p_kill.add_argument(
        "--force", action="store_true", help="Force removal even if worktree has unmerged changes"
    )
    p_kill.add_argument("--keep-session", action="store_true", help="Keep underlying CLI session")
    p_kill.add_argument("--swarm", default=None, help="Swarm ID")

    p_close = sub.add_parser(
        "close", help="Close swarm, retire remaining members, keep board archive"
    )
    p_close.add_argument("swarm_id", nargs="?", default=None, help="Swarm ID")
    p_close.add_argument("--force", action="store_true", help="Force worktree cleanup")
    p_close.add_argument(
        "--keep-sessions", action="store_true", help="Keep underlying CLI sessions"
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    state_dir = args.state_dir if args.state_dir is not None else default_state_dir()
    profiles, default_coord = resolve_profiles(config_path=args.config, auto=args.auto)

    if args.command == "profiles":
        if not profiles:
            print("No profiles configured or discovered.", file=sys.stderr)
            return 1
        for spec in profiles.values():
            marker = " (default coordinator)" if spec.name == default_coord else ""
            print(f"{spec.name:20s} runtime={spec.runtime:12s} cmd={spec.command}{marker}")
        return 0

    if args.command == "list":
        swarms_root = state_dir / "swarms"
        if not swarms_root.is_dir():
            print("No swarms found.")
            return 0
        dbs = sorted(
            swarms_root.glob("*/board.sqlite"),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        if not dbs:
            print("No swarms found.")
            return 0
        for db in dbs:
            store = SwarmStore(db)
            swarm = store.get_swarm()
            members = store.list_members(include_killed=False)
            print(f"{swarm.swarm_id}  [{swarm.status}]  members={len(members)}  {swarm.title}")
        return 0

    if args.command == "start":
        coord_name = args.coordinator or default_coord
        if not coord_name or coord_name not in profiles:
            available = ", ".join(sorted(profiles)) or "(none)"
            print(
                f"agent-swarm: coordinator profile {coord_name!r} not found. Available: {available}",
                file=sys.stderr,
            )
            return 1
        coord_profile = profiles[coord_name]
        target_dir = args.dir.expanduser().resolve()
        repo_root = find_git_root(target_dir) or target_dir
        swarm_id = generate_swarm_id()
        db_path = _swarm_dir(state_dir, swarm_id) / "board.sqlite"
        title = args.title.strip() or (args.goal.strip().splitlines()[0][:60])

        store = SwarmStore(db_path)
        store.init_swarm(swarm_id=swarm_id, title=title, goal=args.goal, repo_root=repo_root)
        store.add_member(
            name="coordinator",
            role="coordinator",
            profile=coord_profile.name,
            runtime=coord_profile.runtime,
            model=args.model or coord_profile.default_model,
            effort=args.effort or coord_profile.default_effort,
            workspace_mode="inherit",
            workdir=target_dir,
        )
        store.add_post(
            author="human", explicit_to=("coordinator",), body=f"@coordinator {args.goal}"
        )
        print(f"Created swarm {swarm_id} (coordinator={coord_profile.name}, repo={repo_root})")
        if args.no_tui:
            return 0
        app = SwarmWatchApp(store=store, profiles=profiles, run_scheduler=True)
        app.run()
        return 0

    if args.command == "watch":
        store = _resolve_store(args.swarm_id, state_dir)
        app = SwarmWatchApp(store=store, profiles=profiles, run_scheduler=not args.readonly)
        app.run()
        return 0

    if args.command == "run":
        store = _resolve_store(args.swarm_id, state_dir)
        scheduler = SwarmScheduler(store=store, profiles=profiles)
        try:
            asyncio.run(scheduler.run_forever())
        except KeyboardInterrupt:
            pass
        return 0

    if args.command == "post":
        store = _resolve_store(args.swarm, state_dir)
        author = args.author or os.environ.get("SWARM_MEMBER") or "human"
        post = store.add_post(author=author, body=args.body, explicit_to=args.to)
        mentions = ", ".join(f"@{m}" for m in post.mentions) or "(none)"
        print(f"Posted #{post.post_id} as {post.author} -> {mentions}")
        return 0

    if args.command == "add":
        store = _resolve_store(args.swarm, state_dir)
        worker_name = validate_member_name(args.name)
        if store.get_member(worker_name) is not None:
            print(f"agent-swarm: member {worker_name!r} already exists", file=sys.stderr)
            return 1
        if args.profile not in profiles:
            available = ", ".join(sorted(profiles)) or "(none)"
            print(
                f"agent-swarm: unknown profile {args.profile!r}. Available: {available}",
                file=sys.stderr,
            )
            return 1
        spec = profiles[args.profile]
        swarm = store.get_swarm()
        branch = ""
        workdir = swarm.repo_root
        if args.workspace == "worktree":
            worktrees_dir = _swarm_dir(state_dir, swarm.swarm_id) / "worktrees"
            workdir, branch = create_worktree(
                repo_root=swarm.repo_root,
                worktrees_dir=worktrees_dir,
                swarm_id=swarm.swarm_id,
                member_name=worker_name,
            )
        store.add_member(
            name=worker_name,
            role="worker",
            profile=spec.name,
            runtime=spec.runtime,
            model=args.model or spec.default_model,
            effort=args.effort or spec.default_effort,
            workspace_mode=args.workspace,
            workdir=workdir,
            branch=branch,
        )
        author = args.author or os.environ.get("SWARM_MEMBER") or "human"
        post = store.add_post(
            author=author,
            explicit_to=(worker_name,),
            body=f"@{worker_name} {args.brief}",
        )
        print(
            f"Added {worker_name} ({spec.name}, workspace={args.workspace}, dir={workdir}); "
            f"posted brief #{post.post_id}"
        )
        return 0

    if args.command == "status":
        store = _resolve_store(args.swarm, state_dir)
        swarm = store.get_swarm()
        print(f"Swarm {swarm.swarm_id} [{swarm.status}]: {swarm.title}")
        print(f"Repo: {swarm.repo_root}")
        for m in store.list_members(include_killed=True):
            model_part = f" model={m.model}" if m.model else ""
            effort_part = f" effort={m.effort}" if m.effort else ""
            wt_part = f" branch={m.branch}" if m.branch else ""
            print(
                f"  - {m.name:16s} [{m.state:7s}] profile={m.profile}{model_part}{effort_part}{wt_part}"
            )
        return 0

    if args.command == "board":
        store = _resolve_store(args.swarm, state_dir)
        posts = store.list_posts(since_id=args.since, limit=args.limit)
        for post in posts:
            mentions = " -> " + " ".join(f"@{m}" for m in post.mentions) if post.mentions else ""
            print(f"[#{post.post_id} {post.format_time()} {post.author}{mentions}]\n{post.body}\n")
        return 0

    if args.command == "model":
        store = _resolve_store(args.swarm, state_dir)
        member = store.get_member(args.name)
        if member is None:
            print(f"agent-swarm: unknown member {args.name!r}", file=sys.stderr)
            return 1
        if member.state != "waiting":
            print(
                f"agent-swarm: member {member.name!r} is {member.state}; wait until it is waiting",
                file=sys.stderr,
            )
            return 1
        new_profile = member.profile
        new_runtime = member.runtime
        reset_session = False
        if args.profile:
            if args.profile not in profiles:
                print(f"agent-swarm: unknown profile {args.profile!r}", file=sys.stderr)
                return 1
            spec = profiles[args.profile]
            new_profile = spec.name
            new_runtime = spec.runtime
            reset_session = spec.runtime != member.runtime or spec.name != member.profile
        updated = store.update_member_model(
            member.name,
            model=args.model,
            effort=args.effort,
            profile=new_profile,
            runtime=new_runtime,
            reset_session=reset_session,
        )
        store.add_post(
            author="system",
            kind="system",
            body=(
                f"Switched `{updated.name}` to profile={updated.profile} "
                f"model={updated.model or '(default)'} effort={updated.effort or '(default)'}"
                + (" (new session)" if reset_session else " (kept session)")
            ),
        )
        print(
            f"Updated {updated.name}: profile={updated.profile} model={updated.model} effort={updated.effort}"
        )
        return 0

    if args.command == "kill":
        store = _resolve_store(args.swarm, state_dir)
        notes = kill_member(
            store=store,
            profiles=profiles,
            name=args.name,
            force=args.force,
            keep_session=args.keep_session,
        )
        print(f"Killed {args.name}: {'; '.join(notes) or 'ok'}")
        return 0

    if args.command == "close":
        store = _resolve_store(args.swarm_id, state_dir)
        for member in store.list_members(include_killed=False):
            kill_member(
                store=store,
                profiles=profiles,
                name=member.name,
                force=args.force,
                keep_session=args.keep_sessions,
            )
        store.set_swarm_status("closed")
        swarm = store.get_swarm()
        print(f"Closed swarm {swarm.swarm_id}; board archive retained at {swarm.db_path}")
        return 0

    return 0
