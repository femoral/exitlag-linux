#!/usr/bin/env bash
# Route the games' TCP connections into ExitLag, without the NixOS module (../launch.sh runs this for
# you when the exitlag-redirect system unit is not installed).
#
#   redirector/redirect.sh            install the nftables redirect (sudo), run the redirector in the
#                                     foreground; Ctrl-C / SIGTERM removes the rule again
#   redirector/redirect.sh --remove   only remove a leftover rule
#
# Environment:
#   EXITLAG_GAMES       comma-separated game ids from redirector/games.json or games-catalog.json
#                       (default: poe2; exitlag-redirect.py --list finds them)
#   EXITLAG_GAMES_FILE  optional extra game definitions, same format as games.json
#   EXITLAG_UID         whose sockets are captured (default: the invoking user — the game runs as you)
#
# Only that user's sockets are redirected; the redirector runs as root, so its own direct connections
# (when ExitLag passes a connection or is not running) are not caught in a loop.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)

if [[ ${1:-} == --as-root ]]; then
  # Internal: the privileged half, run through sudo. It installs the rule, runs the redirector and
  # removes the rule itself, so stopping needs no second sudo (the timestamp may have expired).
  # sudo relays SIGINT/SIGTERM/SIGHUP from the unprivileged half to this shell.
  nft=$2 py=$3 rules=$4; shift 4
  pid=
  # shellcheck disable=SC2329 # run by the EXIT trap
  cleanup() { [[ -n $pid ]] && kill "$pid" 2>/dev/null; "$nft" delete table ip exitlag_redirect 2>/dev/null; true; }
  trap cleanup EXIT
  trap 'exit 130' INT TERM HUP
  "$nft" -f - <<<"$rules"
  # background + wait: bash runs traps only once a foreground child exits
  "$py" "$@" &
  pid=$!
  wait "$pid"
  exit
fi

source "$here/../scripts/common.sh"
uid=${EXITLAG_UID:-$(id -u)}
[[ $uid =~ ^[0-9]+$ ]] || die "EXITLAG_UID: numeric"
redirect=(-I "$here/exitlag-redirect.py" --games "${EXITLAG_GAMES:-poe2}")
[[ -n ${EXITLAG_GAMES_FILE:-} ]] && redirect+=(--games-file "$EXITLAG_GAMES_FILE")

NFT=$(tool nft nftables)
PY=$(tool python3 python3)

if [[ ${1:-} == --remove ]]; then
  sudo "$NFT" delete table ip exitlag_redirect 2>/dev/null || true
  echo "removed" >&2
  exit 0
fi
[[ -z ${1:-} ]] || die "unknown option '$1' (see the header of this script)"

rules=$("$PY" "${redirect[@]}" --print-nft "$uid")  # validates the game selection before sudo
sudo -v  # password prompt now, in the foreground
echo "nftables: uid $uid, games ${EXITLAG_GAMES:-poe2} -> 127.0.0.1:47801" >&2
trap 'exit 130' INT TERM HUP
sudo "$BASH" "$0" --as-root "$NFT" "$PY" "$rules" "${redirect[@]}" &
pid=$!
trap 'kill "$pid" 2>/dev/null; wait "$pid"' EXIT  # sudo relays the TERM to the privileged half
wait "$pid"
