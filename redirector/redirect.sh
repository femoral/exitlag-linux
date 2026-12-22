#!/usr/bin/env bash
# Route the games' connections into ExitLag, without the NixOS module (../launch.sh runs this for
# you when the exitlag-redirect system unit is not installed).
#
#   redirector/redirect.sh            install the capture rules (sudo, rules.sh), run the redirector in
#                                     the foreground; Ctrl-C / SIGTERM removes the rules again
#   redirector/redirect.sh --remove   only remove leftover rules
#
# Environment:
#   EXITLAG_GAMES       comma-separated ids of the games to capture by port, from
#                       redirector/games.json or games-catalog.json (default: poe2;
#                       exitlag-redirect.py --list finds them). Games started with exitlag-run
#                       need not be listed.
#   EXITLAG_GAMES_FILE  optional extra game definitions, same format as games.json
#   EXITLAG_UID         whose sockets are captured (default: the invoking user — the game runs as you)
#
# Only that user's sockets are captured; the redirector runs as root, so its own direct connections
# (when ExitLag passes a connection or is not running) are not caught in a loop.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)

if [[ ${1:-} == --as-root ]]; then
  # Internal: the privileged half, run through sudo. It installs the rules, runs the redirector and
  # removes the rules itself, so stopping needs no second sudo (the timestamp may have expired).
  # sudo relays SIGINT/SIGTERM/SIGHUP from the unprivileged half to this shell.
  nft=$2 ip=$3 uid=$4; shift 4  # then: the redirector's command line
  pid=
  # shellcheck disable=SC2329 # run by the EXIT trap
  cleanup() { if [[ -n $pid ]]; then kill "$pid" 2>/dev/null || true; fi; "$here/rules.sh" remove "$nft" "$ip"; true; }
  trap cleanup EXIT
  trap 'exit 130' INT TERM HUP
  "$here/rules.sh" apply "$nft" "$ip" "$uid" "$@"
  # background + wait: bash runs traps only once a foreground child exits
  "$@" --user "$uid" &
  pid=$!
  wait "$pid"
  exit
fi

source "$here/../scripts/common.sh"
uid=${EXITLAG_UID:-$(id -u)}
[[ $uid =~ ^[0-9]+$ ]] || die "EXITLAG_UID: numeric"
redirect=("$(tool python3 python3)" -I "$here/exitlag-redirect.py" --games "${EXITLAG_GAMES:-poe2}")
[[ -n ${EXITLAG_GAMES_FILE:-} ]] && redirect+=(--games-file "$EXITLAG_GAMES_FILE")

NFT=$(tool nft nftables)
IP=$(tool ip iproute2)

if [[ ${1:-} == --remove ]]; then
  sudo "$here/rules.sh" remove "$NFT" "$IP"
  echo "removed" >&2
  exit 0
fi
[[ -z ${1:-} ]] || die "unknown option '$1' (see the header of this script)"

"${redirect[@]}" --check  # the game selection, before sudo
start_slices
sudo -v  # password prompt now, in the foreground
echo "capturing uid $uid: ${EXITLAG_GAMES:-poe2} by port, and what exitlag-run starts" >&2
trap 'exit 130' INT TERM HUP
sudo "$BASH" "$0" --as-root "$NFT" "$IP" "$uid" "${redirect[@]}" &
pid=$!
trap 'kill "$pid" 2>/dev/null; wait "$pid"' EXIT  # sudo relays the TERM to the privileged half
wait "$pid"
