from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.rule import Rule
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Footer, Input, Static

from agent_swarm.models import MemberRecord, PostRecord, ProfileSpec, RuntimeKind, SwarmRecord
from agent_swarm.runtimes import AgentRuntime, get_runtime
from agent_swarm.scheduler import SwarmScheduler
from agent_swarm.store import SwarmStore


def _render_roster(swarm: SwarmRecord, members: list[MemberRecord]) -> RenderableType:
    header = Text()
    header.append(f"{swarm.title}\n", style="bold")
    header.append(f"ID: {swarm.swarm_id}\n", style="dim")
    header.append(
        f"Status: {swarm.status}\n", style="bold green" if swarm.status == "active" else "dim"
    )
    header.append(f"Repo: {swarm.repo_root}\n", style="dim")

    body = Text()
    for m in members:
        if m.state == "working":
            dot, style = "●", "bold yellow"
        elif m.state == "waiting":
            dot, style = "○", "green"
        else:
            dot, style = "×", "dim red"
        body.append(f"{dot} {m.name}", style=style)
        body.append(f" [{m.state}]\n", style="dim")
        model_info = f" ({m.model})" if m.model else ""
        body.append(
            f"  {m.profile}{model_info}\n", style="cyan" if m.role == "coordinator" else "dim"
        )
        if m.workspace_mode == "worktree":
            body.append(f"  wt: {m.branch}\n", style="dim italic")
    return Group(
        Panel(header, title="Swarm", border_style="cyan"),
        Panel(body, title="Roster", border_style="blue"),
    )


def _render_board(posts: list[PostRecord]) -> RenderableType:
    if not posts:
        return Text("No posts on the board yet.", style="dim italic")

    parts: list[RenderableType] = []
    for idx, post in enumerate(posts):
        if idx > 0:
            parts.append(Rule(style="dim"))
        header = Text()
        header.append(f"#{post.post_id} ", style="dim")
        header.append(f"{post.format_time()} ", style="dim")
        author_style = {
            "human": "bold green",
            "coordinator": "bold cyan",
            "system": "bold red",
        }.get(post.author, "bold magenta")
        header.append(post.author, style=author_style)
        if post.mentions:
            header.append(" -> ", style="dim")
            header.append(" ".join(f"@{m}" for m in post.mentions), style="bold yellow")
        parts.append(header)
        parts.append(Text(post.body))
    return Group(*parts)


class SwarmWatchApp(App[None]):
    """Live Textual dashboard for watching and participating in an agent-swarm."""

    TITLE = "agent-swarm"

    CSS = """
    Screen {
        layout: vertical;
    }
    #body-split {
        height: 1fr;
    }
    #roster-pane {
        width: 34;
        min-width: 28;
        height: 1fr;
        padding: 0 1;
        border-right: solid $primary-background;
    }
    #board-scroll {
        width: 1fr;
        height: 1fr;
        padding: 0 1;
    }
    #composer-bar {
        height: auto;
        padding: 0 1 1 1;
        background: $surface;
        border-top: solid $primary-background;
    }
    """

    BINDINGS = [
        Binding("ctrl+r", "refresh_view", "Refresh", priority=True),
        Binding("pageup", "board_up", "Scroll ↑", show=False, priority=True),
        Binding("pagedown", "board_down", "Scroll ↓", show=False, priority=True),
        Binding("ctrl+q", "quit_app", "Quit", priority=True),
    ]

    def __init__(
        self,
        *,
        store: SwarmStore,
        profiles: Mapping[str, ProfileSpec],
        run_scheduler: bool = True,
        poll_interval: float = 0.25,
        turn_timeout: float | None = 1800.0,
        runtime_factory: Callable[[RuntimeKind], AgentRuntime] = get_runtime,
    ) -> None:
        super().__init__()
        self.store = store
        self.profiles = dict(profiles)
        self._run_scheduler = run_scheduler
        self._last_seen_post_id = 0
        self._scheduler = SwarmScheduler(
            store=store,
            profiles=profiles,
            poll_interval=poll_interval,
            turn_timeout=turn_timeout,
            runtime_factory=runtime_factory,
            on_update=self._schedule_refresh,
        )
        self._scheduler_task: asyncio.Task[None] | None = None

    def compose(self) -> ComposeResult:
        with Horizontal(id="body-split"):
            with VerticalScroll(id="roster-pane"):
                yield Static("", id="roster-content")
            with VerticalScroll(id="board-scroll"):
                yield Static("", id="board-content")
        with Vertical(id="composer-bar"):
            yield Input(
                placeholder="Post as human (start with @worker or leave bare to notify @coordinator)…",
                id="human-input",
            )
        yield Footer()

    def on_mount(self) -> None:
        self._refresh_ui(scroll_bottom=True)
        self.query_one("#human-input", Input).focus()
        if self._run_scheduler:
            self._scheduler_task = asyncio.create_task(self._scheduler.run_forever())
        self.set_interval(0.5, self._poll_refresh)

    def _schedule_refresh(self) -> None:
        try:
            self.call_later(self._poll_refresh)
        except Exception:
            pass

    def _poll_refresh(self) -> None:
        latest = self.store.latest_post_id()
        scroll = latest > self._last_seen_post_id
        self._refresh_ui(scroll_bottom=scroll)

    def _refresh_ui(self, *, scroll_bottom: bool = False) -> None:
        swarm = self.store.get_swarm()
        members = self.store.list_members(include_killed=True)
        posts = self.store.list_posts(since_id=0)
        if posts:
            self._last_seen_post_id = posts[-1].post_id

        self.query_one("#roster-content", Static).update(_render_roster(swarm, members))
        self.query_one("#board-content", Static).update(_render_board(posts))
        if scroll_bottom:
            self.query_one("#board-scroll", VerticalScroll).scroll_end(animate=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "human-input":
            return
        text = event.value.strip()
        if not text:
            return
        event.input.value = ""
        # If human didn't start with an explicit @mention, address @coordinator by default.
        explicit_to = () if text.startswith("@") else ("coordinator",)
        self.store.add_post(author="human", body=text, explicit_to=explicit_to)
        self._refresh_ui(scroll_bottom=True)

    def action_refresh_view(self) -> None:
        self._refresh_ui(scroll_bottom=True)

    def action_board_up(self) -> None:
        self.query_one("#board-scroll", VerticalScroll).scroll_page_up(animate=False)

    def action_board_down(self) -> None:
        self.query_one("#board-scroll", VerticalScroll).scroll_page_down(animate=False)

    async def action_quit_app(self) -> None:
        self._scheduler.stop()
        if self._scheduler_task is not None:
            await self._scheduler_task
        self.exit()
