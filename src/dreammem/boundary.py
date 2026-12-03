"""Deterministic conversation boundaries for durable MemCells.

A MemCell is an immutable evidence slice, not a memory note. It groups the
events that belong to one agent turn so consolidation never has to guess
where one task ends and the next begins.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

DEFAULT_MAX_EVENTS = 40
DEFAULT_MAX_CHARS = 24000


@dataclass(frozen=True)
class CellSegment:
    events: list[dict]
    reason: str


@dataclass(frozen=True)
class Segmentation:
    cells: list[CellSegment]
    tail: list[dict]


class BoundaryOperator(Protocol):
    """Decide which buffered events form a closed MemCell."""

    def segment(self, events: list[dict], *, final: bool = False) -> Segmentation:
        ...


class TurnBoundaryDetector:
    """Close a cell when a new direct user turn follows agent activity.

    A turn starts with a user message. Consecutive user messages stay in the
    same cell, which avoids splitting a request that is clarified before the
    agent responds. A cell is also closed at a hard event or character limit.
    The trailing cell remains pending until ``final=True`` (the equivalent of
    EverOS's flush) or a later user turn closes it.
    """

    def __init__(
        self,
        *,
        max_events: int = DEFAULT_MAX_EVENTS,
        max_chars: int = DEFAULT_MAX_CHARS,
    ) -> None:
        if max_events < 1:
            raise ValueError("max_events must be at least 1")
        if max_chars < 1:
            raise ValueError("max_chars must be at least 1")
        self.max_events = max_events
        self.max_chars = max_chars

    def segment(self, events: list[dict], *, final: bool = False) -> Segmentation:
        cells: list[CellSegment] = []
        current: list[dict] = []
        chars = 0

        def close(cut_reason: str) -> None:
            nonlocal current, chars
            if current:
                cells.append(CellSegment(events=current, reason=cut_reason))
                current = []
                chars = 0

        for event in events:
            if not isinstance(event, dict) or not event.get("id"):
                raise ValueError("every MemCell event requires an id")
            if current and event.get("role") == "user" and _has_user(current) and _has_agent_activity(current):
                close("user-turn")
            current.append(event)
            chars += len(str(event.get("content", "")))
            if len(current) >= self.max_events:
                close("event-limit")
            elif chars >= self.max_chars:
                close("char-limit")

        if final:
            close("final")
        return Segmentation(cells=cells, tail=current)


def _has_agent_activity(events: list[dict]) -> bool:
    return any(event.get("role") in ("assistant", "tool") for event in events)


def _has_user(events: list[dict]) -> bool:
    return any(event.get("role") == "user" for event in events)


def create_boundary_operator() -> BoundaryOperator:
    """Return the default detector; model-backed rewriters can replace it."""

    return TurnBoundaryDetector()
