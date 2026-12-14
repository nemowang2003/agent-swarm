from __future__ import annotations

import re
from collections.abc import Iterable, Sequence

MEMBER_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
RESERVED_NAMES = frozenset({"all", "human", "system"})

_LEADING_MENTION_RE = re.compile(r"^@([a-z0-9][a-z0-9_-]{0,23})[,:，：;；]?$")


def validate_member_name(name: str, *, allow_coordinator: bool = False) -> str:
    cleaned = name.strip().lower()
    if not MEMBER_NAME_RE.match(cleaned):
        raise ValueError(
            f"invalid member name {name!r}: must match lowercase a-z, 0-9, '-' or '_' (1-24 chars)"
        )
    if cleaned in RESERVED_NAMES:
        raise ValueError(f"member name {cleaned!r} is reserved")
    if not allow_coordinator and (cleaned == "coordinator" or cleaned.startswith("coordinator-")):
        raise ValueError(f"member name {cleaned!r} is reserved for the coordinator")
    return cleaned


def parse_leading_mentions(
    body: str,
    *,
    known_names: Iterable[str],
    explicit_to: Sequence[str] = (),
) -> tuple[str, ...]:
    """Extract target mentions ONLY from explicit `--to` and leading `@name` tokens at the start of `body`.

    This guarantees mid-sentence `@dataclass`, email addresses, or `@types/node`
    never trigger accidental wakeups.
    """
    valid = {name.lower() for name in known_names} | {"all", "human"}
    ordered: list[str] = []
    seen: set[str] = set()

    def _add(target: str) -> None:
        normalized = target.strip().lstrip("@").lower()
        if normalized in valid and normalized not in seen:
            seen.add(normalized)
            ordered.append(normalized)

    for raw in explicit_to:
        for piece in raw.split(","):
            if piece.strip():
                _add(piece)

    # Scan only the contiguous leading @mention tokens at the start of the message.
    for token in body.lstrip().split():
        match = _LEADING_MENTION_RE.match(token.lower())
        if not match:
            break
        candidate = match.group(1)
        if candidate not in valid:
            break
        _add(candidate)

    return tuple(ordered)
