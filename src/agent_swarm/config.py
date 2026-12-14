from __future__ import annotations

import os
import shutil
import tomllib
from collections.abc import Mapping
from pathlib import Path

from agent_swarm.models import ProfileSpec, RuntimeKind


def default_config_path(env: Mapping[str, str] | None = None) -> Path:
    mapping = env if env is not None else os.environ
    xdg = mapping.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "agent-swarm" / "config.toml"


def default_state_dir(env: Mapping[str, str] | None = None) -> Path:
    mapping = env if env is not None else os.environ
    xdg = mapping.get("XDG_STATE_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".local" / "state"
    return base / "agent-swarm"


def load_config_profiles(config_path: Path) -> tuple[dict[str, ProfileSpec], str | None]:
    """Load declared profiles and optional default coordinator from config.toml."""
    data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    default_coord = data.get("default_coordinator")
    if not isinstance(default_coord, str) or not default_coord.strip():
        default_coord = None
    else:
        default_coord = default_coord.strip()

    raw_profiles = data.get("profiles")
    if not isinstance(raw_profiles, list):
        return {}, default_coord

    profiles: dict[str, ProfileSpec] = {}
    for entry in raw_profiles:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        runtime = entry.get("runtime")
        command = entry.get("command")
        if (
            not isinstance(name, str)
            or not name.strip()
            or runtime not in ("codex", "claude", "antigravity")
            or not isinstance(command, str)
            or not command.strip()
        ):
            continue
        raw_home = entry.get("home_path")
        home_path = (
            Path(raw_home).expanduser().resolve()
            if isinstance(raw_home, str) and raw_home.strip()
            else None
        )
        raw_env = entry.get("env")
        env_pairs: list[tuple[str, str]] = []
        if isinstance(raw_env, dict):
            for k, v in raw_env.items():
                if isinstance(k, str) and isinstance(v, str):
                    env_pairs.append((k, v))
        default_model = entry.get("default_model")
        default_effort = entry.get("default_effort")
        spec = ProfileSpec(
            name=name.strip(),
            runtime=runtime,
            command=command.strip(),
            home_path=home_path,
            default_model=default_model.strip() if isinstance(default_model, str) else "",
            default_effort=default_effort.strip() if isinstance(default_effort, str) else "",
            env=tuple(sorted(env_pairs)),
        )
        profiles[spec.name] = spec

    return profiles, default_coord


def _infer_name(prefix: str, path: Path) -> str:
    base = path.name
    if base == f".{prefix}":
        return f"{prefix}-default"
    if base.startswith(f".{prefix}-"):
        return f"{prefix}-{base[len(prefix) + 2 :]}"
    return f"{prefix}-{base.lstrip('.')}"


def _infer_command(runtime: RuntimeKind, suffix: str) -> str:
    if runtime == "codex":
        if suffix in ("default", "openai"):
            return "codex"
        candidate = f"codex-{suffix}"
        return candidate if shutil.which(candidate) else "codex"
    if runtime == "claude":
        if suffix in ("default", "anthropic"):
            return "claude"
        candidate = f"claude-{suffix}"
        return candidate if shutil.which(candidate) else "claude"
    return "agy"


def discover_auto_profiles(
    home_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, ProfileSpec]:
    """Auto-discover Codex, Claude, and Antigravity profiles on the local machine."""
    root = (home_dir if home_dir is not None else Path.home()).expanduser()
    mapping = env if env is not None else os.environ
    profiles: dict[str, ProfileSpec] = {}

    codex_paths: list[Path] = []
    if env_codex := mapping.get("CODEX_HOME"):
        codex_paths.append(Path(env_codex).expanduser())
    if root.is_dir():
        codex_paths.append(root / ".codex")
        codex_paths.extend(sorted(root.glob(".codex-*")))
    for path in codex_paths:
        if path.is_dir() and (
            (path / "state_5.sqlite").is_file()
            or (path / "sessions").is_dir()
            or (path / "config.toml").is_file()
        ):
            resolved = path.resolve()
            name = _infer_name("codex", resolved)
            suffix = name.removeprefix("codex-")
            profiles.setdefault(
                name,
                ProfileSpec(
                    name=name,
                    runtime="codex",
                    command=_infer_command("codex", suffix),
                    home_path=resolved,
                ),
            )

    claude_paths: list[Path] = []
    if env_claude := mapping.get("CLAUDE_CONFIG_DIR"):
        claude_paths.append(Path(env_claude).expanduser())
    if root.is_dir():
        claude_paths.append(root / ".claude")
        claude_paths.extend(sorted(root.glob(".claude-*")))
    for path in claude_paths:
        if path.is_dir() and ((path / "projects").is_dir() or (path / "settings.json").is_file()):
            resolved = path.resolve()
            name = _infer_name("claude", resolved)
            suffix = name.removeprefix("claude-")
            profiles.setdefault(
                name,
                ProfileSpec(
                    name=name,
                    runtime="claude",
                    command=_infer_command("claude", suffix),
                    home_path=resolved,
                ),
            )

    if shutil.which("agy"):
        profiles["antigravity"] = ProfileSpec(
            name="antigravity",
            runtime="antigravity",
            command="agy",
            home_path=None,
        )

    return profiles


def resolve_profiles(
    *,
    config_path: Path | None = None,
    auto: bool = False,
    home_dir: Path | None = None,
    env: Mapping[str, str] | None = None,
) -> tuple[dict[str, ProfileSpec], str | None]:
    if not auto:
        cfg = config_path if config_path is not None else default_config_path(env)
        if cfg.is_file():
            loaded, default_coord = load_config_profiles(cfg)
            if loaded:
                return loaded, default_coord
    profiles = discover_auto_profiles(home_dir=home_dir, env=env)
    default_coord = "antigravity" if "antigravity" in profiles else next(iter(profiles), None)
    return profiles, default_coord
