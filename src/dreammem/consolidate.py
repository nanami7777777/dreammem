"""Consolidator backends.

The heuristic backend is deterministic and has no model dependency. Ollama and
external-command backends can provide semantic consolidation without changing
the storage, provenance, review, or rollback layers.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
import subprocess
from typing import Protocol
from urllib import error, request

from .models import Note, Proposal, new_id, slugify, utc_now


class Consolidator(Protocol):
    def propose(
        self,
        notes: list[Note],
        memcells: list[dict[str, object]],
        instructions: str,
        wiki: dict[str, str] | None = None,
    ) -> Proposal:
        ...


def _normalized(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def _kind_for(text: str) -> str:
    lowered = text.casefold()
    if any(word in lowered for word in ("不要", "必须", "应该", "always", "never", "must", "should")):
        return "rule"
    if any(word in lowered for word in ("偏好", "喜欢", "prefer", "preference")):
        return "preference"
    if any(word in lowered for word in ("决定", "decision", "decided")):
        return "decision"
    return "fact"


def _topic_wiki(topic: str, notes: list[Note]) -> str:
    lines = [f"# {topic}", "", "Generated from evidence-linked notes. Verify current reality before acting.", ""]
    for note in sorted(notes, key=lambda item: item.updated_at, reverse=True):
        path = note.path or f"notes/{note.topic}/{note.id}.md"
        link = "../" + path
        evidence = ", ".join(note.evidence) if note.evidence else "manual"
        lines.append(f"- [{note.summary}]({link}) ({note.status}; evidence: {evidence})")
    return "\n".join(lines) + "\n"


class HeuristicConsolidator:
    """Extract explicitly marked events, deduplicate notes, and build topic pages."""

    def propose(
        self,
        notes: list[Note],
        memcells: list[dict[str, object]],
        instructions: str,
        wiki: dict[str, str] | None = None,
    ) -> Proposal:
        del instructions, wiki
        upserts: list[Note] = []
        known_content = {_normalized(note.content) for note in notes if note.status != "superseded"}
        known_evidence = {evidence for note in notes for evidence in note.evidence}
        for cell in memcells:
            cell_id = str(cell["id"])
            session_id = str(cell["session_id"])
            for event in cell["events"]:
                metadata = event.get("metadata", {})
                content = str(event.get("content", "")).strip()
                explicit = bool(metadata.get("remember"))
                may_use_prefix = event.get("role") in ("user", "system")
                for prefix in ("/remember ", "记住：", "记住:"):
                    if may_use_prefix and content.startswith(prefix):
                        explicit = True
                        content = content[len(prefix):].strip()
                evidence = f"{session_id}:{event['id']}"
                if not explicit or not content or evidence in known_evidence or _normalized(content) in known_content:
                    continue
                note = Note(
                    id="note_" + hashlib.sha256(evidence.encode("utf-8")).hexdigest()[:12],
                    content=content,
                    kind=str(metadata.get("kind") or _kind_for(content)),
                    topic=str(metadata.get("topic") or "general"),
                    status="unverified",
                    salience=float(metadata.get("salience", 1.0)),
                    session_ids=[session_id],
                    evidence=[evidence],
                    memcell_ids=[cell_id],
                    tags=list(metadata.get("tags", [])),
                    created_at=str(event.get("created_at", utc_now())),
                    updated_at=str(event.get("updated_at", event.get("created_at", utc_now()))),
                )
                upserts.append(note)
                known_content.add(_normalized(content))
                known_evidence.add(evidence)

        active = [note for note in notes if note.status != "superseded"] + upserts
        groups: dict[str, list[Note]] = {}
        for note in active:
            groups.setdefault(_normalized(note.content), []).append(note)
        superseded_ids: set[str] = set()
        for group in groups.values():
            if len(group) < 2:
                continue
            group.sort(key=lambda note: (note.status == "confirmed", note.updated_at, note.id), reverse=True)
            winner = group[0]
            losers = [note for note in group[1:] if note.id not in superseded_ids]
            if not losers:
                continue
            winner.session_ids = sorted(set(winner.session_ids) | {item for note in losers for item in note.session_ids})
            winner.evidence = sorted(set(winner.evidence) | {item for note in losers for item in note.evidence})
            winner.memcell_ids = sorted(set(winner.memcell_ids) | {item for note in losers for item in note.memcell_ids})
            winner.tags = sorted(set(winner.tags) | {item for note in losers for item in note.tags})
            winner.supersedes = sorted(set(winner.supersedes) | {note.id for note in losers})
            superseded_ids.update(note.id for note in losers)
            if winner not in upserts:
                upserts.append(winner)

        projected = {note.id: note for note in notes}
        projected.update({note.id: note for note in upserts})
        visible = [
            note for note_id, note in projected.items()
            if note.status != "superseded" and note_id not in superseded_ids
        ]
        topics: dict[str, list[Note]] = {}
        for note in visible:
            topics.setdefault(note.topic, []).append(note)
        wiki = {f"{slugify(topic)}.md": _topic_wiki(topic, topic_notes) for topic, topic_notes in topics.items()}
        return Proposal(upserts=upserts, wiki=wiki)


_SYSTEM_PROMPT = """You consolidate an agent's long-term memory using hindsight from closed memory cells (MemCells).
Each MemCell is one bounded evidence slice from a session. Do not invent a relationship between cells.
Return ONLY one JSON object with this schema:
{
  "upserts": [{
    "id": "existing note id, or omit for a new note",
    "kind": "fact|preference|decision|rule|failure|reference",
    "topic": "short-topic",
    "status": "confirmed|unverified|superseded",
    "salience": 0.0,
    "content": "complete durable memory, not transient state",
    "session_ids": ["session-id"],
    "evidence": ["session-id:event-id"],
    "memcell_ids": ["optional; inferred from evidence when omitted"],
    "tags": ["optional-tag"],
    "supersedes": ["older-note-id"]
  }],
  "wiki": [{"path": "topic.md", "content": "Markdown with source links"}]
}
Rules:
- Judge whether each candidate is useful in a FUTURE session. Assign salience from 0 to 1 and omit transient task state, one-off chatter, and details directly available from the current environment.
- Every NEW note must cite at least one exact session-id:event-id present in the input. Never invent evidence.
- Keep a note grounded in one MemCell. Only combine cells when the result is an explicit, evidence-backed synthesis; cite every source and list every memcell_id used.
- Compare existing notes with their original evidence and later cells. Correct an existing note only when the cell directly supports the correction; include its id, complete corrected content, and supporting evidence.
- Evidence is not proof of truth. Use confirmed only when an external check or grader in the cell actually verified the statement; otherwise use unverified.
- Look across sessions for repeated, evidence-supported patterns. A synthesis must cite events from every session that supports it; do not generalize from one weak occurrence.
- To update an existing note, include its id and complete content. Use salience to promote durable knowledge or demote stale and low-value notes without deleting them.
- Prefer marking wrong or outdated notes superseded over silently deleting them.
- Maintain the supplied wiki across passes: fill important gaps, repair links to existing pages, add useful indexes, and avoid duplicating every MemCell. Do not invent link targets.
- Keep injected context small. Return an empty upserts/wiki list if no change is justified.
"""


def _payload(
    notes: list[Note],
    memcells: list[dict[str, object]],
    instructions: str,
    wiki: dict[str, str] | None = None,
) -> dict:
    return {
        "system_prompt": _SYSTEM_PROMPT,
        "instructions": instructions,
        "notes": [note.to_dict() for note in notes],
        "memcells": memcells,
        "wiki": wiki or {},
    }


def _parse_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"consolidator returned invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("consolidator output must be a JSON object")
    return value


def parse_proposal(value: dict) -> Proposal:
    raw_upserts = value.get("upserts", [])
    raw_wiki = value.get("wiki", [])
    if not isinstance(raw_upserts, list) or not isinstance(raw_wiki, list):
        raise ValueError("upserts and wiki must be lists")
    upserts: list[Note] = []
    for item in raw_upserts:
        if not isinstance(item, dict):
            raise ValueError("each upsert must be an object")
        upserts.append(Note(
            id=str(item.get("id") or new_id("note")),
            content=str(item.get("content", "")),
            kind=str(item.get("kind", "fact")),
            topic=str(item.get("topic", "general")),
            status=str(item.get("status", "unverified")),
            salience=float(item.get("salience", 0.5)),
            session_ids=[str(entry) for entry in item.get("session_ids", [])],
            evidence=[str(entry) for entry in item.get("evidence", [])],
            memcell_ids=[str(entry) for entry in item.get("memcell_ids", [])],
            tags=[str(entry) for entry in item.get("tags", [])],
            supersedes=[str(entry) for entry in item.get("supersedes", [])],
        ))
    wiki: dict[str, str] = {}
    for item in raw_wiki:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not isinstance(item.get("content"), str):
            raise ValueError("each wiki page requires string path and content")
        if item["path"] in wiki:
            raise ValueError(f"duplicate wiki path: {item['path']}")
        wiki[item["path"]] = item["content"]
    return Proposal(upserts=upserts, wiki=wiki)


class OllamaConsolidator:
    def __init__(self, model: str, url: str, timeout: float):
        if not model:
            raise ValueError("Ollama provider requires --model")
        self.model = model
        self.url = url.rstrip("/")
        self.timeout = timeout

    def propose(
        self,
        notes: list[Note],
        memcells: list[dict[str, object]],
        instructions: str,
        wiki: dict[str, str] | None = None,
    ) -> Proposal:
        body = json.dumps({
            "model": self.model,
            "stream": False,
            "format": "json",
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(_payload(notes, memcells, instructions, wiki), ensure_ascii=False)},
            ],
            "options": {"temperature": 0},
        }, ensure_ascii=False).encode("utf-8")
        http_request = request.Request(
            self.url + "/api/chat",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with request.urlopen(http_request, timeout=self.timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"Ollama HTTP {exc.code}: {detail}") from exc
        except error.URLError as exc:
            raise RuntimeError(f"cannot reach Ollama at {self.url}: {exc.reason}") from exc
        content = result.get("message", {}).get("content", "")
        return parse_proposal(_parse_json(content))


class CommandConsolidator:
    """Run an adapter that receives the request as JSON on stdin."""

    def __init__(self, command: str, timeout: float):
        if not command.strip():
            raise ValueError("command provider requires --command")
        self.argv = shlex.split(command)
        self.timeout = timeout

    def propose(
        self,
        notes: list[Note],
        memcells: list[dict[str, object]],
        instructions: str,
        wiki: dict[str, str] | None = None,
    ) -> Proposal:
        completed = subprocess.run(
            self.argv,
            input=json.dumps(_payload(notes, memcells, instructions, wiki), ensure_ascii=False),
            text=True,
            capture_output=True,
            timeout=self.timeout,
            check=False,
        )
        if completed.returncode:
            raise RuntimeError(f"dreamer command failed ({completed.returncode}): {completed.stderr.strip()[:500]}")
        return parse_proposal(_parse_json(completed.stdout))


def create_consolidator(provider: str, *, model: str, url: str, command: str, timeout: float) -> Consolidator:
    if provider == "heuristic":
        return HeuristicConsolidator()
    if provider == "ollama":
        return OllamaConsolidator(model=model, url=url, timeout=timeout)
    if provider == "command":
        return CommandConsolidator(command=command, timeout=timeout)
    raise ValueError(f"unknown provider: {provider}")
