from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from textual.widgets import Input

from agent_swarm.models import ProfileSpec
from agent_swarm.store import SwarmStore
from agent_swarm.tui import SwarmWatchApp


class TuiTests(unittest.IsolatedAsyncioTestCase):
    async def test_human_can_post_from_tui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = SwarmStore(root / "board.sqlite")
            store.init_swarm(swarm_id="s-tui", title="TUI Test", goal="Check UI", repo_root=root)
            store.add_member(
                name="coordinator",
                role="coordinator",
                profile="antigravity",
                runtime="antigravity",
                workdir=root,
            )
            profiles = {
                "antigravity": ProfileSpec(name="antigravity", runtime="antigravity", command="agy")
            }
            app = SwarmWatchApp(store=store, profiles=profiles, run_scheduler=False)
            async with app.run_test() as pilot:
                await pilot.pause()
                inp = app.query_one("#human-input", Input)
                inp.value = "Please start"
                await pilot.press("enter")
                await pilot.pause()

            posts = store.list_posts()
            self.assertEqual(len(posts), 1)
            self.assertEqual(posts[0].author, "human")
            self.assertEqual(posts[0].mentions, ("coordinator",))


if __name__ == "__main__":
    unittest.main()
