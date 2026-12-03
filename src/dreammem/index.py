"""Small injected index and SQLite-backed recall."""

from __future__ import annotations

from contextlib import closing
import json
from pathlib import Path
import re
import sqlite3

from .models import Note, RecallResult

MAX_INDEX_LINES = 200
MAX_INDEX_BYTES = 25 * 1024

_INDEX_HEADER = [
    "# DreamMem Index",
    "",
    "This file is a generated map, not the whole memory. Search before answering when needed.",
    "Only confirmed or unverified notes appear here; superseded notes remain on disk for audit.",
    "",
]


def render_memory_index(notes: list[Note]) -> str:
    """Render at most 200 lines and 25 KiB, including the header."""

    active = [note for note in notes if note.status != "superseded"]
    active.sort(
        key=lambda note: (note.salience, note.status == "confirmed", note.updated_at, note.id),
        reverse=True,
    )
    lines = list(_INDEX_HEADER)
    truncated = False
    for note in active:
        path = note.path or f"notes/{note.topic}/{note.id}.md"
        line = f"- [{note.kind}/{note.status}; salience={note.salience:.2f}] {note.summary} -> `{path}`"
        candidate = lines + [line]
        if len(candidate) > MAX_INDEX_LINES or len(("\n".join(candidate) + "\n").encode("utf-8")) > MAX_INDEX_BYTES:
            truncated = True
            break
        lines.append(line)
    if truncated:
        marker = "- Index truncated; run `dreammem recall <query>` to search the complete store."
        while len(lines) >= MAX_INDEX_LINES:
            lines.pop()
        while len(("\n".join(lines + [marker]) + "\n").encode("utf-8")) > MAX_INDEX_BYTES:
            lines.pop()
        lines.append(marker)
    text = "\n".join(lines) + "\n"
    assert len(lines) <= MAX_INDEX_LINES
    assert len(text.encode("utf-8")) <= MAX_INDEX_BYTES
    return text


class MemoryIndex:
    def __init__(self, database: Path):
        self.database = database
        self.fts_available = False

    @staticmethod
    def _documents(memory_root: Path, transcripts_root: Path | None = None) -> list[dict[str, str]]:
        documents: list[dict[str, str]] = []
        for path in sorted((memory_root / "notes").rglob("*.md")):
            note = Note.from_markdown(path, memory_root)
            documents.append({
                "path": note.path,
                "note_id": note.id,
                "kind": note.kind,
                "topic": note.topic,
                "status": note.status,
                "content": note.content,
            })
        for path in sorted((memory_root / "wiki").rglob("*.md")):
            documents.append({
                "path": path.relative_to(memory_root).as_posix(),
                "note_id": "",
                "kind": "wiki",
                "topic": path.parent.name,
                "status": "active",
                "content": path.read_text(encoding="utf-8"),
            })
        if transcripts_root:
            for path in sorted(transcripts_root.glob("*.jsonl")):
                for line in path.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    event = json.loads(line)
                    documents.append({
                        "path": f"transcripts/{path.stem}.jsonl#{event['id']}",
                        "note_id": str(event["id"]),
                        "kind": "transcript",
                        "topic": path.stem,
                        "status": "raw",
                        "content": f"{event.get('role', 'unknown')}: {event.get('content', '')}",
                    })
        return documents

    def rebuild(self, memory_root: Path, transcripts_root: Path | None = None) -> None:
        self.database.parent.mkdir(parents=True, exist_ok=True)
        documents = self._documents(memory_root, transcripts_root)
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute("DROP TABLE IF EXISTS documents_fts")
            connection.execute("DROP TABLE IF EXISTS documents")
            connection.execute(
                "CREATE TABLE documents ("
                "path TEXT PRIMARY KEY, note_id TEXT, kind TEXT, topic TEXT, status TEXT, content TEXT)"
            )
            connection.executemany(
                "INSERT INTO documents VALUES (:path, :note_id, :kind, :topic, :status, :content)",
                documents,
            )
            try:
                connection.execute(
                    "CREATE VIRTUAL TABLE documents_fts USING fts5(path UNINDEXED, content)"
                )
                connection.executemany(
                    "INSERT INTO documents_fts(path, content) VALUES (:path, :content)", documents
                )
                self.fts_available = True
            except sqlite3.OperationalError:
                self.fts_available = False

    @staticmethod
    def _terms(query: str) -> list[str]:
        terms = re.findall(r"[A-Za-z0-9_]+|[\u3400-\u9fff]+", query)
        return list(dict.fromkeys(term for term in terms if term))[:16]

    @staticmethod
    def _like(term: str) -> str:
        return "%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"

    def search(self, query: str, limit: int = 8) -> list[RecallResult]:
        terms = self._terms(query)
        if not terms:
            return []
        found: dict[str, RecallResult] = {}
        with closing(sqlite3.connect(self.database)) as connection:
            connection.row_factory = sqlite3.Row
            if self.fts_available:
                fts_query = " OR ".join('"' + term.replace('"', '""') + '"' for term in terms)
                try:
                    rows = connection.execute(
                        "SELECT d.path, d.kind, d.topic, d.status, d.content, "
                        "bm25(documents_fts) AS rank "
                        "FROM documents_fts JOIN documents d ON d.path = documents_fts.path "
                        "WHERE documents_fts MATCH ? AND d.status != 'superseded' "
                        "ORDER BY rank LIMIT ?",
                        (fts_query, limit * 3),
                    ).fetchall()
                    for row in rows:
                        rank = float(row["rank"])
                        found[row["path"]] = RecallResult(
                            path=row["path"], kind=row["kind"], topic=row["topic"],
                            status=row["status"], content=row["content"],
                            score=1.0 / (1.0 + max(rank, 0.0)),
                        )
                except sqlite3.OperationalError:
                    pass
            if len(found) < limit:
                clauses = " OR ".join("content LIKE ? ESCAPE '\\'" for _ in terms)
                rows = connection.execute(
                    f"SELECT path, kind, topic, status, content FROM documents "
                    f"WHERE status != 'superseded' AND ({clauses}) LIMIT ?",
                    (*[self._like(term) for term in terms], limit * 4),
                ).fetchall()
                for position, row in enumerate(rows):
                    if row["path"] not in found:
                        found[row["path"]] = RecallResult(
                            path=row["path"], kind=row["kind"], topic=row["topic"],
                            status=row["status"], content=row["content"],
                            score=0.001 / (position + 1),
                        )
        return sorted(found.values(), key=lambda result: result.score, reverse=True)[:limit]
