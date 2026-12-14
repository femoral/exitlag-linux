#!/usr/bin/env bash
# Drive ExitLag on a private virtual display — for testing without touching the user's desktop.
#
#   scripts/headless.sh start [secs]  Xvfb + ./launch.sh --no-redirect in the background, answer
#                                     the WMI prompt, return once the shim listens and ExitLag
#                                     reports "running"
#                                     (fails after 150 s). Everything stops by itself after <secs>
#                                     (default 1800).
#   scripts/headless.sh stop          stop ExitLag and the virtual display
#   scripts/headless.sh shot <png>    screenshot of the ExitLag main window (1280x720)
#   scripts/headless.sh click <x> <y> click at window-relative coordinates
#   scripts/headless.sh type <text> / key <keysym>
#
# Shares the prefix with ./launch.sh: only one of the two may run at a time. URLs ExitLag tries to
# open are logged to state/logs/headless-urls.log instead of reaching the browser.
# Output: console in state/logs/headless.out, ExitLag's own log in state/home/client.log.
set -euo pipefail
source "$(dirname "$0")/common.sh"

DISPLAY_NUM=${EXITLAG_HEADLESS_DISPLAY:-187}
SCREEN=1600x1000
WIN_X=160 WIN_Y=140 WIN_W=1280 WIN_H=720  # where the main window lands on that screen
RUN=$STATE/run/headless
OUT=$STATE/logs/headless.out

x() { DISPLAY=:$DISPLAY_NUM "$(cat "$RUN/xdotool")" "$@"; }
running() { [[ -f $RUN/pids ]] && kill -0 "$(head -n1 "$RUN/pids")" 2>/dev/null; }

start() {
  local secs=${1:-1800}
  running && die "already running (scripts/headless.sh stop)"
  [[ -z $(sandbox_pids) ]] || die "ExitLag is already running in this prefix (./launch.sh --kill stops it)"
  mkdir -p "$RUN" "$STATE/logs"
  local xvfb xkb
  xvfb=$(tool Xvfb xvfb) xkb=$(tool xkbcomp xkbcomp)
  tool xdotool xdotool >"$RUN/xdotool"
  tool import imagemagick >"$RUN/import"
  # stand-in xdg-open for the URL bridge: log, never open
  cat >"$RUN/xdg-open" <<EOF
#!/usr/bin/env bash
printf '%s %s\n' "\$(date +%T)" "\$1" >> "$STATE/logs/headless-urls.log"
EOF
  chmod +x "$RUN/xdg-open"
  # no MIT-SHM: the sandbox has its own IPC namespace, so the X server cannot attach Wine's shared
  # memory (ExitLag 5.25 dies on "BadValue … X_ShmPutImage"; docs/internals.md, Running under Wine)
  PATH=${xkb%/*}:$PATH setsid "$xvfb" ":$DISPLAY_NUM" -nolisten tcp -extension MIT-SHM -screen 0 "${SCREEN}x24" \
    >/dev/null 2>&1 &
  echo $! >"$RUN/pids"
  sleep 2
  EXITLAG_DISPLAY=:$DISPLAY_NUM PATH=$RUN:$PATH setsid timeout "$secs" "$ROOT/launch.sh" --no-redirect >"$OUT" 2>&1 &
  echo $! >>"$RUN/pids"
  # self-destruct: tear everything down after <secs> even if nobody calls stop
  setsid bash -c "sleep $((secs + 30)); '$ROOT/scripts/headless.sh' stop" >/dev/null 2>&1 &
  echo $! >>"$RUN/pids"

  local deadline=$((SECONDS + 150)) answered=0
  until grep -q 'control: listening' "$OUT" 2>/dev/null &&
        grep -q 'App status: running' "$SBX_HOME/client.log" 2>/dev/null &&
        [[ $(stat -c %Y "$SBX_HOME/client.log") -ge $(stat -c %Y "$RUN/pids") ]]; do
    ((SECONDS < deadline)) || { stop; die "not ready after 150 s — see ${OUT#"$ROOT"/}"; }
    if ((!answered)); then  # "WMI is not accessable … repair?" -> No
      for w in $(x search --onlyvisible --name '^ExitLag$' 2>/dev/null); do
        if [[ $(x getwindowgeometry "$w" | awk '/Geometry/{print $2}') == 236x115 ]]; then
          x windowfocus --sync "$w" key n && answered=1
        fi
      done
    fi
    sleep 2
  done
  echo "ready (display :$DISPLAY_NUM)" >&2
}

stop() {  # only what start() launched: a ./launch.sh session of the user's is left alone
  if [[ -f $RUN/pids ]]; then
    while read -r pid; do
      [[ $pid != "$$" && $pid != "$PPID" ]] && kill "$pid" 2>/dev/null || true
    done <"$RUN/pids"
    rm -f "$RUN/pids"
    echo "stopped" >&2
  else
    echo "not running" >&2
  fi
}

case ${1:-} in
  start) start "${2:-}" ;;
  stop) stop ;;
  shot)
    [[ -n ${2:-} ]] || die "shot <png>"
    DISPLAY=:$DISPLAY_NUM "$(cat "$RUN/import")" -window root \
      -crop "${WIN_W}x${WIN_H}+${WIN_X}+${WIN_Y}" +repage "$2"
    echo "$2" ;;
  click) x mousemove $((WIN_X + $2)) $((WIN_Y + $3)) click 1 ;;
  type) x type --delay 60 "$2" ;;
  key) x key "$2" ;;
  *) sed -n '2,16p' "$0"; exit 1 ;;
esac
