#!/usr/bin/env bash

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROVIDER_LOG="${PROVIDER_LOG:-/tmp/madhack-provider.log}"
CONSUMER_LOG="${CONSUMER_LOG:-/tmp/madhack-consumer.log}"

cd "$ROOT_DIR"

echo "Starting provider on http://localhost:8000"
python provider/main.py >"$PROVIDER_LOG" 2>&1 &
PROVIDER_PID=$!

echo "Starting consumer on http://localhost:8001"
python consumer/main.py >"$CONSUMER_LOG" 2>&1 &
CONSUMER_PID=$!

echo "Provider PID: $PROVIDER_PID"
echo "Consumer PID: $CONSUMER_PID"
echo "Provider log: $PROVIDER_LOG"
echo "Consumer log: $CONSUMER_LOG"

cleanup() {
  kill "$PROVIDER_PID" "$CONSUMER_PID" 2>/dev/null || true
}

trap cleanup EXIT INT TERM

wait "$PROVIDER_PID" "$CONSUMER_PID"
