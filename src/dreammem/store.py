"""Local storage, reviewable dreaming, versions, and rollback."""

from __future__ import annotations

from contextlib import closing, contextmanager
import difflib
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import sqlite3
import tempfile
import time
from typing import Iterator
from uuid import uuid4

from .boundary import BoundaryOperator, create_boundary_operator
from .index import MAX_INDEX_BYTES, MAX_INDEX_LINES, MemoryIndex, render_memory_index
from .models import MemCell, Note, Proposal, RecallResult, new_id, slugify, utc_now


class DreamMemError(RuntimeError):
    pass


class ConflictError(DreamMemError):
    pass


class NotFoundError(DreamMemError):
    pass


def _json_dump(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".tmp-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _hash_event(event: dict) -> str:
    encoded = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class Store:
    def __init__(self, root: str | Path):
        self.root = Path(root).expanduser().resolve()
        self.memory = self.root / "memory"
        self.notes = self.memory / "notes"
        self.wiki = self.memory / "wiki"
        self.transcripts = self.root / "transcripts"
        self.versions = self.root / "versions"
        self.staging = self.root / "staging"
        self.config_path = self.root / "config.json"
        self.state_path = self.root / "state.json"
        self.database = self.root / "index.sqlite3"
        self.memcells_database = self.root / "memcells.sqlite3"

    @property
    def initialized(self) -> bool:
        return self.config_path.is_file()

    def _require_init(self) -> None:
        if not self.initialized:
            raise DreamMemError(f"not initialized: {self.root}; run `dreammem init` first")

    @contextmanager
    def _lock(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        lock_path = self.root / ".lock"
        deadline = time.monotonic() + 5
        while True:
            try:
                descriptor = os.open(lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                with os.fdopen(descriptor, "w", encoding="ascii") as handle:
                    handle.write(str(os.getpid()))
                break
            except FileExistsError:
                try:
                    pid = int(lock_path.read_text(encoding="ascii").strip())
                    os.kill(pid, 0)
                except (ValueError, ProcessLookupError, FileNotFoundError):
                    try:
                        lock_path.unlink()
                        continue
                    except OSError:
                        pass
                except PermissionError:
                    pass
                if time.monotonic() >= deadline:
                    raise ConflictError(f"store is locked: {lock_path}")
                time.sleep(0.05)
        try:
            yield
        finally:
            try:
                lock_path.unlink()
            except FileNotFoundError:
                pass

    def init(self) -> None:
        with self._lock():
            if self.initialized:
                raise ConflictError(f"already initialized: {self.root}")
            for directory in (self.notes, self.wiki, self.transcripts, self.versions, self.staging):
                directory.mkdir(parents=True, exist_ok=True)
            _atomic_write(self.config_path, _json_dump({"format_version": 1, "created_at": utc_now()}))
            _atomic_write(self.state_path, _json_dump({"revision": 0}))
            _atomic_write(self.memory / "MEMORY.md", render_memory_index([]))
            self._init_memcell_schema()
            self._reindex()
            self._commit("Initialize memory")

    def _state(self) -> dict:
        self._require_init()
        return _read_json(self.state_path)

    def _commit(self, message: str) -> int:
        revision = int(self._state()["revision"]) + 1
        version_id = f"v{revision:06d}"
        destination = self.versions / version_id
        shutil.copytree(self.memory, destination / "memory")
        _atomic_write(
            destination / "metadata.json",
            _json_dump({"version": version_id, "revision": revision, "created_at": utc_now(), "message": message}),
        )
        _atomic_write(self.state_path, _json_dump({"revision": revision}))
        return revision

    def _reindex(self) -> None:
        MemoryIndex(self.database).rebuild(self.memory, self.transcripts)

    def _notes_at(self, memory_root: Path) -> list[Note]:
        return [Note.from_markdown(path, memory_root) for path in sorted((memory_root / "notes").rglob("*.md"))]

    @staticmethod
    def _wiki_at(memory_root: Path) -> dict[str, str]:
        return {
            path.relative_to(memory_root / "wiki").as_posix(): path.read_text(encoding="utf-8")
            for path in sorted((memory_root / "wiki").rglob("*.md"))
        }

    @staticmethod
    def _fingerprint(memory_root: Path) -> str:
        digest = hashlib.sha256()
        for path in sorted(memory_root.rglob("*.md")):
            digest.update(path.relative_to(memory_root).as_posix().encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return digest.hexdigest()

    @staticmethod
    def _write_wiki_index(memory_root: Path) -> None:
        def title_and_summary(page: Path) -> tuple[str, str]:
            lines = page.read_text(encoding="utf-8").splitlines()
            title = next((line[2:].strip() for line in lines if line.startswith("# ")), page.stem)
            for line in lines:
                text = line.strip()
                if (
                    not text or text.startswith(("#", "---", "Generated from", "Generated navigation"))
                ):
                    continue
                link = re.match(r"-\s+\[([^\]]+)\]", text)
                if link:
                    text = link.group(1)
                text = re.sub(r"\s+", " ", text).strip()
                return title, text if len(text) <= 160 else text[:157] + "..."
            return title, ""

        pages = [
            path for path in sorted((memory_root / "wiki").rglob("*.md"))
            if path.relative_to(memory_root / "wiki").as_posix() != "index.md"
        ]
        if not pages and not (memory_root / "wiki" / "index.md").exists():
            return
        lines = ["# Memory wiki", "", "Generated navigation. Follow source links and verify current reality.", ""]
        for page in pages:
            relative = page.relative_to(memory_root / "wiki").as_posix()
            title, summary = title_and_summary(page)
            suffix = f" — {summary}" if summary else ""
            lines.append(f"- [{title}]({relative}){suffix}")
        if not pages:
            lines.append("No wiki pages yet.")
        _atomic_write(memory_root / "wiki" / "index.md", "\n".join(lines) + "\n")

    def list_notes(self, include_superseded: bool = True) -> list[Note]:
        self._require_init()
        notes = self._notes_at(self.memory)
        return notes if include_superseded else [note for note in notes if note.status != "superseded"]

    def remember(
        self,
        content: str,
        *,
        kind: str = "fact",
        topic: str = "general",
        status: str = "unverified",
        salience: float = 1.0,
        session_id: str = "",
        evidence: list[str] | None = None,
        tags: list[str] | None = None,
    ) -> Note:
        self._require_init()
        note = Note(
            content=content,
            kind=kind,
            topic=topic,
            status=status,
            salience=salience,
            session_ids=[slugify(session_id)] if session_id else [],
            evidence=evidence or [],
            memcell_ids=self.memcells_for_evidence(evidence or []),
            tags=tags or [],
        )
        note.path = f"notes/{note.topic}/{note.id}.md"
        with self._lock():
            if evidence:
                unknown = set(evidence) - self._event_ids(self.read_transcripts())
                if unknown:
                    raise DreamMemError(f"unknown evidence: {sorted(unknown)}")
            _atomic_write(self.memory / note.path, note.to_markdown())
            _atomic_write(self.memory / "MEMORY.md", render_memory_index(self._notes_at(self.memory)))
            self._reindex()
            self._commit(f"Remember {note.id}")
        return note

    def log_event(
        self,
        session_id: str,
        content: str,
        *,
        role: str = "user",
        remember: bool = False,
        tool_name: str = "",
        metadata: dict | None = None,
        external_id: str = "",
    ) -> dict:
        self._require_init()
        session_id = slugify(session_id)
        if not content.strip():
            raise DreamMemError("event content cannot be empty")
        if role not in ("user", "assistant", "tool", "system"):
            raise DreamMemError(f"unsupported role: {role}")
        event_metadata = dict(metadata or {})
        if "salience" in event_metadata:
            try:
                salience = float(event_metadata["salience"])
            except (TypeError, ValueError) as exc:
                raise DreamMemError("event salience must be a number between 0 and 1") from exc
            if not 0.0 <= salience <= 1.0:
                raise DreamMemError("event salience must be between 0 and 1")
            event_metadata["salience"] = salience
        if remember:
            event_metadata["remember"] = True
        if external_id:
            event_metadata["external_id"] = external_id
        path = self.transcripts / f"{session_id}.jsonl"
        with self._lock():
            previous_hash = ""
            if path.exists():
                lines = [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
                events = [json.loads(line) for line in lines]
                if external_id:
                    for existing in events:
                        if existing.get("metadata", {}).get("external_id") == external_id:
                            if existing.get("content") != content.strip() or existing.get("role") != role:
                                raise ConflictError(f"external event id already exists with different content: {external_id}")
                            return existing
                if events:
                    previous_hash = str(events[-1].get("hash", ""))
            event = {
                "id": new_id("evt"),
                "session_id": session_id,
                "created_at": utc_now(),
                "role": role,
                "content": content.strip(),
                "tool_name": tool_name,
                "metadata": event_metadata,
                "prev_hash": previous_hash,
            }
            event["hash"] = _hash_event(event)
            with path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
        return event

    def read_transcripts(self, session_ids: list[str] | None = None) -> dict[str, list[dict]]:
        self._require_init()
        if session_ids:
            paths = [self.transcripts / f"{slugify(session_id)}.jsonl" for session_id in session_ids]
        else:
            paths = sorted(self.transcripts.glob("*.jsonl"))
        transcripts: dict[str, list[dict]] = {}
        for path in paths:
            if not path.is_file():
                raise NotFoundError(f"transcript not found: {path.stem}")
            events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
            transcripts[path.stem] = events
        return transcripts

    def _init_memcell_schema(self) -> None:
        self.memcells_database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.memcells_database)) as connection, connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS memcells ("
                "id TEXT PRIMARY KEY, session_id TEXT NOT NULL, started_at TEXT NOT NULL, "
                "ended_at TEXT NOT NULL, cut_reason TEXT NOT NULL, event_count INTEGER NOT NULL, "
                "content_hash TEXT NOT NULL, created_at TEXT NOT NULL)"
            )
            connection.execute(
                "CREATE TABLE IF NOT EXISTS memcell_events ("
                "event_id TEXT PRIMARY KEY, session_id TEXT NOT NULL, memcell_id TEXT NOT NULL, "
                "position INTEGER NOT NULL)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS ix_memcells_session "
                "ON memcells(session_id, started_at)"
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS ix_memcell_events_cell "
                "ON memcell_events(memcell_id, position)"
            )

    def _memcell_connection(self):
        self._init_memcell_schema()
        connection = sqlite3.connect(self.memcells_database)
        connection.row_factory = sqlite3.Row
        return connection

    @staticmethod
    def _hash_events(events: list[dict]) -> str:
        encoded = json.dumps(events, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(encoded).hexdigest()

    @staticmethod
    def _memcell_id(session_id: str, event_ids: list[str]) -> str:
        digest = hashlib.sha256((session_id + "\0" + "\0".join(event_ids)).encode("utf-8")).hexdigest()
        return f"mc_{digest[:12]}"

    def _closed_event_ids(self, session_id: str) -> set[str]:
        with closing(self._memcell_connection()) as connection:
            return {
                str(row["event_id"])
                for row in connection.execute(
                    "SELECT event_id FROM memcell_events WHERE session_id = ?", (session_id,),
                )
            }

    def pending_event_count(self, session_id: str) -> int:
        self._require_init()
        session = slugify(session_id)
        events = self.read_transcripts([session])[session]
        closed = self._closed_event_ids(session)
        return sum(event["id"] not in closed for event in events)

    def segment_session(
        self,
        session_id: str,
        *,
        final: bool = False,
        boundary: BoundaryOperator | None = None,
    ) -> list[MemCell]:
        """Cut unclaimed events into durable MemCells.

        Only closed cells are written. The unclosed tail remains represented by
        transcript events without a memcell_events row, so a crash or restart
        can resume without losing messages.
        """
        self._require_init()
        session_id = slugify(session_id)
        with self._lock():
            events = self.read_transcripts([session_id])[session_id]
            closed = self._closed_event_ids(session_id)
            pending = [event for event in events if event["id"] not in closed]
            if not pending:
                return []
            segmentation = (boundary or create_boundary_operator()).segment(pending, final=final)
            if not segmentation.cells:
                return []
            created_at = utc_now()
            created: list[MemCell] = []
            with closing(self._memcell_connection()) as connection, connection:
                for segment in segmentation.cells:
                    event_ids = [str(event["id"]) for event in segment.events]
                    cell_id = self._memcell_id(session_id, event_ids)
                    content_hash = self._hash_events(segment.events)
                    started_at = str(segment.events[0].get("created_at", ""))
                    ended_at = str(segment.events[-1].get("created_at", started_at))
                    connection.execute(
                        "INSERT INTO memcells "
                        "(id, session_id, started_at, ended_at, cut_reason, event_count, content_hash, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            cell_id, session_id, started_at, ended_at, segment.reason,
                            len(event_ids), content_hash, created_at,
                        ),
                    )
                    connection.executemany(
                        "INSERT INTO memcell_events (event_id, session_id, memcell_id, position) "
                        "VALUES (?, ?, ?, ?)",
                        [
                            (event_id, session_id, cell_id, position)
                            for position, event_id in enumerate(event_ids)
                        ],
                    )
                    created.append(MemCell(
                        id=cell_id, session_id=session_id, event_ids=event_ids,
                        started_at=started_at, ended_at=ended_at, cut_reason=segment.reason,
                        content_hash=content_hash, created_at=created_at,
                    ))
            return created

    def list_memcells(self, session_ids: list[str] | None = None) -> list[MemCell]:
        """Closed MemCells in insertion order, which follows transcript order."""
        self._require_init()
        with closing(self._memcell_connection()) as connection:
            if session_ids:
                sessions = [slugify(session_id) for session_id in session_ids]
                placeholders = ",".join("?" for _ in sessions)
                rows = connection.execute(
                    f"SELECT * FROM memcells WHERE session_id IN ({placeholders}) ORDER BY rowid",
                    sessions,
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM memcells ORDER BY rowid"
                ).fetchall()
            cells: list[MemCell] = []
            for row in rows:
                event_ids = [
                    str(item["event_id"])
                    for item in connection.execute(
                        "SELECT event_id FROM memcell_events WHERE memcell_id = ? ORDER BY position",
                        (row["id"],),
                    )
                ]
                cells.append(MemCell(
                    id=str(row["id"]), session_id=str(row["session_id"]),
                    event_ids=event_ids, started_at=str(row["started_at"]),
                    ended_at=str(row["ended_at"]), cut_reason=str(row["cut_reason"]),
                    content_hash=str(row["content_hash"]), created_at=str(row["created_at"]),
                ))
            return cells

    def memcells_with_events(self, session_ids: list[str] | None = None) -> list[dict[str, object]]:
        """Closed MemCells with their raw events, ordered for consolidation."""
        cells = self.list_memcells(session_ids)
        if not cells:
            return []
        sessions = sorted({cell.session_id for cell in cells})
        transcripts = self.read_transcripts(sessions)
        event_index = {
            (session_id, event["id"]): event
            for session_id, events in transcripts.items()
            for event in events
        }
        payload: list[dict[str, object]] = []
        for cell in cells:
            events = []
            for event_id in cell.event_ids:
                event = event_index.get((cell.session_id, event_id))
                if event is None:
                    raise DreamMemError(f"memcell {cell.id} references missing event {event_id}")
                events.append(event)
            if self._hash_events(events) != cell.content_hash:
                raise DreamMemError(f"memcell {cell.id} content changed after it was closed")
            payload.append({**cell.to_dict(), "events": events})
        return payload

    def memcells_for_evidence(self, evidence: list[str]) -> list[str]:
        if not evidence:
            return []
        with closing(self._memcell_connection()) as connection:
            ids: set[str] = set()
            for reference in evidence:
                if ":" not in reference:
                    continue
                session_id, event_id = reference.rsplit(":", 1)
                row = connection.execute(
                    "SELECT memcell_id FROM memcell_events WHERE session_id = ? AND event_id = ?",
                    (slugify(session_id), event_id),
                ).fetchone()
                if row:
                    ids.add(str(row["memcell_id"]))
            return sorted(ids)

    def recall(self, query: str, limit: int = 8) -> list[RecallResult]:
        self._require_init()
        if limit < 1 or limit > 100:
            raise DreamMemError("limit must be between 1 and 100")
        index = MemoryIndex(self.database)
        index.rebuild(self.memory, self.transcripts)
        return index.search(query, limit)

    def _memory_path(self, value: str) -> tuple[str, Path]:
        relative = PurePosixPath(value.strip())
        if (
            relative.is_absolute() or ".." in relative.parts or relative.suffix != ".md"
            or not relative.name or relative.as_posix() != "MEMORY.md"
            and not relative.as_posix().startswith(("notes/", "wiki/"))
        ):
            raise DreamMemError(f"unsafe memory path: {value}")
        normalized = relative.as_posix()
        candidate = (self.memory / relative).resolve()
        try:
            candidate.relative_to(self.memory.resolve())
        except ValueError as exc:
            raise DreamMemError(f"unsafe memory path: {value}") from exc
        if not candidate.is_file():
            raise NotFoundError(f"memory page not found: {normalized}")
        return normalized, candidate

    def _memory_links(self, source_path: str, content: str) -> list[str]:
        targets = re.findall(r"(?<!!)\[[^\]]*\]\(([^)]+)\)", content)
        targets.extend(match.split("|", 1)[0] for match in re.findall(r"\[\[([^\]]+)\]\]", content))
        links: set[str] = set()
        for raw_target in targets:
            target = raw_target.strip().split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:")):
                continue
            if target == "MEMORY.md" or target.startswith(("notes/", "wiki/")):
                combined = target
            else:
                combined = posixpath.join(posixpath.dirname(source_path), target)
            normalized = posixpath.normpath(combined)
            if not PurePosixPath(normalized).suffix:
                normalized += ".md"
            try:
                path, _ = self._memory_path(normalized)
            except DreamMemError:
                continue
            links.add(path)
        return sorted(links)

    def read_memory(self, path: str, *, max_chars: int = 12000) -> dict[str, object]:
        """Read one curated memory page and expose valid links for agent navigation."""
        self._require_init()
        if not 100 <= max_chars <= 50000:
            raise DreamMemError("max chars must be between 100 and 50000")
        normalized, source = self._memory_path(path)
        raw_content = source.read_text(encoding="utf-8")
        if normalized.startswith("notes/"):
            note = Note.from_markdown(source, self.memory)
            content = note.content
            kind, topic, status = note.kind, note.topic, note.status
            evidence = list(note.evidence)
        else:
            content = raw_content
            kind = "index" if normalized == "MEMORY.md" else "wiki"
            topic = "index" if kind == "index" else PurePosixPath(normalized).parent.name
            status = "active"
            evidence = sorted({
                f"{match.group(1)}:{match.group(2)}"
                for match in re.finditer(
                    r"([A-Za-z0-9_\-\u3400-\u9fff]+):(evt_[A-Za-z0-9_-]+)", content,
                )
            })
        return {
            "path": normalized,
            "kind": kind,
            "topic": topic,
            "status": status,
            "content": content[:max_chars],
            "truncated": len(content) > max_chars,
            "links": self._memory_links(normalized, raw_content),
            "evidence": evidence,
        }

    def read_evidence(
        self,
        reference: str,
        *,
        before: int = 2,
        after: int = 2,
        max_chars: int = 12000,
    ) -> dict[str, object]:
        """Resolve session:event or a transcript search path into a bounded event window."""
        self._require_init()
        if not 0 <= before <= 20 or not 0 <= after <= 20:
            raise DreamMemError("evidence before and after must be between 0 and 20")
        if not 100 <= max_chars <= 50000:
            raise DreamMemError("max chars must be between 100 and 50000")
        reference = reference.strip()
        if "#" in reference:
            raw_path, event_id = reference.rsplit("#", 1)
            transcript_path = PurePosixPath(raw_path)
            if (
                transcript_path.is_absolute() or ".." in transcript_path.parts
                or len(transcript_path.parts) != 2 or transcript_path.parts[0] != "transcripts"
                or transcript_path.suffix != ".jsonl"
            ):
                raise DreamMemError(f"unsafe evidence reference: {reference}")
            session_id = transcript_path.name.removesuffix(".jsonl")
        else:
            session_id, separator, event_id = reference.partition(":")
            if not separator:
                raise DreamMemError("evidence must be session-id:event-id or transcripts/session.jsonl#event-id")
        session_id = slugify(session_id)
        if not re.fullmatch(r"[A-Za-z0-9_-]+", event_id):
            raise DreamMemError(f"unsafe evidence event id: {event_id}")
        events = self.read_transcripts([session_id])[session_id]
        target = next((index for index, event in enumerate(events) if event.get("id") == event_id), None)
        if target is None:
            raise NotFoundError(f"evidence event not found: {session_id}:{event_id}")
        start, end = max(0, target - before), min(len(events), target + after + 1)
        selected = list(enumerate(events[start:end], start=start))
        allowance = max(1, max_chars // max(1, len(selected)))
        window: list[dict[str, object]] = []
        for position, event in selected:
            content = str(event.get("content", ""))
            window.append({
                "reference": f"transcripts/{session_id}.jsonl#{event['id']}",
                "id": event["id"],
                "role": event.get("role", "unknown"),
                "content": content[:allowance],
                "created_at": event.get("created_at", ""),
                "tool_name": event.get("tool_name", ""),
                "is_target": position == target,
                "truncated": len(content) > allowance,
            })
        return {
            "session_id": session_id,
            "event_id": event_id,
            "events": window,
            "truncated": any(event["truncated"] for event in window),
        }

    def _replace_memory(self, source: Path) -> None:
        swap = self.root / f".swap-{uuid4().hex}"
        previous = self.root / f".previous-{uuid4().hex}"
        shutil.copytree(source, swap)
        try:
            os.replace(self.memory, previous)
            os.replace(swap, self.memory)
        except Exception:
            if previous.exists() and not self.memory.exists():
                os.replace(previous, self.memory)
            raise
        finally:
            shutil.rmtree(swap, ignore_errors=True)
            shutil.rmtree(previous, ignore_errors=True)

    @staticmethod
    def _safe_wiki_path(value: str) -> str:
        path = PurePosixPath(value)
        if path.is_absolute() or ".." in path.parts or path.suffix != ".md" or not path.name:
            raise DreamMemError(f"unsafe wiki path: {value}")
        return path.as_posix()

    def _event_ids(self, transcripts: dict[str, list[dict]]) -> set[str]:
        return {f"{session_id}:{event['id']}" for session_id, events in transcripts.items() for event in events}

    @staticmethod
    def _resolve_memcells(
        note: Note,
        old: Note | None,
        known_cells: set[str],
        event_to_cell: dict[str, str],
    ) -> None:
        """Validate and normalize which closed MemCells a note may claim.

        A declared cell must either be supported by the note's own evidence or
        already belong to the note being updated. Evidence from a cell the note
        did not declare is rejected, so a model cannot merge unrelated slices.
        """
        declared_cells = set(note.memcell_ids)
        unknown_cells = declared_cells - known_cells
        if unknown_cells:
            raise DreamMemError(f"note {note.id} has unknown MemCells: {sorted(unknown_cells)}")
        inferred_cells = {
            event_to_cell[reference]
            for reference in note.evidence
            if reference in event_to_cell
        }
        if declared_cells:
            for reference in note.evidence:
                cell_id = event_to_cell.get(reference)
                if cell_id and cell_id not in declared_cells:
                    raise DreamMemError(
                        f"note {note.id} cites evidence outside its declared MemCells: {reference}"
                    )
        inherited = set(old.memcell_ids if old else [])
        unsupported_cells = declared_cells - inferred_cells - inherited
        if unsupported_cells:
            raise DreamMemError(
                f"note {note.id} declares MemCells not supported by its evidence: {sorted(unsupported_cells)}"
            )
        note.memcell_ids = sorted(declared_cells | inferred_cells | inherited)
        if old is None and not note.memcell_ids:
            raise DreamMemError(f"new dreamed note {note.id} is not linked to a closed MemCell")

    def _apply_proposal(
        self,
        candidate: Path,
        proposal: Proposal,
        memcells: list[dict[str, object]],
        *,
        min_salience: float = 0.0,
    ) -> dict[str, object]:
        existing = {note.id: note for note in self._notes_at(candidate)}
        valid_evidence = {
            f"{cell['session_id']}:{event['id']}"
            for cell in memcells
            for event in cell["events"]
        }
        known_cells = {str(cell["id"]) for cell in memcells}
        event_to_cell = {
            f"{cell['session_id']}:{event['id']}": str(cell["id"])
            for cell in memcells
            for event in cell["events"]
        }
        corrected: set[str] = set()
        synthesis: set[str] = set()
        rejected = 0
        accepted_ids: set[str] = set()
        for note in proposal.upserts:
            old = existing.get(note.id)
            if old is None and note.salience < min_salience:
                rejected += 1
                continue
            if old:
                note.created_at = old.created_at
                note.path = old.path
                if note.content != old.content:
                    if not set(note.evidence) & valid_evidence:
                        raise DreamMemError(f"corrected note {note.id} needs current transcript evidence")
                    corrected.add(note.id)
            else:
                if not note.evidence:
                    raise DreamMemError(f"new dreamed note {note.id} has no evidence")
                note.path = f"notes/{note.topic}/{note.id}.md"
            allowed_evidence = valid_evidence | set(old.evidence if old else [])
            unknown = set(note.evidence) - allowed_evidence
            if unknown:
                raise DreamMemError(f"note {note.id} has unknown evidence: {sorted(unknown)}")
            self._resolve_memcells(note, old, known_cells, event_to_cell)
            if old:
                unchanged = (
                    note.content == old.content and note.kind == old.kind and note.topic == old.topic
                    and note.status == old.status and note.salience == old.salience
                    and note.session_ids == old.session_ids and note.evidence == old.evidence
                    and note.memcell_ids == old.memcell_ids
                    and note.tags == old.tags and note.supersedes == old.supersedes
                )
                if unchanged:
                    accepted_ids.add(note.id)
                    continue
            note.updated_at = utc_now()
            _atomic_write(candidate / note.path, note.to_markdown())
            existing[note.id] = note
            accepted_ids.add(note.id)
            if len(note.session_ids) >= 2 and len(set(note.evidence)) >= 2:
                synthesis.add(note.id)
        for note in proposal.upserts:
            if note.id not in accepted_ids:
                continue
            for superseded_id in note.supersedes:
                target = existing.get(superseded_id)
                if target is None:
                    raise DreamMemError(f"cannot supersede unknown note: {superseded_id}")
                if target.status == "superseded":
                    continue
                target.status = "superseded"
                target.updated_at = utc_now()
                _atomic_write(candidate / target.path, target.to_markdown())
        for raw_path, content in proposal.wiki.items():
            path = self._safe_wiki_path(raw_path)
            if path == "index.md":
                continue
            if not content.strip():
                raise DreamMemError(f"wiki page cannot be empty: {path}")
            _atomic_write(candidate / "wiki" / path, content.strip() + "\n")
        self._write_wiki_index(candidate)
        notes = self._notes_at(candidate)
        _atomic_write(candidate / "MEMORY.md", render_memory_index(notes))
        return {"rejected": rejected, "corrected": sorted(corrected), "synthesis": sorted(synthesis)}

    def dream(
        self,
        *,
        provider: str = "heuristic",
        session_ids: list[str] | None = None,
        instructions: str = "",
        model: str = "",
        url: str = "http://127.0.0.1:11434",
        command: str = "",
        timeout: float = 300,
        review: bool = False,
        passes: int = 1,
        min_salience: float = 0.4,
    ) -> dict:
        self._require_init()
        from .consolidate import create_consolidator

        if not 1 <= passes <= 5:
            raise DreamMemError("dream passes must be between 1 and 5")
        if not 0.0 <= min_salience <= 1.0:
            raise DreamMemError("minimum salience must be between 0 and 1")
        selected_sessions = (
            [slugify(session_id) for session_id in session_ids]
            if session_ids
            else [path.stem for path in sorted(self.transcripts.glob("*.jsonl"))]
        )
        created_cells = [
            cell
            for session_id in selected_sessions
            for cell in self.segment_session(session_id, final=True)
        ]
        memcells = self.memcells_with_events(selected_sessions)
        job_id = new_id("drm")
        base_revision = int(self._state()["revision"])
        base_fingerprint = self._fingerprint(self.memory)
        job_dir = self.staging / job_id
        candidate = job_dir / "candidate"
        metadata = {
            "id": job_id,
            "status": "running",
            "mode": "review" if review else "auto",
            "provider": provider,
            "model": model,
            "base_revision": base_revision,
            "created_at": utc_now(),
            "sessions": sorted(selected_sessions),
            "memcell_count": len(memcells),
            "new_memcell_count": len(created_cells),
            "instructions": instructions,
            "requested_passes": passes,
            "min_salience": min_salience,
        }
        _atomic_write(job_dir / "job.json", _json_dump(metadata))
        try:
            consolidator = create_consolidator(provider, model=model, url=url, command=command, timeout=timeout)
            shutil.copytree(self.memory, candidate)
            corrected: set[str] = set()
            synthesis: set[str] = set()
            rejected = 0
            upsert_count = 0
            wiki_paths: set[str] = set()
            proposal = Proposal()
            completed_passes = 0
            for pass_index in range(passes):
                before = self._fingerprint(candidate)
                proposal = consolidator.propose(
                    self._notes_at(candidate), memcells, instructions, self._wiki_at(candidate),
                )
                stats = self._apply_proposal(
                    candidate, proposal, memcells, min_salience=min_salience,
                )
                completed_passes = pass_index + 1
                rejected += int(stats["rejected"])
                corrected.update(stats["corrected"])
                synthesis.update(stats["synthesis"])
                upsert_count += len(proposal.upserts) - int(stats["rejected"])
                wiki_paths.update(proposal.wiki)
                _atomic_write(
                    job_dir / f"proposal-pass-{completed_passes}.json", _json_dump(proposal.to_dict()),
                )
                if self._fingerprint(candidate) == before:
                    break
            _atomic_write(job_dir / "proposal.json", _json_dump(proposal.to_dict()))
            metadata.update({
                "proposed_at": utc_now(),
                "upsert_count": upsert_count,
                "wiki_count": len(wiki_paths),
                "pass_count": completed_passes,
                "rejected_count": rejected,
                "corrected_notes": sorted(corrected),
                "synthesis_notes": sorted(synthesis),
            })
            if self._fingerprint(candidate) == base_fingerprint:
                metadata["status"] = "unchanged"
                _atomic_write(job_dir / "job.json", _json_dump(metadata))
                return metadata
            metadata["status"] = "proposed"
            _atomic_write(job_dir / "job.json", _json_dump(metadata))
            if review:
                return metadata
            try:
                self.apply(job_id)
            except ConflictError as exc:
                metadata["auto_apply_error"] = str(exc)
                _atomic_write(job_dir / "job.json", _json_dump(metadata))
                return metadata
            return _read_json(job_dir / "job.json")
        except Exception as exc:
            metadata["status"] = "failed"
            metadata["error"] = str(exc)
            _atomic_write(job_dir / "job.json", _json_dump(metadata))
            raise

    def _job(self, job_id: str) -> tuple[Path, dict]:
        if not job_id.startswith("drm_") or not job_id.replace("_", "").isalnum():
            raise DreamMemError("invalid dream id")
        directory = self.staging / job_id
        path = directory / "job.json"
        if not path.is_file():
            raise NotFoundError(f"dream not found: {job_id}")
        return directory, _read_json(path)

    def diff(self, job_id: str) -> str:
        directory, metadata = self._job(job_id)
        candidate = directory / "candidate"
        if not candidate.is_dir():
            raise DreamMemError(f"dream has no candidate: {job_id}")
        base = self.versions / f"v{int(metadata['base_revision']):06d}" / "memory"
        base_files = {path.relative_to(base).as_posix(): path for path in base.rglob("*.md")}
        candidate_files = {path.relative_to(candidate).as_posix(): path for path in candidate.rglob("*.md")}
        chunks: list[str] = []
        for relative in sorted(set(base_files) | set(candidate_files)):
            before = base_files[relative].read_text(encoding="utf-8").splitlines(keepends=True) if relative in base_files else []
            after = candidate_files[relative].read_text(encoding="utf-8").splitlines(keepends=True) if relative in candidate_files else []
            chunks.extend(difflib.unified_diff(before, after, fromfile=f"base/{relative}", tofile=f"candidate/{relative}"))
        return "".join(chunks) or "No memory changes.\n"

    def apply(self, job_id: str) -> int:
        directory, metadata = self._job(job_id)
        if metadata["status"] != "proposed":
            raise ConflictError(f"dream is not proposed: {job_id} ({metadata['status']})")
        with self._lock():
            current_revision = int(self._state()["revision"])
            if current_revision != int(metadata["base_revision"]):
                raise ConflictError(
                    f"memory changed since dream started (base {metadata['base_revision']}, current {current_revision}); rerun dream"
                )
            self._replace_memory(directory / "candidate")
            self._reindex()
            revision = self._commit(f"Apply dream {job_id}")
            metadata["status"] = "applied"
            metadata["applied_at"] = utc_now()
            metadata["applied_revision"] = revision
            _atomic_write(directory / "job.json", _json_dump(metadata))
            return revision

    def discard(self, job_id: str) -> None:
        directory, metadata = self._job(job_id)
        if metadata["status"] != "proposed":
            raise ConflictError(f"only a proposed dream can be discarded: {job_id}")
        metadata["status"] = "discarded"
        metadata["discarded_at"] = utc_now()
        _atomic_write(directory / "job.json", _json_dump(metadata))

    def list_versions(self) -> list[dict]:
        self._require_init()
        return [_read_json(path) for path in sorted(self.versions.glob("v*/metadata.json"))]

    def rollback(self, version_id: str) -> int:
        self._require_init()
        if not version_id.startswith("v") or not version_id[1:].isdigit():
            raise DreamMemError("invalid version id")
        source = self.versions / version_id / "memory"
        if not source.is_dir():
            raise NotFoundError(f"version not found: {version_id}")
        with self._lock():
            self._replace_memory(source)
            self._reindex()
            return self._commit(f"Rollback to {version_id}")

    def status(self) -> dict:
        notes = self.list_notes(include_superseded=True)
        index_text = (self.memory / "MEMORY.md").read_text(encoding="utf-8")
        jobs = [_read_json(path) for path in self.staging.glob("drm_*/job.json")]
        session_paths = sorted(self.transcripts.glob("*.jsonl"))
        cells = self.list_memcells()
        return {
            "root": str(self.root),
            "revision": self._state()["revision"],
            "active_notes": sum(note.status != "superseded" for note in notes),
            "superseded_notes": sum(note.status == "superseded" for note in notes),
            "sessions": len(session_paths),
            "memcells": len(cells),
            "pending_events": sum(self.pending_event_count(path.stem) for path in session_paths),
            "proposed_dreams": sum(job["status"] == "proposed" for job in jobs),
            "index_lines": len(index_text.splitlines()),
            "index_bytes": len(index_text.encode("utf-8")),
        }

    def doctor(self) -> dict:
        issues: list[str] = []
        notes: list[Note] = []
        for path in sorted(self.notes.rglob("*.md")):
            try:
                notes.append(Note.from_markdown(path, self.memory))
            except Exception as exc:
                issues.append(str(exc))
        index_text = (self.memory / "MEMORY.md").read_text(encoding="utf-8")
        if len(index_text.splitlines()) > MAX_INDEX_LINES:
            issues.append("MEMORY.md exceeds 200 lines")
        if len(index_text.encode("utf-8")) > MAX_INDEX_BYTES:
            issues.append("MEMORY.md exceeds 25 KiB")
        event_ids: set[str] = set()
        events_by_key: dict[tuple[str, str], dict] = {}
        for path in sorted(self.transcripts.glob("*.jsonl")):
            previous_hash = ""
            for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                    if event.get("prev_hash", "") != previous_hash:
                        issues.append(f"{path.name}:{line_number}: broken hash chain")
                    stored_hash = event.get("hash", "")
                    unsigned = dict(event)
                    unsigned.pop("hash", None)
                    if stored_hash != _hash_event(unsigned):
                        issues.append(f"{path.name}:{line_number}: invalid event hash")
                    previous_hash = stored_hash
                    event_ids.add(f"{path.stem}:{event['id']}")
                    events_by_key[(path.stem, event["id"])] = event
                except Exception as exc:
                    issues.append(f"{path.name}:{line_number}: {exc}")
        try:
            cells = self.list_memcells()
        except Exception as exc:
            cells = []
            issues.append(f"memcells: {exc}")
        cell_ids = {cell.id for cell in cells}
        for cell in cells:
            cell_events = []
            for event_id in cell.event_ids:
                event = events_by_key.get((cell.session_id, event_id))
                if event is None:
                    issues.append(f"{cell.id}: missing event {cell.session_id}:{event_id}")
                else:
                    cell_events.append(event)
            if len(cell_events) == len(cell.event_ids) and self._hash_events(cell_events) != cell.content_hash:
                issues.append(f"{cell.id}: content changed after boundary was closed")
        for note in notes:
            unknown = set(note.evidence) - event_ids
            if unknown:
                issues.append(f"{note.id}: unknown evidence {sorted(unknown)}")
            unknown_cells = set(note.memcell_ids) - cell_ids
            if unknown_cells:
                issues.append(f"{note.id}: unknown MemCells {sorted(unknown_cells)}")
        return {
            "ok": not issues,
            "issues": issues,
            "notes": len(notes),
            "events": len(event_ids),
            "memcells": len(cells),
            "index_lines": len(index_text.splitlines()),
            "index_bytes": len(index_text.encode("utf-8")),
        }
