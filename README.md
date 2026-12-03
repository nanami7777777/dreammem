# DreamMem

**Local-first, reviewable, and recoverable long-term memory for agents.**

DreamMem separates raw conversations, durable memory, and context injection. Agents can remember across sessions while people retain a clear view of what was remembered, which evidence supports it, and how to undo it.

[![Tests](https://github.com/nanami7777777/dreammem/actions/workflows/test.yml/badge.svg)](https://github.com/nanami7777777/dreammem/actions/workflows/test.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[中文说明](README.zh-CN.md) · [Features](#features) · [Architecture](#architecture) · [Quickstart](#quickstart) · [DSH plugin](plugins/dsh/README.md) · [Contributing](CONTRIBUTING.md)

> DreamMem is an independent implementation inspired by Anthropic's [The components of agent memory](https://www.anthropic.com/research/components-of-agent-memory). It is not affiliated with Anthropic and is not a copy of Claude Code's internal implementation.

## Features

- **Reviewable dreaming**: consolidation writes to `staging/`; people inspect a `diff` and explicitly `apply` or `discard` it. Models never silently rewrite live memory.
- **Traceable evidence**: every new model-generated note must cite a real `session-id:event-id`. Raw events, memory notes, and topic knowledge remain linked.
- **Four memory layers**: raw transcripts, evidence-linked notes, topic wikis, and a small startup index have distinct responsibilities instead of growing one unbounded `MEMORY.md`.
- **Recoverable version history**: every live mutation creates a full snapshot. Rollback creates a new version rather than erasing history, and stale candidates are rejected.
- **Bounded context with on-demand recall**: `MEMORY.md` is limited to 200 lines and 25 KiB. SQLite FTS5 retrieves full memories, with substring fallback when FTS5 or Chinese tokenization is insufficient.
- **Local, portable, and model-agnostic**: Markdown, JSONL, and SQLite only. The Python core has no runtime package dependencies and supports deterministic consolidation, local Ollama models, and external model adapters.
- **Auditable logs and explicit trust boundaries**: raw JSONL events form a SHA-256 hash chain; `doctor` checks hashes, evidence, metadata, and index limits. Evidence and factual truth remain separate concerns.

## Architecture

### End-to-end flow

DreamMem separates evidence capture, memory consolidation, change review, and context injection into independently inspectable paths:

```mermaid
flowchart LR
    Host["Agent / CLI / DSH plugin"]
    Raw[("transcripts/<br/>raw events + hash chain")]
    Consolidator["Consolidator<br/>Heuristic · Ollama · Command"]
    Staging["staging/<br/>candidate memory"]
    Review{"Human review<br/>diff"}
    Live[("memory/<br/>notes + wiki")]
    Versions[("versions/<br/>full snapshots")]
    Index["MEMORY.md<br/>bounded startup index"]
    Search["SQLite FTS5<br/>substring fallback"]
    Context["Agent context"]
    Rejected["Candidate rejected<br/>live memory unchanged"]

    Host -->|"capture events"| Raw
    Raw --> Consolidator
    Live -->|"existing memory"| Consolidator
    Consolidator --> Staging --> Review
    Review -->|"apply: check base revision"| Live
    Review -->|"discard"| Rejected
    Live -->|"every live mutation"| Versions
    Versions -->|"rollback as new version"| Live
    Live --> Index -->|"startup injection"| Context
    Live --> Search -->|"on-demand recall"| Context
```

Core invariants:

1. Raw transcripts are append-only; consolidators never modify their evidence.
2. Consolidators write only candidates; model output has no direct path to live memory.
3. New model notes require valid evidence, and tool output cannot promote itself into durable memory through a text prefix.
4. `apply` checks the candidate's base revision so a review cannot overwrite newer changes.
5. Startup injection contains only the bounded index. Full memories are recalled on demand and treated as untrusted context.

### Four memory layers

| Layer | Location | Responsibility |
| --- | --- | --- |
| Raw evidence | `transcripts/<session-id>.jsonl` | Preserve user, assistant, system, and tool events as an auditable source record |
| Memory notes | `memory/notes/<topic>/<note-id>.md` | Store facts, preferences, decisions, rules, failures, and references with status and evidence |
| Topic knowledge | `memory/wiki/<topic>.md` | Organize linked notes and their sources into readable long-term knowledge |
| Injection index | `memory/MEMORY.md` | Provide a small navigation document loaded at startup, not a copy of every memory |

SQLite is a retrieval index, not a replacement for the auditable files above. Notes use JSON-valued YAML front matter, keeping them readable as Markdown and parseable without a YAML dependency.

### Module map

| Module | Responsibility |
| --- | --- |
| [`src/dreammem/models.py`](src/dreammem/models.py) | Data models and serialization for notes, proposals, and recall results |
| [`src/dreammem/store.py`](src/dreammem/store.py) | Raw events, candidate isolation, evidence validation, versions, apply, and rollback |
| [`src/dreammem/consolidate.py`](src/dreammem/consolidate.py) | Heuristic, Ollama, and external-command consolidators |
| [`src/dreammem/index.py`](src/dreammem/index.py) | Bounded `MEMORY.md`, FTS5 indexing, and substring recall |
| [`src/dreammem/cli.py`](src/dreammem/cli.py) | Command-line interface for people and host integrations |
| [`plugins/dsh/`](plugins/dsh/) | DSH tool registration, context injection, and idempotent session capture |

## Quickstart

DreamMem requires Python 3.11 or newer and has no runtime package dependencies.

### Install

```bash
git clone https://github.com/nanami7777777/dreammem.git
cd dreammem
python3 -m pip install -e .
dreammem init
```

Run without installing:

```bash
PYTHONPATH=src python3 -m dreammem --root .dreammem init
```

The default root is `.dreammem` in the current directory. Set `DREAMMEM_HOME` or pass `--root` to use another location.

### Complete one memory lifecycle

```bash
# 1. Preserve the original event; --remember explicitly marks a candidate.
dreammem log "Run project tests with pytest." \
  --session demo --role user --remember --topic testing --kind rule

# 2. Tool output remains evidence but cannot promote itself into memory.
dreammem log "pytest tests -q passed." \
  --session demo --role tool --tool-name bash

# 3. Build a candidate without changing live memory.
dreammem dream --provider heuristic --session demo

# 4. Inspect the candidate, then apply or discard it.
dreammem diff <dream-id>
dreammem apply <dream-id>
# dreammem discard <dream-id>

# 5. Retrieve full memories only when needed.
dreammem recall "pytest" --show

# 6. Verify hashes, evidence, metadata, and index limits.
dreammem doctor
```

After installation, run `sh examples/demo.sh /tmp/dreammem-demo` for a complete example. For machine-readable scripting:

```bash
job="$(dreammem dream --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
dreammem diff "$job"
```

## DeepSeek Harness integration

The native [DSH plugin](plugins/dsh/README.md) provides:

- `dreammem_recall`, `dreammem_remember`, and `dreammem_dream` tools;
- bounded index and relevant-memory injection through `agent/pre-step`;
- user, assistant, and tool-event capture when a session becomes idle, with external event IDs preventing duplicate writes;
- candidate proposal, diff, and discard access for agents, while apply and rollback remain under human CLI control.

```bash
dsh plugin --profile web add "github:nanami7777777/dreammem#path:/plugins/dsh"
```

See the [DSH plugin guide](plugins/dsh/README.md) for configuration, local development installation, and validation scope. Integration tests use real DSH packages, a simulated lifecycle, and the real DreamMem CLI; Web/Desktop UI validation has not yet been performed.

## Consolidation backends

| Provider | Best for | Boundary |
| --- | --- | --- |
| `heuristic` | Deterministic, offline consolidation by default | Extracts explicit markers only; no semantic inference |
| `ollama` | Semantic consolidation with a local model | Model output still requires evidence validation and human review |
| `command` | Any model, agent, or custom pipeline | Exchanges JSON over stdin/stdout |

### Heuristic: deterministic and fully offline

The default backend:

- extracts events explicitly marked with `--remember`;
- recognizes `/remember` and `记住：` prefixes only in user or system events;
- deduplicates normalized note content and marks replaced entries as `superseded`;
- generates topic wiki pages with source links.

Tool events containing “记住：” are not automatically extracted, reducing prompt-injection exposure. This backend does not claim intelligent fact correction or semantic deduplication.

### Ollama: local semantic consolidation

```bash
dreammem dream --provider ollama --model <local-model> \
  --session demo --instructions "Prioritize tested project rules and supersede stale commands."
```

Ollama defaults to `http://127.0.0.1:11434`; override with `--url`. Malformed JSON, unsafe paths, unknown evidence, and ungrounded new notes fail the job without changing live memory.

### External command: bring any model or agent

```bash
dreammem dream --provider command \
  --command "python3 examples/command_dreamer.py"
```

The adapter receives one JSON object on stdin with `system_prompt`, `instructions`, `notes`, and `transcripts`. It returns `upserts` and `wiki` on stdout.

<details>
<summary>View the external-command response format</summary>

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

An existing note `id` updates that note; omitting `id` creates a new note and therefore requires valid evidence. See [`examples/command_dreamer.py`](examples/command_dreamer.py) for a complete adapter.

</details>

## Direct writes and evidence

```bash
dreammem remember "Use pnpm for this repository." \
  --kind rule --topic tooling --status confirmed --tag javascript
```

Valid kinds are `fact`, `preference`, `decision`, `rule`, `failure`, and `reference`. Statuses are `confirmed`, `unverified`, and `superseded`. Superseded notes remain on disk for audit but disappear from recall and the startup index.

Manual notes may omit evidence; new model-generated notes must include it. To attach an existing event:

```bash
dreammem remember "Use pnpm for this repository." \
  --kind rule --status confirmed --session demo --evidence demo:<event-id>
```

Unknown evidence is rejected. **Evidence proves that text occurred in a transcript, not that the statement is true.** Verify memories against current code and reality before relying on them.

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

## Versions and rollback

```bash
dreammem versions
dreammem rollback v000003
dreammem status
```

A candidate records its base revision. If live memory changes before `apply`, DreamMem rejects the stale candidate rather than overwriting newer work. Rollback also creates a new version, so the restoration itself remains auditable.

## Security and limitations

- Designed for a single local user, not a concurrent multi-tenant service.
- Transcripts and memories are plaintext. Protect the store like any other sensitive local data.
- Evidence validation is not fact validation; a model can still misinterpret a valid source.
- A model consolidator can be influenced by prompt injection. Candidate isolation, evidence validation, and human review reduce risk but do not make model output authoritative.
- Default deduplication is exact after whitespace and case normalization, not semantic similarity.
- DreamMem does not yet provide hosted synchronization, vector search, automatic scheduling, or a complete benchmark suite.

## Development

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
python3 -m compileall -q src tests

npm ci --prefix plugins/dsh
DREAMMEM_TEST_COMMAND=dreammem npm test --prefix plugins/dsh
npm pack ./plugins/dsh --dry-run
```

Contributions are welcome. Preserve the safety invariants in [CONTRIBUTING.md](CONTRIBUTING.md) and add tests for bug fixes.

## License

MIT. See [LICENSE](LICENSE).
