from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from agent_swarm.worktree import check_worktree_safety, create_worktree, remove_worktree


class WorktreeTests(unittest.TestCase):
    def test_create_protect_unmerged_and_remove_worktree(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-b", "dev"], cwd=repo, check=True, capture_output=True)
            subprocess.run(
                ["git", "config", "user.email", "test@example.com"], cwd=repo, check=True
            )
            subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)
            (repo / "a.txt").write_text("hello\n", encoding="utf-8")
            subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True)
            subprocess.run(
                ["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True
            )

            wt_path, branch = create_worktree(
                repo_root=repo,
                worktrees_dir=root / "worktrees",
                swarm_id="s1",
                member_name="coder",
            )
            self.assertTrue(wt_path.is_dir())
            self.assertEqual(branch, "swarm/s1/coder")

            # Make an unmerged commit in the worktree.
            (wt_path / "b.txt").write_text("change\n", encoding="utf-8")
            subprocess.run(["git", "add", "b.txt"], cwd=wt_path, check=True)
            subprocess.run(
                ["git", "commit", "-m", "work"], cwd=wt_path, check=True, capture_output=True
            )

            reasons = check_worktree_safety(repo, wt_path, branch)
            self.assertTrue(any("unmerged commit" in r for r in reasons))
            with self.assertRaises(RuntimeError):
                remove_worktree(repo_root=repo, worktree_path=wt_path, branch=branch, force=False)

            # Force removal succeeds cleanly.
            remove_worktree(repo_root=repo, worktree_path=wt_path, branch=branch, force=True)
            self.assertFalse(wt_path.exists())


if __name__ == "__main__":
    unittest.main()
