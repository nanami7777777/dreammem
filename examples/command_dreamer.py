#!/usr/bin/env python3
"""Minimal external-command consolidator example.

Usage:
  dreammem dream --provider command --command "python3 examples/command_dreamer.py"
"""

import hashlib
import json
import sys

request = json.load(sys.stdin)
known_evidence = {
    evidence
    for note in request["notes"]
    for evidence in note.get("evidence", [])
}
upserts = []
for session_id, events in request["transcripts"].items():
    for event in events:
        evidence = f"{session_id}:{event['id']}"
        if not event.get("metadata", {}).get("remember") or evidence in known_evidence:
            continue
        upserts.append({
            "id": "note_" + hashlib.sha256(evidence.encode()).hexdigest()[:12],
            "kind": event.get("metadata", {}).get("kind") or "fact",
            "topic": event.get("metadata", {}).get("topic") or "general",
            "status": "unverified",
            "salience": 1.0,
            "content": event["content"],
            "session_ids": [session_id],
            "evidence": [evidence],
            "tags": event.get("metadata", {}).get("tags", []),
            "supersedes": [],
        })
print(json.dumps({"upserts": upserts, "wiki": []}, ensure_ascii=False))
