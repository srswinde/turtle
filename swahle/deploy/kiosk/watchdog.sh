#!/bin/bash
# Chromium watchdog for the Swahle smart mirror kiosk (Raspberry Pi).
#
# Chromium can wedge with the process alive and the panel black (seen after
# 12 days of uptime: ignored SIGTERM, painted nothing). launch-kiosk.sh only
# relaunches on exit, so a hang never recovers by itself. The page polls
# /mirror/api/ambient?hb=1 every ~60s; this asks the server how long ago it
# last heard that, and SIGKILLs Chromium when it's stale so launch-kiosk.sh's
# loop respawns it. A stale server or an unreachable network is NOT a reason
# to kill (the page is fine, it just can't phone home), so we only act when
# /healthz answers but the heartbeat doesn't.
set -u

URL="${SWAHLE_MIRROR_URL:-http://192.168.0.164:8800}"
PROFILE="${SWAHLE_KIOSK_PROFILE:-/home/scott/.mirror-chromium}"
MAX_AGE="${SWAHLE_WATCHDOG_MAX_AGE:-180}"   # seconds; page polls every 60
INTERVAL=30
COOLDOWN=120                                # let a fresh Chromium load + poll

last_kill=0
while true; do
  sleep "$INTERVAL"
  curl -sf --max-time 4 "$URL/healthz" >/dev/null || continue
  age=$(curl -sf --max-time 4 "$URL/mirror/api/heartbeat" \
        | python3 -c 'import json,sys; print(int(json.load(sys.stdin)["age"]))' 2>/dev/null) || continue
  now=$(date +%s)
  if [ "$age" -gt "$MAX_AGE" ] && [ $((now - last_kill)) -gt "$COOLDOWN" ]; then
    echo "$(date -Is) no page heartbeat for ${age}s; killing chromium"
    pkill -9 -f -- "--user-data-dir=$PROFILE"
    last_kill=$now
  fi
done
