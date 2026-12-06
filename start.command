#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
ROOT="$PWD"
# Keep data local; the backend listens only on loopback.
for cmd in python3 curl; do
  command -v "$cmd" >/dev/null || { echo "Missing $cmd. Install Python 3.11+ (3.12 recommended)."; exit 1; }
done
python3 -c 'import sys; assert sys.version_info >= (3,10), "Python 3.10+ required"'
if command -v lsof >/dev/null && lsof -nP -iTCP:8765 -sTCP:LISTEN >/dev/null 2>&1; then
  echo "Port 8765 is occupied. Stop the old Bio-Med Pipeline Atlas server (Ctrl+C) and run again."; exit 1
fi
cd "$ROOT/neurobuddy-coach"
if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi
.venv/bin/python -m pip install -r requirements.txt
BACKEND_PID=''
cleanup() { if [ -n "$BACKEND_PID" ]; then kill "$BACKEND_PID" 2>/dev/null || true; fi; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
.venv/bin/python -m uvicorn backend.app:app --host 127.0.0.1 --port 8765 & BACKEND_PID=$!
URL=http://127.0.0.1:8765/#atlas
ready=0
for i in $(seq 1 120); do
  if ! kill -0 "$BACKEND_PID" 2>/dev/null; then echo 'The backend stopped. See the errors above.'; exit 1; fi
  if curl -fsS --max-time 2 http://127.0.0.1:8765/api/v2/health >/dev/null 2>&1; then ready=1; break; fi
  sleep 1
done
if [ "$ready" != 1 ]; then echo 'The backend did not become ready.'; exit 1; fi
echo "Bio-Med Pipeline Atlas: $URL"
echo 'Running. Press Ctrl+C to stop.'
if command -v open >/dev/null; then open "$URL" || true; elif command -v xdg-open >/dev/null; then xdg-open "$URL" >/dev/null 2>&1 || true; fi
wait "$BACKEND_PID"
echo 'The backend stopped. See the errors above.'; exit 1
