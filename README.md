# agent-swarm

Heterogeneous local coding-agent swarm orchestrator combining **Codex**, **Claude Code**, and **Antigravity CLI** (`agy`) via native headless CLI resume, a shared SQLite WAL message board, leading `@mention` event-driven wakeups, and isolated Git worktrees.

## Design Principles

- **Swarm-scoped first-class members**: Every member has a roster name, state (`working` / `waiting` / `killed`), model/effort, and workspace. Anyone—coordinator, peer, or human—can address any member on the shared board.
- **Zero-cost sleeping (`waiting`)**: Each turn runs the native CLI (`codex exec`, `claude -p`, `agy -p`) and exits when done, preserving context on disk via `session_id` and waking up with incremental unread board posts only when mentioned.
- **Leading `@mention` routing**: Only contiguous `@name` tokens at the **very start** of a post (plus explicit `--to`) trigger wakeups, so mid-sentence emails, `@dataclass`, or `@types/node` never cause false wakeups.
- **Read/write workspace separation**: Authors get isolated Git worktrees (`--workspace worktree`); readers/reviewers/verifiers share the repository (`--workspace inherit`).
- **Clean teardown**: `kill` / `close` protects unmerged worktrees (unless `--force`), removes worktrees, reclaims underlying ephemeral CLI sessions (`codex delete --force`, Claude transcript cleanup, `agy conversations clean --yes`), and keeps the lightweight SQLite message board as the permanent archive.

## Usage

```sh
# List configured or auto-discovered profiles
agent-swarm profiles

# Start a new swarm with live Textual dashboard + event scheduler
agent-swarm start --coordinator antigravity "Implement feature X and verify tests"

# Inside a swarm (SWARM_ID / SWARM_MEMBER / SWARM_DB are injected automatically):
agent-swarm add coder --profile codex-wcy --workspace worktree --brief "Implement module Y and commit on your branch"
agent-swarm post "@coder Please also add edge-case tests"
agent-swarm status
agent-swarm board
agent-swarm kill coder
agent-swarm close
```

## Configuration (`~/.config/agent-swarm/config.toml`)

```toml
default_coordinator = "antigravity"

[[profiles]]
name = "codex-wcy"
runtime = "codex"
command = "/home/nemo/.nix-profile/bin/codex-wcy"
home_path = "/home/nemo/.codex-wcy"

[[profiles]]
name = "claude-ccswitch"
runtime = "claude"
command = "/home/nemo/.nix-profile/bin/claude-ccswitch"
home_path = "/home/nemo/.claude-ccswitch"

[[profiles]]
name = "antigravity"
runtime = "antigravity"
command = "/home/nemo/.nix-profile/bin/agy"
```
