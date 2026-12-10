"""Shared resource lease helpers for tests."""

from __future__ import annotations


def lease_rule(**overrides: object) -> dict[str, object]:
    """A ``resource_lease`` rule locking ``edit_file`` on its ``path``, plus ``overrides``."""
    return {
        "type": "resource_lease",
        "tool": "edit_file",
        "key_arg": "path",
        "prefix": "file:",
        **overrides,
    }


class FakeClock:
    """Replaces ``time.time`` (see the ``clock`` fixture) so tests can step through TTLs."""

    def __init__(self) -> None:
        self.start = self.now = 1_000_000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    def at(self, offset: float) -> None:
        self.now = self.start + offset
