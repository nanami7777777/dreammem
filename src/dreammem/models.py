"""Core data models and Markdown serialization."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import unicodedata
from uuid import uuid4

KINDS = ("fact", "preference", "decision", "rule", "failure", "reference")
STATUSES = ("confirmed", "unverified", "superseded")


def utc_now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex[:12]}"


def slugify(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).strip().lower()
    value = re.sub(r"[^\w-]+", "-", value, flags=re.UNICODE)
    value = re.sub(r"-+", "-", value).strip("-_")
    return (value or "general")[:64]


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@dataclass
class Note:
    """A durable memory note with provenance.

    path is relative to the memory directory and is not stored in front matter.
    """

    content: str
    kind: str = "fact"
    topic: str = "general"
    status: str = "unverified"
    salience: float = 0.5
    id: str = field(default_factory=lambda: new_id("note"))
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    session_ids: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    memcell_ids: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    supersedes: list[str] = field(default_factory=list)
    path: str = ""

    def __post_init__(self) -> None:
        self.content = self.content.strip()
        self.topic = slugify(self.topic)
        if not self.content:
            raise ValueError("memory content cannot be empty")
        if self.kind not in KINDS:
            raise ValueError(f"unsupported memory kind: {self.kind}")
        if self.status not in STATUSES:
            raise ValueError(f"unsupported memory status: {self.status}")
        self.salience = float(self.salience)
        if not 0.0 <= self.salience <= 1.0:
            raise ValueError("memory salience must be between 0 and 1")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", self.id):
            raise ValueError(f"unsafe memory id: {self.id}")
        self.session_ids = sorted({str(item) for item in self.session_ids if item})
        self.evidence = sorted({str(item) for item in self.evidence if item})
        self.memcell_ids = sorted({str(item) for item in self.memcell_ids if item})
        for cell_id in self.memcell_ids:
            if not re.fullmatch(r"mc_[A-Za-z0-9_-]+", cell_id):
                raise ValueError(f"unsafe MemCell id: {cell_id}")
        self.tags = sorted({slugify(str(item)) for item in self.tags if item})
        self.supersedes = sorted({str(item) for item in self.supersedes if item and item != self.id})

    @property
    def summary(self) -> str:
        text = re.sub(r"\s+", " ", self.content).strip()
        return text if len(text) <= 120 else text[:117] + "..."

    def to_markdown(self) -> str:
        metadata = {
            "id": self.id,
            "kind": self.kind,
            "topic": self.topic,
            "status": self.status,
            "salience": self.salience,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "session_ids": self.session_ids,
            "evidence": self.evidence,
            "memcell_ids": self.memcell_ids,
            "tags": self.tags,
            "supersedes": self.supersedes,
        }
        front_matter = "\n".join(f"{key}: {_json(value)}" for key, value in metadata.items())
        return f"---\n{front_matter}\n---\n\n{self.content}\n"

    @classmethod
    def from_markdown(cls, path: Path, memory_root: Path | None = None) -> "Note":
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            raise ValueError(f"{path}: missing front matter")
        try:
            _, raw_metadata, content = text.split("---", 2)
        except ValueError as exc:
            raise ValueError(f"{path}: malformed front matter") from exc
        metadata: dict[str, object] = {}
        for line in raw_metadata.strip().splitlines():
            key, separator, value = line.partition(":")
            if not separator:
                raise ValueError(f"{path}: malformed metadata line: {line}")
            try:
                metadata[key.strip()] = json.loads(value.strip())
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}: invalid metadata value for {key}") from exc
        relative = path.relative_to(memory_root).as_posix() if memory_root else ""
        return cls(
            id=str(metadata["id"]),
            kind=str(metadata.get("kind", "fact")),
            topic=str(metadata.get("topic", "general")),
            status=str(metadata.get("status", "unverified")),
            salience=float(metadata.get("salience", 0.5)),
            content=content.strip(),
            created_at=str(metadata.get("created_at", utc_now())),
            updated_at=str(metadata.get("updated_at", utc_now())),
            session_ids=list(metadata.get("session_ids", [])),
            evidence=list(metadata.get("evidence", [])),
            memcell_ids=list(metadata.get("memcell_ids", [])),
            tags=list(metadata.get("tags", [])),
            supersedes=list(metadata.get("supersedes", [])),
            path=relative,
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "kind": self.kind,
            "topic": self.topic,
            "status": self.status,
            "content": self.content,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "session_ids": self.session_ids,
            "evidence": self.evidence,
            "memcell_ids": self.memcell_ids,
            "tags": self.tags,
            "supersedes": self.supersedes,
            "path": self.path,
        }


@dataclass(frozen=True)
class MemCell:
    """One closed, immutable evidence slice cut from a session transcript."""

    id: str
    session_id: str
    event_ids: list[str]
    started_at: str
    ended_at: str
    cut_reason: str
    content_hash: str
    created_at: str

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "session_id": self.session_id,
            "event_ids": self.event_ids,
            "event_count": len(self.event_ids),
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "cut_reason": self.cut_reason,
            "content_hash": self.content_hash,
            "created_at": self.created_at,
        }


@dataclass
class Proposal:
    """Validated changes produced by a consolidator; applied by the store policy."""

    upserts: list[Note] = field(default_factory=list)
    wiki: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, object]:
        return {
            "upserts": [note.to_dict() for note in self.upserts],
            "wiki": self.wiki,
        }


@dataclass
class RecallResult:
    path: str
    kind: str
    topic: str
    status: str
    content: str
    score: float

    def to_dict(self, include_content: bool = False) -> dict[str, object]:
        result: dict[str, object] = {
            "path": self.path,
            "kind": self.kind,
            "topic": self.topic,
            "status": self.status,
            "summary": re.sub(r"\s+", " ", self.content).strip()[:180],
            "score": round(self.score, 6),
        }
        if include_content:
            result["content"] = self.content
        return result
