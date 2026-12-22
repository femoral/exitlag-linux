#!/usr/bin/env bash
# Launch ExitLag under Wine in a bubblewrap sandbox (see scripts/common.sh for what is exposed),
# together with the redirector that routes the games into it; both stop when ExitLag exits.
#
#   ./launch.sh                 start ExitLag and the redirector
#   ./launch.sh --no-redirect   ExitLag only
#   ./launch.sh --offline       no network, no redirector (GUI smoke test)
#   ./launch.sh --software      force Qt Quick's software renderer (if the GPU path renders black)
#   ./launch.sh --d3d11         Qt's default Direct3D 11 renderer (freezes under Wine, see below)
#   ./launch.sh --debug         WINEDEBUG=err+all,warn+module (very noisy)
#   ./launch.sh --kill          stop everything running in this prefix
#   ./launch.sh -- <wine args>  run something else in the prefix (no redirector), e.g. -- winecfg
#
# Redirector: the exitlag-redirect system unit when installed (redirector/system-install.sh or the
# NixOS module; started and stopped without a password), otherwise redirector/redirect.sh through
# sudo (one password prompt; EXITLAG_GAMES picks the games, see that script).
# Logs: state/logs/launch-<timestamp>.log (console, redirector lines prefixed "redirect:") and
# state/home/client.log (ExitLag's own full debug log, overwritten on every start).
set -euo pipefail
source "$(dirname "$0")/scripts/common.sh"

net=online kill=0 redirect=1
UNIT=exitlag-redirect.service
# Qt Quick's default RHI backend on Windows is Direct3D 11. Under Wine (wined3d) its render loop
# stops presenting after the first frames: the window freezes ("Looking for updates… 0%",
# "Logging in… 0%") while the app itself carries on. OpenGL (Wine's opengl32 -> host GL) works.
rhi=opengl
# --skip-update: the built-in updater is pointless here; upgrade with ./install.sh instead.
# --logging --log-to-console: ExitLag's log also ends up in state/logs/.
cmd=('C:\exitlag\ExitLag.exe' --skip-update --logging --log-to-console)
while (($#)); do
  case $1 in
    --offline) net=offline redirect=0 ;;
    --no-redirect) redirect=0 ;;
    --software) EXITLAG_EXTRA_ENV="${EXITLAG_EXTRA_ENV:-} QT_QUICK_BACKEND=software" ;;
    --d3d11) rhi=d3d11 ;;
    --debug) EXITLAG_WINEDEBUG=err+all,warn+module ;;
    --kill) kill=1 ;;
    --) shift; cmd=("$@") redirect=0; break ;;
    -h|--help) sed -n '2,18p' "$0"; exit 0 ;;
    *) die "unknown option '$1' (see --help)" ;;
  esac
  shift
done
if [[ $rhi == opengl ]]; then EXITLAG_EXTRA_ENV="QSG_RHI_BACKEND=opengl ${EXITLAG_EXTRA_ENV:-}"; fi

[[ -d $SBX_HOME/pfx/drive_c ]] || die "no Wine prefix at state/home/pfx — run ./install.sh first"
resolve_deps
mkdir -p "$STATE/logs" "$STATE/run"

if ((kill)); then
  # Each sandbox has a private /tmp and so its own wineserver: `wineserver -k` from a new sandbox
  # cannot reach a running one. Stop this prefix's sandboxes instead (bwrap --die-with-parent then
  # takes every process inside down with them).
  read -ra pids <<<"$(sandbox_pids)"
  if ((${#pids[@]})); then kill "${pids[@]}"; echo "stopped ExitLag" >&2; else echo "not running" >&2; fi
  if [[ $(systemctl is-active "$UNIT" 2>/dev/null) == active ]]; then systemctl stop "$UNIT"; fi
  exit 0
fi
[[ -z $(sandbox_pids) ]] || die "ExitLag is already running in this prefix (./launch.sh --kill stops it)"

log=$STATE/logs/launch-$(date +%Y%m%d-%H%M%S).log
quoted=$(printf '%q ' "${cmd[@]}")

# The redirector's output joins the console (and the log), prefixed.
redirect_log() { sed -u 's/^/redirect: /' | tee -a "$log" >&2; }
REDIRECT_PID='' JOURNAL_PID=''
start_redirect() {
  if [[ $(systemctl show -p LoadState --value "$UNIT" 2>/dev/null) == loaded ]]; then
    # restart: if it is still active, its rules may refer to slices that no longer exist
    systemctl restart "$UNIT" || die "could not start $UNIT"
    journalctl -q -f -n 0 -o cat -u "$UNIT" > >(redirect_log) 2>&1 &
    JOURNAL_PID=$!
  else
    echo "exitlag-linux: no $UNIT installed, running redirector/redirect.sh (sudo;" \
         "sudo redirector/system-install.sh makes this passwordless)" >&2
    sudo -v || die "sudo failed (./launch.sh --no-redirect starts ExitLag alone)"
    "$ROOT/redirector/redirect.sh" > >(redirect_log) 2>&1 &
    REDIRECT_PID=$!
  fi
}
stop_redirect() {  # EXIT trap: never fail
  if [[ -n $REDIRECT_PID ]]; then kill "$REDIRECT_PID" 2>/dev/null; wait "$REDIRECT_PID" 2>/dev/null; fi
  if [[ -n $JOURNAL_PID ]]; then systemctl stop "$UNIT" 2>/dev/null; kill "$JOURNAL_PID" 2>/dev/null; fi
  true
}
cleanup() { stop_redirect; stop_url_bridge; }

# ExitLag's onboarding carousel cannot be finished under Wine ("Next" only opens the website): mark
# it done before ExitLag starts, unless ExitLag already recorded a state (docs/internals.md).
skip_onboarding() {
  local db
  db=$SBX_HOME/pfx/drive_c/users/$(id -un)/AppData/Local/ExitLag/storage.db
  mkdir -p "${db%/*}"
  "$(tool python3 python3)" -I - "$db" <<'PY'
import sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("CREATE TABLE IF NOT EXISTS state__integer (name TEXT, value INTEGER)")
key = "general_onboarding_state"
if not db.execute("SELECT max(value) FROM state__integer WHERE name = ?", (key,)).fetchone()[0]:
    db.execute("DELETE FROM state__integer WHERE name = ?", (key,))  # no unique key: no upsert
    db.execute("INSERT INTO state__integer VALUES (?, 1)", (key,))
    db.commit()
PY
}

trap cleanup EXIT
trap 'exit 130' INT TERM HUP  # make signals go through the EXIT trap too
[[ ${cmd[0]} == 'C:\exitlag\ExitLag.exe' ]] && skip_onboarding
start_slices  # before the redirector loads its rules
((redirect)) && start_redirect
start_url_bridge

echo "exitlag-linux: network=$net, log: ${log#"$ROOT"/}" >&2
# `wineserver -w` keeps the sandbox alive until every process in the prefix has exited
# (ExitLag can relaunch itself / leave helpers behind); Ctrl-C tears the whole sandbox down.
sbx_run "$net" "wine $quoted; wineserver -w" 2>&1 | tee -a "$log"
