"""DreamMem command-line interface."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from . import __version__
from .models import KINDS, slugify
from .store import DreamMemError, Store


def _print_json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dreammem",
        description="Local-first agent memory with automatic, auditable dreaming.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--root",
        default=os.environ.get("DREAMMEM_HOME", str(Path.cwd() / ".dreammem")),
        help="memory store directory (or set DREAMMEM_HOME)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command_name", required=True)

    commands.add_parser("init", help="initialize a local store")

    log = commands.add_parser("log", help="append an immutable, hash-chained transcript event")
    log.add_argument("content", help="event text")
    log.add_argument("--session", required=True, help="session id")
    log.add_argument("--role", choices=("user", "assistant", "tool", "system"), default="user")
    log.add_argument("--remember", action="store_true", help="explicitly mark this event as a memory candidate")
    log.add_argument("--salience", type=float, default=1.0, help="candidate importance from 0 to 1")
    log.add_argument("--tool-name", default="")
    log.add_argument("--topic", default="", help="topic hint for heuristic dreaming")
    log.add_argument("--kind", choices=KINDS, default="", help="kind hint for heuristic dreaming")
    log.add_argument("--tag", action="append", default=[], help="tag hint; repeatable")
    log.add_argument("--external-id", default="", help="idempotency key supplied by a host integration")

    segment = commands.add_parser("segment", help="cut pending transcript events into closed MemCells")
    segment.add_argument("--session", action="append", default=[], help="session to segment; repeatable; default is all")
    segment.add_argument("--final", action="store_true", help="close the trailing cell (flush)")
    segment.add_argument("--json", action="store_true")

    memcells = commands.add_parser("memcells", help="list closed MemCells")
    memcells.add_argument("--session", action="append", default=[], help="filter by session; repeatable")
    memcells.add_argument("--json", action="store_true")

    remember = commands.add_parser("remember", help="write a durable memory note")
    remember.add_argument("content")
    remember.add_argument("--kind", choices=KINDS, default="fact")
    remember.add_argument("--topic", default="general")
    remember.add_argument("--status", choices=("confirmed", "unverified"), default="unverified")
    remember.add_argument("--salience", type=float, default=1.0, help="index priority from 0 to 1")
    remember.add_argument("--session", default="")
    remember.add_argument("--evidence", action="append", default=[], help="session-id:event-id; repeatable")
    remember.add_argument("--tag", action="append", default=[])
    remember.add_argument("--json", action="store_true", help="print machine-readable note metadata")

    recall = commands.add_parser("recall", help="search active notes, wiki pages, and raw transcripts")
    recall.add_argument("query")
    recall.add_argument("--limit", type=int, default=8)
    recall.add_argument("--json", action="store_true")
    recall.add_argument("--show", action="store_true", help="include complete content")

    read_page = commands.add_parser("read", help="read one memory page with navigable links and evidence")
    read_page.add_argument("path", help="MEMORY.md, notes/<topic>/<id>.md, or wiki/<page>.md")
    read_page.add_argument("--max-chars", type=int, default=12000)
    read_page.add_argument("--json", action="store_true")

    evidence = commands.add_parser("evidence", help="read a bounded transcript window around an evidence event")
    evidence.add_argument("reference", help="session-id:event-id or transcripts/session.jsonl#event-id")
    evidence.add_argument("--before", type=int, default=2)
    evidence.add_argument("--after", type=int, default=2)
    evidence.add_argument("--max-chars", type=int, default=12000)
    evidence.add_argument("--json", action="store_true")

    list_notes = commands.add_parser("notes", help="list memory notes")
    list_notes.add_argument("--all", action="store_true", help="include superseded notes")
    list_notes.add_argument("--json", action="store_true")

    dream = commands.add_parser("dream", help="consolidate memory and auto-apply validated changes")
    dream.add_argument("--provider", choices=("heuristic", "ollama", "command"), default="heuristic")
    dream.add_argument("--review", action="store_true", help="leave changes in staging for manual apply")
    dream.add_argument("--passes", type=int, default=1, help="iterative consolidation passes, 1-5")
    dream.add_argument("--min-salience", type=float, default=0.4, help="minimum score for new notes, 0-1")
    dream.add_argument("--session", action="append", default=[], help="session to read; repeatable; default is all")
    dream.add_argument("--instructions", default="", help="high-level consolidation goal")
    dream.add_argument("--model", default="", help="Ollama model, for example qwen3:8b")
    dream.add_argument("--url", default="http://127.0.0.1:11434", help="Ollama base URL")
    dream.add_argument("--command", default="", help="external adapter command; receives JSON on stdin")
    dream.add_argument("--timeout", type=float, default=300)
    dream.add_argument("--json", action="store_true", help="print only machine-readable job metadata")

    diff = commands.add_parser("diff", help="show candidate changes")
    diff.add_argument("dream_id")

    apply = commands.add_parser("apply", help="apply a proposed dream after reviewing its diff")
    apply.add_argument("dream_id")

    discard = commands.add_parser("discard", help="discard a proposed dream")
    discard.add_argument("dream_id")

    versions = commands.add_parser("versions", help="list immutable memory versions")
    versions.add_argument("--json", action="store_true")

    rollback = commands.add_parser("rollback", help="restore an old version as a new version")
    rollback.add_argument("version_id")

    commands.add_parser("status", help="show store status")
    commands.add_parser("doctor", help="verify index limits, note metadata, evidence, and transcript hashes")
    return parser


def _run(args: argparse.Namespace) -> int:
    store = Store(args.root)
    command = args.command_name
    if command == "init":
        store.init()
        print(f"Initialized DreamMem at {store.root}")
    elif command == "log":
        metadata = {"topic": args.topic, "kind": args.kind, "tags": args.tag, "salience": args.salience}
        metadata = {key: value for key, value in metadata.items() if value}
        event = store.log_event(
            args.session, args.content, role=args.role, remember=args.remember,
            tool_name=args.tool_name, metadata=metadata, external_id=args.external_id,
        )
        _print_json(event)
    elif command == "segment":
        sessions = (
            [slugify(session_id) for session_id in args.session]
            if args.session
            else [path.stem for path in sorted(store.transcripts.glob("*.jsonl"))]
        )
        if not sessions:
            raise DreamMemError("no transcripts to segment")
        created = []
        session_stats = []
        for session_id in sessions:
            before = store.pending_event_count(session_id)
            cells = store.segment_session(session_id, final=args.final)
            created.extend(cells)
            session_stats.append({
                "session_id": session_id,
                "created": len(cells),
                "pending_before": before,
                "pending_after": store.pending_event_count(session_id),
                "final": args.final,
            })
        if args.json:
            _print_json({
                "cells": [cell.to_dict() for cell in created],
                "sessions": session_stats,
            })
        else:
            for cell in created:
                print(f"{cell.id}\t{cell.session_id}\t{len(cell.event_ids)} events\t{cell.cut_reason}")
            for item in session_stats:
                print(
                    f"{item['session_id']}: {item['created']} closed, "
                    f"{item['pending_after']} pending"
                )
    elif command == "memcells":
        cells = store.list_memcells(args.session or None)
        if args.json:
            _print_json([cell.to_dict() for cell in cells])
        else:
            for cell in cells:
                print(
                    f"{cell.id}\t{cell.session_id}\t{len(cell.event_ids)} events\t"
                    f"{cell.cut_reason}\t{cell.started_at}"
                )
    elif command == "remember":
        note = store.remember(
            args.content, kind=args.kind, topic=args.topic, status=args.status,
            salience=args.salience, session_id=args.session, evidence=args.evidence, tags=args.tag,
        )
        if args.json:
            _print_json(note.to_dict())
        else:
            print(f"{note.id}\t{note.path}")
    elif command == "recall":
        results = store.recall(args.query, args.limit)
        if args.json:
            _print_json([result.to_dict(args.show) for result in results])
        elif not results:
            print("No matching memories.")
        else:
            for result in results:
                print(f"[{result.kind}/{result.status}] {result.path}")
                print(f"  {result.to_dict()['summary']}")
                if args.show:
                    print(f"\n{result.content}\n")
    elif command == "read":
        page = store.read_memory(args.path, max_chars=args.max_chars)
        if args.json:
            _print_json(page)
        else:
            print(page["content"])
            if page["truncated"]:
                print("\n[truncated]")
            if page["links"]:
                print("\nLinks:")
                for link in page["links"]:
                    print(f"- {link}")
            if page["evidence"]:
                print("\nEvidence:")
                for reference in page["evidence"]:
                    print(f"- {reference}")
    elif command == "evidence":
        window = store.read_evidence(
            args.reference, before=args.before, after=args.after, max_chars=args.max_chars,
        )
        if args.json:
            _print_json(window)
        else:
            for event in window["events"]:
                marker = "*" if event["is_target"] else "-"
                print(f"{marker} {event['reference']} [{event['role']}]")
                print(event["content"])
                if event["truncated"]:
                    print("[truncated]")
    elif command == "notes":
        notes = store.list_notes(include_superseded=args.all)
        if args.json:
            _print_json([note.to_dict() for note in notes])
        else:
            for note in notes:
                print(f"{note.id}\t{note.kind}/{note.status}\t{note.path}\t{note.summary}")
    elif command == "dream":
        metadata = store.dream(
            provider=args.provider,
            session_ids=args.session or None,
            instructions=args.instructions,
            model=args.model,
            url=args.url,
            command=args.command,
            timeout=args.timeout,
            review=args.review,
            passes=args.passes,
            min_salience=args.min_salience,
        )
        _print_json(metadata)
        if not args.json:
            if metadata["status"] == "proposed":
                print(f"Review with: dreammem diff {metadata['id']}")
                print(f"Apply with:  dreammem apply {metadata['id']}")
            elif metadata["status"] == "applied":
                print(f"Auto-applied {metadata['id']} as v{metadata['applied_revision']:06d}")
            elif metadata["status"] == "unchanged":
                print("No memory changes.")
    elif command == "diff":
        print(store.diff(args.dream_id), end="")
    elif command == "apply":
        revision = store.apply(args.dream_id)
        print(f"Applied {args.dream_id}; memory is now v{revision:06d}")
    elif command == "discard":
        store.discard(args.dream_id)
        print(f"Discarded {args.dream_id}")
    elif command == "versions":
        versions = store.list_versions()
        if args.json:
            _print_json(versions)
        else:
            for version in versions:
                print(f"{version['version']}\t{version['created_at']}\t{version['message']}")
    elif command == "rollback":
        revision = store.rollback(args.version_id)
        print(f"Restored {args.version_id} as v{revision:06d}")
    elif command == "status":
        _print_json(store.status())
    elif command == "doctor":
        report = store.doctor()
        _print_json(report)
        return 0 if report["ok"] else 1
    else:
        raise AssertionError(command)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return _run(args)
    except (DreamMemError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        print(f"dreammem: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
