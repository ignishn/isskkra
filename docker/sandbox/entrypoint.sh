#!/usr/bin/env bash
set -euo pipefail

export DISPLAY="${DISPLAY:-:99}"
SCREEN_RES="${SANDBOX_SCREEN_RES:-1280x800x24}"
ENABLE_NOVNC="${SANDBOX_ENABLE_NOVNC:-1}"

rm -f /tmp/.X99-lock /tmp/.X11-unix/X99

PIDS=()

cleanup() {
  for pid in "${PIDS[@]:-}"; do
    kill "$pid" 2>/dev/null || true
  done
}
trap 'cleanup; exit 0' SIGTERM SIGINT

Xvfb "$DISPLAY" -screen 0 "$SCREEN_RES" -nolisten tcp >/tmp/xvfb.log 2>&1 &
PIDS+=($!)

XVFB_READY=0
for _ in $(seq 1 40); do
  if xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; then
    XVFB_READY=1
    break
  fi
  sleep 0.2
done

if [[ "$XVFB_READY" != "1" ]]; then
  echo "ERROR: Xvfb failed to start on display $DISPLAY" >&2
  cat /tmp/xvfb.log >&2 || true
  cleanup
  exit 1
fi

fluxbox >/tmp/fluxbox.log 2>&1 &
PIDS+=($!)

if [[ "$ENABLE_NOVNC" == "1" ]]; then
  x11vnc -display "$DISPLAY" -localhost -forever -nopw -shared -quiet >/tmp/x11vnc.log 2>&1 &
  PIDS+=($!)
  websockify --web /usr/share/novnc 127.0.0.1:6080 localhost:5900 >/tmp/novnc.log 2>&1 &
  PIDS+=($!)
fi

if [[ -S "${SANDBOX_PROXY_SOCK:-/run/sandbox-proxy/proxy.sock}" ]]; then
  python3 /usr/local/bin/sandbox-uds-bridge.py >/tmp/uds-bridge.log 2>&1 &
  PIDS+=($!)
fi

if [[ "$#" -gt 0 ]]; then
  exec "$@"
fi

while true; do
  sleep 3600 &
  wait $! || true
done
