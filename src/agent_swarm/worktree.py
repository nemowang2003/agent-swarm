from __future__ import annotations

import subprocess
from pathlib import Path


def _run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )


def find_git_root(path: Path) -> Path | None:
    res = _run_git(path, "rev-parse", "--show-toplevel")
    if res.returncode == 0 and res.stdout.strip():
        return Path(res.stdout.strip()).resolve()
    return None


def create_worktree(
    *,
    repo_root: Path,
    worktrees_dir: Path,
    swarm_id: str,
    member_name: str,
) -> tuple[Path, str]:
    """Create an isolated git worktree on a dedicated swarm branch."""
    git_root = find_git_root(repo_root)
    if git_root is None:
        raise RuntimeError(f"{repo_root} is not inside a git repository; cannot create worktree")

    branch = f"swarm/{swarm_id}/{member_name}"
    worktree_path = (worktrees_dir / member_name).resolve()
    worktree_path.parent.mkdir(parents=True, exist_ok=True)

    res = _run_git(git_root, "worktree", "add", "-b", branch, str(worktree_path), "HEAD")
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()
        raise RuntimeError(f"git worktree add failed: {detail}")
    return worktree_path, branch


def check_worktree_safety(repo_root: Path, worktree_path: Path, branch: str) -> list[str]:
    """Return human-readable warnings if the worktree has uncommitted or unmerged work."""
    reasons: list[str] = []
    if worktree_path.is_dir():
        status = _run_git(worktree_path, "status", "--porcelain")
        if status.returncode == 0 and status.stdout.strip():
            reasons.append("worktree has uncommitted changes")
    git_root = find_git_root(repo_root)
    if git_root is not None and branch:
        ahead = _run_git(git_root, "rev-list", "--count", f"HEAD..{branch}")
        if ahead.returncode == 0:
            try:
                count = int(ahead.stdout.strip())
            except ValueError:
                count = 0
            if count > 0:
                reasons.append(f"branch {branch} has {count} unmerged commit(s)")
    return reasons


def remove_worktree(
    *,
    repo_root: Path,
    worktree_path: Path,
    branch: str,
    force: bool = False,
) -> None:
    """Remove a worker's git worktree and delete its swarm branch."""
    if not force:
        reasons = check_worktree_safety(repo_root, worktree_path, branch)
        if reasons:
            raise RuntimeError(
                "refusing to delete worktree ("
                + "; ".join(reasons)
                + "); merge first or pass --force"
            )

    git_root = find_git_root(repo_root)
    if git_root is None:
        return

    if worktree_path.exists():
        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.append(str(worktree_path))
        res = _run_git(git_root, *args)
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip()
            raise RuntimeError(f"git worktree remove failed: {detail}")

    if branch:
        delete_flag = "-D" if force else "-d"
        _run_git(git_root, "branch", delete_flag, branch)
