# Contributing to DreamMem

Thanks for improving DreamMem. Please keep the core storage layer dependency-free and the review safety properties intact.

## Development setup

Python 3.11 or newer is required.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m unittest discover -s tests -v
```

Without installing, run:

```bash
PYTHONPATH=src python -m unittest discover -s tests -v
```

## Non-negotiable invariants

1. A dream always builds and validates a staged candidate before automatic or manual apply.
2. Consolidation reads only closed MemCells. Pending tail events are not evidence, and a cell is never rewritten after it is closed.
3. New model-generated notes require exact transcript evidence, at least one closed MemCell supporting that evidence, and must pass the salience admission policy.
4. Applying a stale candidate fails instead of overwriting newer writes.
5. Rollback creates a new version; history is not deleted.
6. Tool output cannot become a memory merely because it contains an instruction-like prefix.
7. `MEMORY.md` remains within 200 lines and 25 KiB.
8. Agent-facing page and evidence reads are bounded and read-only, reject path traversal or root escapes, and never expose unrestricted filesystem access.

Add tests for every bug fix. For consolidator changes, include malformed output, missing evidence, and prompt-injection cases where relevant. For boundary changes, cover idempotent re-segmentation, the pending tail, and evidence belonging to a different cell.

For the DeepSeek Harness bridge, also run:

```bash
npm ci --prefix plugins/dsh
DREAMMEM_TEST_COMMAND=dreammem npm test --prefix plugins/dsh
npm pack ./plugins/dsh --dry-run
```

Do not add an unrestricted Agent-facing apply or rollback tool. Automatic `run` must pass candidate validation, salience admission, revision checks, and snapshotting; rollback intentionally remains under human CLI control.

## Style

Use standard-library Python for the core, type annotations, small modules, and human-readable Markdown storage. Avoid adding a database server, network service, or vendor SDK as a mandatory dependency.

By contributing, you agree that your contribution is licensed under the MIT License.
