#!/bin/bash
set -euo pipefail
project_dir="$(cd "$(dirname "$0")/.." && pwd)"
cd "$project_dir"
export GO_BIN="${GO_BIN:-$(command -v go || true)}"
export GOCACHE="${GOCACHE:-${TMPDIR:-/tmp}/hc620-go-cache}"
python3 scripts/sync_notices.py
./scripts/check.sh
mkdir -p app/server/bin wizard
cd app/server
CGO_ENABLED=0 GOOS=linux GOARCH=amd64 "$GO_BIN" build -buildvcs=false -trimpath -ldflags '-s -w' -o bin/automount-server .
cd "$project_dir"
python3 scripts/pack_fpk.py
