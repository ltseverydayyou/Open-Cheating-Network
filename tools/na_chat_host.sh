#!/usr/bin/env bash
set -eu

repo="$HOME/Open-Cheating-Network"
cd "$repo"
mkdir -p "$HOME/.na-chat"
command -v flock >/dev/null || { echo 'Install flock with pkg install util-linux'; exit 1; }
exec 9>"$HOME/.na-chat/host.lock"
flock -n 9 || { echo 'NA Chat host is already running.'; exit 1; }
command -v curl >/dev/null
if curl -fsS --max-time 3 http://127.0.0.1:8000/healthz >/dev/null 2>&1; then
  echo 'NA Chat is already listening on port 8000.'
  exit 0
fi
GIT_TERMINAL_PROMPT=0 git pull --ff-only || echo 'Git update failed. Starting the local checkout.'
test -r Main.py
command -v python >/dev/null
if command -v termux-wake-lock >/dev/null; then termux-wake-lock; fi

pid=''
stop() {
  if [ -n "$pid" ]; then
    kill -TERM "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
  fi
}
trap stop EXIT
trap 'exit 0' INT TERM HUP

delay=3
while :; do
  started=$SECONDS
  PORT=8000 python -u Main.py 9>&- &
  pid=$!
  wait "$pid" || true
  pid=''
  if (( SECONDS - started >= 60 )); then delay=3; fi
  echo "NA Chat host exited. Restarting in ${delay}s."
  sleep "$delay"
  if (( delay < 24 )); then delay=$((delay * 2)); fi
done
