"""Extension point for verifier-driven learning loops.

This module intentionally defines only the contract. DreamMem can store failures
and validated rules, but it does not yet generate and test hypotheses on its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from .models import Note, Proposal


@dataclass(frozen=True)
class Feedback:
    """External task feedback that may drive a future learning iteration."""

    session_id: str
    event_id: str
    outcome: Literal["success", "failure"]
    details: str = ""
    evidence: tuple[str, ...] = field(default_factory=tuple)


class LearningLoop(Protocol):
    """Turn external feedback into a reviewable memory proposal."""

    def step(
        self,
        feedback: Feedback,
        notes: list[Note],
        transcripts: dict[str, list[dict]],
    ) -> Proposal:
        """Build a hypothesis, test it, and propose confirmed corrections."""
        ...


# TODO: Connect a task grader and implement failure -> hypothesis -> experiment
# -> validated rule. A future implementation must return a Proposal rather than
# writing live memory directly, and must cite the feedback and test events.
