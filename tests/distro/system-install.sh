#!/usr/bin/env bash
# In a booted systemd container (tests/distro/run.sh system-install), as root: install the unit,
# exercise it as user alice the way launch.sh does, uninstall. /src = the working tree.
set -u
fail() { echo "FAIL: $*"; journalctl -u exitlag-redirect --no-pager -o cat | tail -n 15; exit 1; }
ok() { echo "ok: $*"; }
redirected() { journalctl -u exitlag-redirect --no-pager -o cat | grep -c 'poe2 .* via direct'; }
echo_as() { # echo_as <user> <word>: round trip through a "game server" on port 21360
  runuser -u "$1" -- python3 -c "import socket, sys
s = socket.create_connection((sys.argv[1], 21360), 5); s.sendall(sys.argv[2].encode()); print(s.recv(16).decode())" "$ip" "$2"
}

# podman exec can start before the container's systemd (and its bus) is up
# shellcheck disable=SC2016  # expanded by the inner bash
timeout 120 bash -c 'until [[ $(systemctl is-system-running --wait 2>/dev/null) =~ ^(running|degraded)$ ]]; do sleep 1; done' \
  || fail "systemd did not come up: $(systemctl is-system-running 2>&1)"
useradd -m alice && useradd -m bob
# a non-loopback address of this container stands in for a game server (loopback is never captured)
ip=$(ip -4 -o addr show scope global | awk '{print $4}' | cut -d/ -f1 | head -n1)
[[ -n $ip ]] || fail "no global IPv4 address"
systemd-run --unit echo21360 socat TCP-LISTEN:21360,fork,reuseaddr EXEC:cat >/dev/null || fail "echo server"
timeout 10 bash -c 'until ss -Hltn sport = :21360 | grep -q .; do sleep 0.2; done' || fail "echo server not listening"

/src/redirector/system-install.sh --user alice || fail "install"
systemd-analyze verify /etc/systemd/system/exitlag-redirect.service || fail "unit does not verify"
ok "installed, unit verifies"

runuser -u alice -- systemctl --no-ask-password start exitlag-redirect.service || fail "alice could not start it"
ok "alice started the unit without a password (polkit)"
sleep 1
nft list table ip exitlag_redirect | grep -q 'redirect to :47801' || fail "nftables table missing"
ok "nftables table installed"

[[ $(echo_as alice ping) == ping ]] || fail "alice's connection broke"
sleep 0.5
(($(redirected) == 1)) || fail "alice's connection was not redirected"
ok "alice's connection redirected and passed on directly (no ExitLag running)"

[[ $(echo_as bob pong) == pong ]] || fail "bob's connection broke"
sleep 0.5
(($(redirected) == 1)) || fail "bob's connection was redirected"
ok "bob's connection not captured"

if runuser -u alice -- systemctl --no-ask-password restart systemd-journald.service 2>/dev/null; then
  fail "alice could restart another unit"
fi
ok "alice cannot manage other units"

runuser -u alice -- systemctl --no-ask-password stop exitlag-redirect.service || fail "alice could not stop it"
if nft list table ip exitlag_redirect >/dev/null 2>&1; then fail "table left after stop"; fi
ok "stop removed the table"

/src/redirector/system-install.sh --uninstall || fail "uninstall"
[[ ! -e /etc/systemd/system/exitlag-redirect.service && ! -e /usr/local/lib/exitlag-linux ]] || fail "files left"
ok "uninstalled"
echo ALL-PASSED
