# DreamMem

**Local-first, automatically consolidated, auditable, and recoverable long-term memory for agents.**

DreamMem separates raw conversations, durable memory, and context injection. Agents can remember across sessions while people retain a clear view of what was remembered, which evidence supports it, and how to undo it.

[![Tests](https://github.com/nanami7777777/dreammem/actions/workflows/test.yml/badge.svg)](https://github.com/nanami7777777/dreammem/actions/workflows/test.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[中文说明](README.zh-CN.md) · [Features](#features) · [Architecture](#architecture) · [Quickstart](#quickstart) · [DSH plugin](plugins/dsh/README.md) · [Contributing](CONTRIBUTING.md)

> DreamMem is an independent implementation inspired by Anthropic's [The components of agent memory](https://www.anthropic.com/research/components-of-agent-memory). It is not affiliated with Anthropic and is not a copy of Claude Code's internal implementation. Its admission and offline-consolidation design also references [EverOS](https://github.com/EverMind-AI/EverOS) (Apache-2.0); no EverOS code is copied directly.

## Features

- **Automatic, auditable dreaming**: validated changes are applied and snapshotted by default; `--review` switches to an explicit `diff → apply/discard` workflow.
- **Salience and hierarchy maintenance**: every note carries `salience`; low-scoring new notes are rejected, while the startup index prioritizes importance, confirmation, and recency.
- **Traceable evidence and semantic correction**: new model notes must cite real `session-id:event-id` references. Corrections to existing notes require current transcript evidence, allowing models to fix memory against original events.
- **MemCell boundaries**: raw events are cut into immutable, closed MemCells before consolidation; the open tail stays pending, and notes record the cell that supports their evidence.
- **Four memory layers**: raw transcripts, evidence-linked notes, topic wikis, and a small startup index have distinct responsibilities instead of growing one unbounded `MEMORY.md`.
- **Recoverable version history**: every live mutation creates a full snapshot. Rollback creates a new version rather than erasing history, and stale candidates are rejected.
- **Bounded startup with agent-led recall**: only `MEMORY.md` (up to 200 lines and 25 KiB) is injected automatically. The main agent searches compact candidates, reads selected notes or wikis, follows links, and inspects original evidence instead of receiving every match upfront.
- **Mixed-source lexical retrieval**: SQLite FTS5/BM25 searches notes, wikis, and raw transcripts, with substring fallback including Chinese text. The agent controls the retrieval loop; the underlying search is deliberately not presented as vector or semantic search.
- **Cross-session, multi-pass consolidation**: run one to five passes with current wiki state, produce evidence-linked cross-session syntheses, and maintain an automatic wiki index.
- **Local, portable, and model-agnostic**: Markdown, JSONL, and SQLite only. The Python core has no runtime package dependencies and supports deterministic consolidation, local Ollama models, and external model adapters.
- **Auditable logs and explicit trust boundaries**: raw JSONL events form a SHA-256 hash chain; `doctor` checks hashes, evidence, metadata, and index limits. Evidence and factual truth remain separate concerns.

## Architecture

### End-to-end flow

DreamMem separates evidence capture, memory consolidation, policy validation, and context injection into independently inspectable paths:

```mermaid
flowchart LR
    Host["Agent / CLI / DSH plugin"]
    Raw[("transcripts/<br/>raw events + hash chain")]
    Cells[("memcells.sqlite3<br/>closed MemCells")]
    Consolidator["Consolidator<br/>Heuristic · Ollama · Command"]
    Staging["staging/<br/>candidate memory"]
    Review{"Write policy<br/>auto / review"}
    Live[("memory/<br/>notes + wiki")]
    Versions[("versions/<br/>full snapshots")]
    Index["MEMORY.md<br/>bounded startup index"]
    Search["SQLite FTS5<br/>substring fallback"]
    Context["Agent context"]
    Rejected["Candidate rejected<br/>live memory unchanged"]

    Host -->|"capture events"| Raw
    Raw -->|"pending events"| Cells
    Cells -->|"closed cells only"| Consolidator
    Live -->|"existing memory"| Consolidator
    Consolidator --> Staging --> Review
    Review -->|"auto: validate and apply"| Live
    Review -->|"review: diff + apply"| Live
    Review -->|"low score or discard"| Rejected
    Live -->|"every live mutation"| Versions
    Versions -->|"rollback as new version"| Live
    Live --> Index -->|"startup injection"| Context
    Raw --> Search
    Live --> Search -->|"on-demand recall"| Context
```

Core invariants:

1. Raw transcripts are append-only; consolidators never modify their evidence.
2. Raw events are cut into immutable MemCells before consolidation. Only closed cells are consolidated; the open tail stays pending and is not evidence yet.
3. Consolidators write only candidates; model output must pass store validation and the write policy instead of directly modifying live memory.
4. New model notes require valid evidence, at least one closed MemCell, and sufficient `salience`; tool output cannot promote itself into durable memory through a text prefix.
5. Automatic and manual `apply` both check the candidate's base revision so consolidation cannot overwrite newer changes.
6. No-op runs create no version; every actual mutation remains inspectable with diff and recoverable with rollback.
7. Startup injection contains only the bounded index. Full memories are recalled on demand and treated as untrusted context.

### Four memory layers

| Layer | Location | Responsibility |
| --- | --- | --- |
| Raw evidence | `transcripts/<session-id>.jsonl` | Preserve user, assistant, system, and tool events as an auditable, directly searchable source record |
| Memory notes | `memory/notes/<topic>/<note-id>.md` | Store facts, preferences, decisions, rules, failures, and references with status, salience, and evidence |
| Topic knowledge | `memory/wiki/<topic>.md` | Organize linked notes and their sources into readable long-term knowledge |
| Injection index | `memory/MEMORY.md` | Provide a small navigation document loaded at startup, not a copy of every memory |

SQLite is a retrieval index, not a replacement for the auditable files above. Notes use JSON-valued YAML front matter, keeping them readable as Markdown and parseable without a YAML dependency.

### MemCell boundaries

Summarizing directly from a raw append-only log has a structural problem: the newest events are still being produced, so any note built from them can be invalidated by the next message. DreamMem therefore cuts transcripts into **MemCells** first, and consolidation only ever reads closed cells. A MemCell is a slice of evidence, not a memory: it is immutable, it owns each of its events exactly once, and it records why it was closed.

```text
transcripts/<session>.jsonl   append-only, hash-chained
        │
        │  events not yet in the ledger
        ▼
  boundary detector ──► Cuts(ends, tail_start)
        │                       │
        │ ends                  │ tail
        ▼                       ▼
  closed MemCell ────────► pending buffer
  (immutable, hashed)      (not evidence yet)
        │
        ▼
     dream()  ──► notes with memcell_ids
```

The default detector is deterministic and turn-aware:

| Rule | `cut_reason` | Behavior |
| --- | --- | --- |
| A new direct user message arrives after the cell already contains a user message and assistant/tool activity | `user-turn` | Close the current cell, start a new one |
| Consecutive user messages | — | Kept together, so one task is not split into fragments |
| Cell reaches 40 events | `event-limit` | Hard cap |
| Cell reaches 24,000 characters | `char-limit` | Hard cap |
| `final=True` (`dream`, `segment --final`, DSH idle flush) | `final` | Close the tail |

Everything after the last cut stays as `tail`. A tail is deliberately **not** evidence: `dream` runs with `final=True`, so a session is fully closed before consolidation, while interactive `segment` without `--final` lets a live session accumulate without prematurely freezing an in-progress turn.

Each closed cell is written to `memcells.sqlite3` with a deterministic `mc_` identifier derived from its event set, so re-running segmentation never duplicates a cell and a replayed message is not cut twice. Notes carry `memcell_ids`, and the store validates that every declared cell is either supported by the note's evidence or inherited from the event that produced it — a model cannot attach a note to an unrelated conversation slice.

Boundary detection is a protocol (`BoundaryOperator`), so a semantic, model-driven cutter can replace the deterministic one without touching the store. Only the deterministic implementation ships today.

### Progressive, agent-led recall

The default retrieval path puts the main agent in control instead of running a separate memory agent or eagerly injecting full search results:

```text
bounded MEMORY.md index
  → recall(query): compact candidates
  → read(wiki/... or notes/...): full page, links, and citations
  → read(linked page): navigate when needed
  → evidence(session:event): bounded original-transcript window
  → rewrite the query or stop when sufficient
```

`dreammem recall` returns summaries by default; `--show` retains the old full-content behavior. `dreammem read` accepts only `MEMORY.md`, `notes/**/*.md`, and `wiki/**/*.md`. `dreammem evidence` accepts `session-id:event-id` or `transcripts/session.jsonl#event-id`. Page bodies and evidence windows have explicit character budgets, and unsafe paths or root escapes are rejected. Reads do not advance the memory revision.

This is **agentic navigation over lexical search**, not vector search: FTS5/BM25 and substring matching find candidates, while the main agent decides what to open, whether to follow links, and when evidence is sufficient.

### Module map

| Module | Responsibility |
| --- | --- |
| [`src/dreammem/models.py`](src/dreammem/models.py) | Data models and serialization for notes, MemCells, proposals, and recall results |
| [`src/dreammem/boundary.py`](src/dreammem/boundary.py) | Deterministic turn-aware MemCell segmentation and the `BoundaryOperator` protocol |
| [`src/dreammem/store.py`](src/dreammem/store.py) | Raw events, MemCell ledger, candidate isolation, evidence validation, bounded page/evidence reads, versions, apply, and rollback |
| [`src/dreammem/consolidate.py`](src/dreammem/consolidate.py) | Heuristic, Ollama, and external-command consolidators |
| [`src/dreammem/index.py`](src/dreammem/index.py) | Bounded `MEMORY.md`, FTS5 indexing, and substring recall |
| [`src/dreammem/cli.py`](src/dreammem/cli.py) | Command-line interface for people and host integrations |
| [`src/dreammem/learning.py`](src/dreammem/learning.py) | Verifier-driven learning-loop contract and TODO; intentionally not implemented yet |
| [`plugins/dsh/`](plugins/dsh/) | DSH tools, context injection, session capture, and idle-time automatic dreaming |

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

# 3. Segment raw events into closed MemCells, then consolidate them.
dreammem segment --session demo --final
dreammem memcells --session demo
dreammem dream --provider heuristic --session demo

# 4. Inspect any run later, including an automatically applied dream.
dreammem diff <dream-id>

# 5. Search compact candidates, then read only the selected wiki page.
dreammem recall "pytest"
dreammem read wiki/testing.md

# 6. Inspect a cited event and its surrounding original context.
dreammem evidence demo:<event-id> --before 2 --after 2

# 7. Verify hashes, evidence, metadata, and index limits.
dreammem doctor

# Optional: create a candidate and apply it only after human review.
dreammem dream --review
dreammem diff <dream-id>
dreammem apply <dream-id>
# dreammem discard <dream-id>
```

After installation, run `sh examples/demo.sh /tmp/dreammem-demo` for a complete example. For machine-readable scripting:

```bash
job="$(dreammem dream --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
dreammem diff "$job"
```

## DeepSeek Harness integration

The native [DSH plugin](plugins/dsh/README.md) provides:

- five tools: `dreammem_recall`, `dreammem_read`, `dreammem_evidence`, `dreammem_remember`, and `dreammem_dream`;
- one bounded `MEMORY.md` injection per session through `agent/pre-step`, plus instructions for main-agent-led progressive recall;
- compact candidate search, full note/wiki reads, link navigation, and bounded original-evidence windows;
- optional `autoRecall: true` compatibility mode that eagerly injects full memories for new direct user queries;
- user, assistant, and tool-event capture when a session becomes idle, with external event IDs preventing duplicate writes;
- automatic segmentation into closed MemCells, then automatic dreaming when new events arrive, without duplicate consolidation on repeated idle notifications;
- `dreammem_dream run` for validated automatic changes and `propose` for human-reviewed candidates; rollback remains under human CLI control.

```bash
dsh plugin --profile web add "github:nanami7777777/dreammem#path:/plugins/dsh"
```

See the [DSH plugin guide](plugins/dsh/README.md) for configuration, local development installation, and validation scope. Integration tests use real DSH packages, a simulated lifecycle, and the real DreamMem CLI; Web/Desktop UI validation has not yet been performed.

## Consolidation backends

| Provider | Best for | Boundary |
| --- | --- | --- |
| `heuristic` | Deterministic, offline consolidation by default | Extracts explicit markers only; no semantic inference |
| `ollama` | Semantic correction, synthesis, and consolidation with a local model | Evidence and admission checks still apply; human review is optional |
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

Ollama defaults to `http://127.0.0.1:11434`; override with `--url`. The model evaluates future usefulness, corrects notes against raw events, and looks for evidence-backed cross-session patterns. Malformed JSON, unsafe paths, unknown evidence, and ungrounded new notes fail the job without changing live memory.

Use `--passes 2` to let the consolidator inspect the notes and wiki produced by its previous pass, then fill gaps or correct them. Processing stops early when a pass makes no change. `--min-salience` controls admission for new notes. Semantic correction still depends on model quality: evidence validation proves that a reference exists, not that the correction is right.

### External command: bring any model or agent

```bash
dreammem dream --provider command \
  --command "python3 examples/command_dreamer.py"
```

The adapter receives one JSON object on stdin with `system_prompt`, `instructions`, `notes`, `memcells`, and the current `wiki`. `memcells` contains only closed cells, each with its `id`, `session_id`, `cut_reason`, and `events`. It returns `upserts` and `wiki` on stdout. Each multi-pass iteration receives the state produced by the previous pass.

<details>
<summary>View the external-command response format</summary>

```json
{
  "upserts": [
    {
      "kind": "rule",
      "topic": "testing",
      "status": "confirmed",
      "salience": 0.9,
      "content": "Run tests with pytest.",
      "session_ids": ["demo"],
      "evidence": ["demo:evt_..."],
      "memcell_ids": ["mc_..."],
      "supersedes": []
    }
  ],
  "wiki": [{"path": "testing.md", "content": "# Testing\n..."}]
}
```

An existing note `id` updates that note; omitting `id` creates a new note and therefore requires valid evidence and a closed MemCell. `memcell_ids` is optional — DreamMem infers the cells from `evidence` — but a declared cell that its evidence does not support is rejected. See [`examples/command_dreamer.py`](examples/command_dreamer.py) for a complete adapter.

</details>

## Direct writes and evidence

```bash
dreammem remember "Use pnpm for this repository." \
  --kind rule --topic tooling --status confirmed --tag javascript
```

Valid kinds are `fact`, `preference`, `decision`, `rule`, `failure`, and `reference`. Statuses are `confirmed`, `unverified`, and `superseded`. Set `--salience 0.9` to control index priority; direct writes default to `1.0`. Superseded notes remain on disk for audit but disappear from recall and the startup index.

Manual notes may omit evidence; new model-generated notes must include it. When the cited events belong to a closed MemCell, the note inherits that cell automatically. To attach an existing event:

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
├── memcells.sqlite3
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

`memcells.sqlite3` holds the ledger: `memcells` records each closed cell's session, time range, cut reason, event count, and content hash; `memcell_events` maps every event to exactly one cell, which is also how DreamMem knows which events are still pending.

```bash
dreammem segment              # close cells for every session, keep the tail open
dreammem segment --session demo --final   # also close the tail
dreammem memcells --session demo          # list closed cells
dreammem status                           # memcell and pending-event counts
```

Segmenting is idempotent: the same events always produce the same `mc_` identifier, so repeated runs add nothing. `dream` segments with `final=True` before consolidating, so a normal consolidation never reads a half-finished turn.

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
- A model consolidator can be influenced by prompt injection. Candidate isolation, evidence and admission checks, and snapshots reduce risk; sensitive projects should enable `--review` rather than trusting automatic corrections.
- Automatic application automates the workflow, not factual correctness. Roll back to a prior version when memory pollution is discovered.
- Default deduplication is exact after whitespace and case normalization, not semantic similarity.
- `learning.py` currently defines only the learning-loop contract and TODO; autonomous hypothesis testing is not implemented.
- MemCell boundaries are deterministic turn/fixed-limit cuts today. `BoundaryOperator` is the extension point for a semantic cutter, which is not implemented.
- DreamMem does not yet provide hosted synchronization, vector search, cron scheduling, or a complete memory-quality benchmark suite.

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
