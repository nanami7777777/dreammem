#!/usr/bin/env sh
set -eu

root="${1:-./.dreammem-demo}"
dreammem --root "$root" init
dreammem --root "$root" log "记住：项目测试统一使用 pytest，不要直接用 unittest 作为入口。" \
  --session demo --role user --topic testing --kind rule
dreammem --root "$root" log "pytest tests -q 通过。" \
  --session demo --role tool --tool-name bash
job="$(dreammem --root "$root" dream --provider heuristic --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')"
dreammem --root "$root" diff "$job"
printf '\nThe validated candidate was auto-applied. Use --review next time for manual approval.\nRollback remains available through: dreammem --root %s versions\n' "$root"
