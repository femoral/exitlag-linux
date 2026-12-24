#!/bin/sh
# Install or remove what diverts the games' traffic to the redirector (root). Shared by redirect.sh,
# the system unit (system-install.sh) and nix/module.nix.
#
#   rules.sh apply <nft> <ip> <user> <python> <redirector and its arguments...>
#   rules.sh remove <nft> <ip>
#
# nftables: the table exitlag_redirect, printed by exitlag-redirect.py --print-nft. If the
# kernel, nft or ip refuses any of it, only the TCP capture by port is installed: no UDP, nothing by
# process.
# Routing: datagrams the table marks go to lo, where TPROXY picks them up. If something else drops
# this rule (systemd-networkd removes foreign ones when it restarts), games' UDP simply goes direct.
# wg-quick, for a tunnel that takes all traffic, drops whatever is addressed to the tunnel's address
# from outside but does not come out of the tunnel. That includes what comes from us over lo, so
# games' connections through such a tunnel are left alone.
set -eu
MARK=0x2f74  # UDP_MARK in exitlag-redirect.py
TABLE=47802
PREF=100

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
    print() { "$@" --print-nft "$user"; }
    for oif in $("$nft" list ruleset ip 2>/dev/null |
        sed -n 's/.*iifname != "\([A-Za-z0-9_.=+-]*\)".* fib saddr type != local .*drop.*/\1/p' | sort -u); do
      echo "exitlag-redirect: games' connections through the VPN interface $oif (wg-quick) are not routed" >&2
      set -- "$@" --skip-oif "$oif"
    done
    rules=$(print "$@")
    # route first: a marked datagram must find it
    if "$ip" -4 route replace local default dev lo table $TABLE &&
       { "$ip" -4 rule show pref $PREF | grep -q "fwmark $MARK " || "$ip" -4 rule add pref $PREF fwmark $MARK lookup $TABLE; } &&
       printf '%s\n' "$rules" | "$nft" -f -; then
      exit 0
    fi
    echo "exitlag-redirect: rules refused, trying without the per-process ones and UDP" >&2
    drop_route
    rules=$(print "$@" --tcp-ports-only)
    printf '%s\n' "$rules" | "$nft" -f - ;;
  remove)
    "$nft" delete table ip exitlag_redirect 2>/dev/null || true
    drop_route ;;
  *) echo "usage: see the header of $0" >&2; exit 2 ;;
esac
