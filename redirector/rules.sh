#!/bin/sh
# Install or remove what diverts the games' traffic to the redirector (root). Shared by redirect.sh,
# the system unit (system-install.sh) and nix/module.nix.
#
#   rules.sh apply <nft> <ip> <user> <python> <redirector and its arguments...>
#   rules.sh remove <nft> <ip>
#
# nftables: the table exitlag_redirect, printed by exitlag-redirect.py --print-nft. If the kernel or
# nft refuses the per-process rules, the ones by port are installed alone.
# Routing: datagrams the table marks go to lo, where TPROXY picks them up. If something else drops
# this rule (systemd-networkd removes foreign ones when it restarts), games' UDP simply goes direct.
set -eu
MARK=0x2f74  # UDP_MARK in exitlag-redirect.py
TABLE=47802
PREF=100     # before the rules of VPN clients

drop_route() {
  while "$ip" -4 rule del pref $PREF fwmark $MARK lookup $TABLE 2>/dev/null; do :; done
  "$ip" -4 route flush table $TABLE 2>/dev/null || true
}

action=${1:?} nft=${2:?} ip=${3:?}
shift 3
case $action in
  apply)
    user=${1:?}
    shift
    rules=$("$@" --print-nft "$user")
    # route first: a marked datagram must find it
    "$ip" -4 route replace local default dev lo table $TABLE
    "$ip" -4 rule show pref $PREF | grep -q "fwmark $MARK " || "$ip" -4 rule add pref $PREF fwmark $MARK lookup $TABLE
    if ! printf '%s\n' "$rules" | "$nft" -f -; then
      echo "exitlag-redirect: rules refused, trying without the per-process ones and UDP" >&2
      "$@" --print-nft "$user" --tcp-ports-only | "$nft" -f - || { drop_route; exit 1; }
    fi ;;
  remove)
    "$nft" delete table ip exitlag_redirect 2>/dev/null || true
    drop_route ;;
  *) echo "usage: see the header of $0" >&2; exit 2 ;;
esac
