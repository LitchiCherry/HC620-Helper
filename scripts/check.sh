#!/bin/bash
set -euo pipefail
project_dir="$(cd "$(dirname "$0")/.." && pwd)"
cd "$project_dir"
go_tool="${GO_BIN:-}"
if [ -z "$go_tool" ]; then go_tool="$(command -v go || true)"; fi
if [ -z "$go_tool" ] || [ ! -x "$go_tool" ]; then
    printf '%s\n' '未找到 Go，请通过 GO_BIN 指定 go 可执行文件。' >&2
    exit 1
fi
export GOCACHE="${GOCACHE:-${TMPDIR:-/tmp}/hc620-go-cache}"
export PYTHONDONTWRITEBYTECODE=1
python3 -m unittest discover -s tests/disk -p 'test_*.py' -v
for source in app/diskwww/app.js app/diskwww/host.js app/diskwww/select.js app/www/app.js; do node --check "$source"; done
node --test tests/disk/ui-contract.test.cjs tests/frontend.test.cjs
for lifecycle in cmd/*; do bash -n "$lifecycle"; done
cd app/server
"$go_tool" vet ./...
"$go_tool" test -race ./...
