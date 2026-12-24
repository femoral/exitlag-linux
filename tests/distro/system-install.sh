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

udp_as() { # udp_as <user> <port> [command prefix...]: the reply of the UDP server in the other namespace
  local user=$1 port=$2; shift 2
  runuser -u "$user" -- env XDG_RUNTIME_DIR="/run/user/$(id -u "$user")" "$@" python3 -c "import socket, sys
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(5); s.sendto(b'hi', ('203.0.113.1', int(sys.argv[1])))
d, a = s.recvfrom(100); print(d.decode(), a[0], a[1])" "$port" 2>&1
}
seen() { sleep 0.3; journalctl -u exitlag-redirect --no-pager -o cat | grep -c "$1"; }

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

# a UDP server in a network namespace of its own (this container's addresses count as local, and UDP to
# those is never captured); it answers with the sender's address
systemd-run --unit udpserver -p PrivateNetwork=yes python3 -c "import select, socket
socks = []
for port in 27015, 40000:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.setsockopt(socket.SOL_IP, 15, 1)  # IP_FREEBIND
    s.bind(('203.0.113.1', port)); socks.append(s)
while True:
    for s in select.select(socks, [], [])[0]:
        d, a = s.recvfrom(100); s.sendto(b'server:' + d, a)" >/dev/null || fail "udp server"
pid=$(systemctl show -p MainPID --value udpserver)
# the unit enters its namespace a moment after it has a pid: wait for its socket, in there and not here
timeout 10 bash -c "until nsenter -t $pid -n ss -Hlun sport = :40000 | grep -q . && ! ss -Hlun sport = :40000 | grep -q .; do sleep 0.2; done" ||
  fail "the udp server is not up in a network namespace of its own"
{
  ip link add v0 type veth peer name v1 netns "$pid" && ip addr add 192.0.2.2/24 dev v0 && ip link set v0 up &&
    ip route add 203.0.113.0/24 via 192.0.2.1 &&
    nsenter -t "$pid" -n sh -ec 'ip addr add 192.0.2.1/24 dev v1; ip addr add 203.0.113.1/32 dev v1; ip link set v1 up'
} || fail "veth"

# what launch.sh does before it starts the unit: the slices of alice's user manager
loginctl enable-linger alice && loginctl enable-linger bob
for u in alice bob; do
  timeout 30 bash -c "until [[ -S /run/user/$(id -u $u)/bus || -S /run/user/$(id -u $u)/systemd/private ]]; do sleep 0.2; done" \
    || fail "no user manager for $u"
done
runuser -u alice -- env XDG_RUNTIME_DIR="/run/user/$(id -u alice)" \
  systemctl --user start exitlagclient.slice exitlaggame.slice || fail "slices"

echo '{"udpgame": {"exe": "udpgame.exe", "udp": "27000-27100"}}' >/tmp/games.json
/src/redirector/system-install.sh --user alice --games poe2,udpgame --games-file /tmp/games.json || fail "install"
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

out=$(udp_as alice 27015)
[[ $out == "server:hi 203.0.113.1 27015" ]] || fail "alice's UDP broke: $out"
(($(seen 'udp udpgame .*:27015 via direct') == 1)) || fail "alice's UDP by port was not captured"
ok "alice's UDP captured by port, answered from the server's address"
out=$(udp_as alice 40000)
[[ $out == "server:hi 203.0.113.1 40000" ]] || fail "alice's other UDP broke: $out"
(($(seen ':40000 via') == 0)) || fail "alice's other UDP was captured"
out=$(udp_as alice 40000 exitlag-run dota-2 --)
[[ $out == "server:hi 203.0.113.1 40000" ]] || fail "UDP under exitlag-run broke: $out"
(($(seen 'udp dota-2 .*:40000 via direct') == 1)) || fail "UDP under exitlag-run was not captured"
ok "a game started with exitlag-run is captured on any port, alice's other programs are not"
# shellcheck disable=SC2016  # literal on purpose
[[ $(udp_as alice 40000 exitlag-run dota-2 -- printf '%s|' 'a$HOME' '${X}y' '$$') == 'a$HOME|${X}y|$$|python3|'* ]] ||
  fail "exitlag-run changed the game's arguments"
ok "exitlag-run leaves the game's arguments alone"
# Steam's launch wrapper and container make a scope of their own when these say so
# shellcheck disable=SC2016  # literal on purpose
[[ $(udp_as alice 40000 env STEAM_LAUNCH_WRAPPER_SCOPE=1 PRESSURE_VESSEL_SYSTEMD_SCOPE=1 exitlag-run dota-2 -- \
     sh -c 'echo "$STEAM_LAUNCH_WRAPPER_SCOPE$PRESSURE_VESSEL_SYSTEMD_SCOPE"') == 00 ]] ||
  fail "Steam may move the game out of exitlag-run's scope"
ok "Steam is kept from moving the game to another scope"
# ExitLag itself uses any port towards its relays: its slice is never captured, by port either
[[ $(udp_as alice 27015 systemd-run --user --scope -q --slice=exitlagclient.slice --) == "server:hi 203.0.113.1 27015" ]] ||
  fail "UDP from ExitLag's slice broke"
(($(seen 'udp udpgame .*:27015 via direct') == 1)) || fail "ExitLag's own UDP was captured"
ok "ExitLag's own slice not captured"
out=$(udp_as bob 27015)
[[ $out == "server:hi 203.0.113.1 27015" ]] || fail "bob's UDP broke: $out"
out=$(udp_as bob 40000 exitlag-run dota-2 --)
[[ $out == "server:hi 203.0.113.1 40000" ]] || fail "bob's UDP under exitlag-run broke: $out"
(($(seen '^[0-9:]* INFO udp ') == 2)) || fail "bob's UDP was captured"
ok "bob's UDP not captured"

if runuser -u alice -- systemctl --no-ask-password restart systemd-journald.service 2>/dev/null; then
  fail "alice could restart another unit"
fi
ok "alice cannot manage other units"

# an upgrade that fails leaves the installed files alone
echo "# changed" >>/usr/local/lib/exitlag-linux/exitlag-redirect.py
/src/redirector/system-install.sh --user alice --games no-such-game 2>/dev/null && fail "installed an unknown game"
tail -n 1 /usr/local/lib/exitlag-linux/exitlag-redirect.py | grep -q changed || fail "a failed install replaced files"
ok "a failed install changes nothing"

runuser -u alice -- systemctl --no-ask-password stop exitlag-redirect.service || fail "alice could not stop it"
if nft list table ip exitlag_redirect >/dev/null 2>&1; then fail "table left after stop"; fi
[[ -z $(ip rule show pref 100)$(ip route show table 47802 2>/dev/null) ]] || fail "routing rule left after stop"
ok "stop removed the table and the routing rule"

/src/redirector/system-install.sh --uninstall || fail "uninstall"
[[ ! -e /etc/systemd/system/exitlag-redirect.service && ! -e /usr/local/lib/exitlag-linux && ! -e /usr/local/bin/exitlag-run ]] || fail "files left"
ok "uninstalled"
echo ALL-PASSED
