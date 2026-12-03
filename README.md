# DreamMem

Local-first, file-based long-term memory for agents, with **reviewable dreaming**, evidence-linked notes, full-text recall, and versioned rollback.

DreamMem is an independent implementation inspired by Anthropic's [The components of agent memory](https://www.anthropic.com/research/components-of-agent-memory). It is not affiliated with Anthropic and is not a copy of Claude Code's internal implementation.

[中文说明](README.zh-CN.md) · [DSH plugin](plugins/dsh/README.md) · [Contributing](CONTRIBUTING.md) · [MIT License](LICENSE)

**DeepSeek Harness:** the native [DSH plugin](plugins/dsh/README.md) registers recall/remember/dream tools, injects bounded context through `agent/pre-step`, and captures sessions with idempotent host event IDs.

## Why DreamMem?

A memory directory is easy to create but hard to trust. DreamMem implements the complete lifecycle:

```text
append-only transcripts ─┐
                         ├─> consolidator ─> staging candidate ─> diff ─> apply or discard
existing memory notes ───┘                                      │
                                                                └─> versioned rollback
```

- **Four memory layers**: raw transcripts, evidence-linked notes, topic wikis, and a small injected `MEMORY.md` index.
- **No silent dreaming**: consolidation writes to staging; live memory changes only after an explicit `apply`.
- **Grounded model output**: every new model-generated note must cite an exact `session-id:event-id`.
- **Recoverable**: every mutation creates a snapshot. Rollback restores a snapshot as a new version instead of deleting history.
- **Local and portable**: Markdown, JSONL, and SQLite. Python standard library only; no mandatory vector database or model vendor.
- **Tamper-evident logs**: transcript events form a SHA-256 hash chain checked by `doctor`.
- **Bounded injection**: `MEMORY.md` is limited to 200 lines and 25 KiB.

## Requirements

- Python 3.11+
- No runtime package dependencies
- Optional: [Ollama](https://ollama.com/) for local semantic consolidation

## Install and run

```bash
git clone https://github.com/nanami7777777/dreammem.git
cd dreammem
python3 -m pip install -e .
dreammem init
```

Without installing:

```bash
PYTHONPATH=src python3 -m dreammem --root .dreammem init
```

The default root is `.dreammem` in the current directory. Set `DREAMMEM_HOME` or pass `--root` to use another location.

## Five-minute workflow

```bash
# 1. Preserve the original event. --remember explicitly marks a candidate.
dreammem log "Run project tests with pytest." \
  --session demo --role user --remember --topic testing --kind rule

# 2. Tool output remains evidence, but cannot self-promote into memory.
dreammem log "pytest tests -q passed." \
  --session demo --role tool --tool-name bash

# 3. Build a candidate without changing live memory.
dreammem dream --provider heuristic --session demo

# 4. Inspect the candidate, then apply or discard it.
dreammem diff <dream-id>
dreammem apply <dream-id>
# dreammem discard <dream-id>

# 5. Search only when the small index is insufficient.
dreammem recall "pytest" --show

# 6. Verify hashes, evidence, metadata, and index limits.
dreammem doctor
```

For scripting, `dream --json` emits only job metadata:

```bash
job="$(dreammem dream --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
dreammem diff "$job"
```

Run the included example with `sh examples/demo.sh /tmp/dreammem-demo` after installation.

## Write a note directly

```bash
dreammem remember "Use pnpm for this repository." \
  --kind rule --topic tooling --status confirmed --tag javascript
```

Manual notes may omit evidence. To attach evidence, first log an event, then pass its exact reference:

```bash
dreammem remember "Use pnpm for this repository." \
  --kind rule --status confirmed --session demo --evidence demo:<event-id>
```

Unknown evidence is rejected. Valid kinds are `fact`, `preference`, `decision`, `rule`, `failure`, and `reference`. Notes are `confirmed`, `unverified`, or `superseded`; superseded notes stay on disk for audit but disappear from recall and the injected index.

## Dreaming backends

### Heuristic: deterministic and fully offline

The default backend:

- extracts events explicitly marked with `--remember`;
- recognizes `/remember ...`, `记住：...`, and `记住:...` only in user/system events;
- deduplicates normalized note content and marks losers superseded;
- generates small topic wiki pages with note links and evidence;
- performs **no semantic inference** and does not claim to correct facts intelligently.

### Ollama: local semantic consolidation

Start Ollama and pull a model that reliably follows JSON instructions, then run:

```bash
dreammem dream --provider ollama --model <local-model> \
  --session demo --instructions "Prioritize tested project rules and supersede stale commands."
```

Ollama defaults to `http://127.0.0.1:11434`; override with `--url`. Model output is untrusted: malformed JSON, unsafe paths, unknown evidence, and ungrounded new notes fail the job without changing live memory. Always review the diff.

### External command: bring any model or agent

```bash
dreammem dream --provider command \
  --command "python3 examples/command_dreamer.py"
```

The adapter receives one JSON object on stdin with `system_prompt`, `instructions`, `notes`, and `transcripts`. It must write one JSON object to stdout:

```json
{
  "upserts": [
    {
      "kind": "rule",
      "topic": "testing",
      "status": "confirmed",
      "content": "Run tests with pytest.",
      "session_ids": ["demo"],
      "evidence": ["demo:evt_..."],
      "supersedes": []
    }
  ],
  "wiki": [{"path": "testing.md", "content": "# Testing\n..."}]
}
```

An existing note `id` updates that note; omitting `id` creates a new note and therefore requires valid evidence. See [`examples/command_dreamer.py`](examples/command_dreamer.py).

## Storage layout

```text
.dreammem/
├── config.json
├── state.json
├── index.sqlite3
├── memory/
│   ├── MEMORY.md
│   ├── notes/<topic>/<note-id>.md
│   └── wiki/<topic>.md
├── transcripts/<session-id>.jsonl
├── staging/<dream-id>/
│   ├── job.json
│   ├── proposal.json
│   └── candidate/
└── versions/v000001/ ... vNNNNNN/
```

Notes use JSON-valued YAML front matter, so the files are both valid Markdown and parseable without a YAML dependency. SQLite FTS5 is used when available; substring matching remains available as a fallback, including for Chinese text.

## Versions and rollback

```bash
dreammem versions
dreammem rollback v000003
dreammem status
```

A candidate records its base revision. If live memory changes before `apply`, DreamMem rejects the stale candidate rather than overwriting newer work.

## Security and limitations

- Transcripts and memories are plaintext. Protect the store like any other sensitive local data.
- Evidence proves that text occurred in a transcript, **not that the statement is true**. Use `confirmed` only after verification against current reality.
- Prompt injection can influence a model consolidator. Staging review and evidence validation reduce risk; they do not make model output authoritative.
- The store is designed for a single local user, not concurrent multi-tenant service use.
- Heuristic deduplication is exact after whitespace/case normalization, not semantic similarity.
- DreamMem does not yet provide hosted synchronization, vector search, automatic scheduling, or a complete benchmark suite.

## Development

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests
```

Contributions are welcome. Preserve the safety invariants in [CONTRIBUTING.md](CONTRIBUTING.md).

## License

MIT. See [LICENSE](LICENSE).
