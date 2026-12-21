#!/usr/bin/env bash
set -eu
umask 077

state="$HOME/.na-chat"
origin='http://127.0.0.1:8000'
port=${NA_CHAT_METRICS_PORT:-20249}
ready="http://127.0.0.1:$port/ready"
log="$state/cloudflared.log"

mkdir -p "$state"
command -v flock >/dev/null || { echo 'Install flock with pkg install util-linux'; exit 1; }
exec 9>"$state/tunnel.lock"
flock -n 9 || { echo 'NA Chat tunnel is already running.'; exit 1; }
for tool in cloudflared curl python glab; do
  command -v "$tool" >/dev/null || { echo "Missing command: $tool"; exit 1; }
done
test -r "$HOME/Open-Cheating-Network/tools/na_chat_publish.py" || { echo 'Run the host setup first.'; exit 1; }
named=${NA_CHAT_URL:-}
named=${named%/}
if [ -n "$named" ]; then
  [[ "$named" =~ ^https://([A-Za-z0-9-]+\.)+[A-Za-z0-9-]+$ ]] && [[ "${named,,}" != *.trycloudflare.com ]] || {
    echo 'Set NA_CHAT_URL to the HTTPS hostname from your Cloudflare route.'; exit 1;
  }
  test -s "$state/cloudflare.token" || { echo "Save the tunnel token to $state/cloudflare.token."; exit 1; }
  chmod 600 "$state/cloudflare.token"
fi
if command -v termux-wake-lock >/dev/null; then termux-wake-lock; fi

pid=''
pubpid=''
halt() {
  if [ -n "$pubpid" ]; then
    kill -TERM "$pubpid" 2>/dev/null || true
    wait "$pubpid" 2>/dev/null || true
    pubpid=''
  fi
  if [ -n "$pid" ]; then
    kill -TERM "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
    pid=''
  fi
}
trap halt EXIT
trap 'exit 0' INT TERM HUP

delay=5
while :; do
  until curl -fsS -m 4 "$origin/healthz" >/dev/null; do sleep 5; done
  if curl -s -m 2 -o /dev/null "$ready"; then
    echo "Metrics port $port is in use. Set NA_CHAT_METRICS_PORT to a free port."
    exit 1
  fi
  : > "$log"
  endpoint=$named
  args=(tunnel --protocol http2 --metrics "127.0.0.1:$port" --grace-period 3s)
  if [ -n "$named" ]; then
    args+=(run --token-file "$state/cloudflare.token")
  else
    args+=(--url "$origin")
  fi
  cloudflared "${args[@]}" > "$log" 2>&1 9>&- &
  pid=$!
  misses=0
  published=''
  nextTry=0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 5
    if [ -z "$endpoint" ]; then
      endpoint=$(grep -m1 -oE 'https://[a-z0-9-]+[.]trycloudflare[.]com' "$log" || true)
    fi
    if [ -n "$endpoint" ] && curl -fsS -m 3 "$ready" >/dev/null 2>&1; then
      if curl -fsS -m 4 "$origin/healthz" >/dev/null 2>&1 &&
         [ "$(curl -fsS -m 6 "$endpoint/healthz" 2>/dev/null || true)" != OK ]; then
        misses=$((misses + 1))
        if (( misses >= 12 )); then break; fi
        continue
      fi
      misses=0
      delay=5
      if [ -n "$pubpid" ] && ! kill -0 "$pubpid" 2>/dev/null; then
        if wait "$pubpid"; then
          published=$endpoint
        else
          nextTry=$((SECONDS + 30))
          echo 'Endpoint publication failed. Retrying in 30s.'
        fi
        pubpid=''
      fi
      if [ -z "$pubpid" ] && [ "$published" != "$endpoint" ] && (( SECONDS >= nextTry )) &&
         curl -fsS -m 4 "$origin/healthz" >/dev/null 2>&1 &&
         kill -0 "$pid" 2>/dev/null; then
        python "$HOME/Open-Cheating-Network/tools/na_chat_publish.py" "$endpoint" 9>&- &
        pubpid=$!
      fi
    else
      misses=$((misses + 1))
      if (( misses >= 12 )); then break; fi
    fi
  done
  halt
  echo "Cloudflare disconnected. Restarting in ${delay}s. Log: $log"
  sleep "$delay"
  if (( delay < 40 )); then delay=$((delay * 2)); fi
done
