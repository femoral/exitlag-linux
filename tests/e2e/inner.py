"""tests/e2e/run.sh's inside: root of a private user + network namespace.

usage: python3 -I inner.py <nft> <ip> <wine> <repo> <dir with fakelag.exe + nfapi.dll> <cgroup of the game slice>
A server namespace holds 203.0.113.1 and .2 (echo on every tested port: "server:<data>"); this one the
rules, the redirector, fakelag.exe under Wine and, in the game slice, the "game".
"""
import ctypes
import os
import pathlib
import re
import signal
import socket
import subprocess
import sys
import threading
import time

nft, ip, wine, repo, work, slice_ = sys.argv[1:7]
repo, work, cgroot = pathlib.Path(repo), pathlib.Path(work), pathlib.Path("/sys/fs/cgroup")
S1, S2 = "203.0.113.1", "203.0.113.2"
procs, failed = [], []


def sh(*a):
    subprocess.run(a, check=True)


def check(what, ok, detail=""):
    print(("ok: " if ok else "FAIL: ") + what + (f"  {detail}" if detail and not ok else ""), flush=True)
    if not ok:
        failed.append(what)


def servers(ready):
    """in the server namespace: UDP and TCP echo"""
    code = f"""
import selectors, socket, sys
sel = selectors.DefaultSelector()
for h in ("{S1}", "{S2}"):
    for p in (443, 27015, 40000, 40001):
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); u.bind((h, p)); sel.register(u, 1, "u")
    t = socket.socket(); t.bind((h, 50000)); t.listen(); sel.register(t, 1, "t")
print("up", flush=True)
while True:
    for k, _ in sel.select():
        if k.data == "u":
            d, a = k.fileobj.recvfrom(65535)
            if d.startswith(b"poke"):  # contact port 5500 there from a new address, tell where the answer came from
                n = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); n.bind((h, 0)); n.settimeout(2)
                n.sendto(b"hello", (a[0], 5500))
                try: d = b"answer from %d" % n.recvfrom(100)[1][1]
                except OSError: d = b"no answer"
            k.fileobj.sendto(b"server:" + d, a)
        else:
            c, _ = k.fileobj.accept(); c.sendall(b"server:" + c.recv(100)); c.close()
"""
    p = subprocess.Popen(["unshare", "-n", sys.executable, "-Ic", "import sys; sys.stdin.readline()\n" + code],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    procs.append(p)
    me = os.stat("/proc/self/ns/net").st_ino
    while os.stat(f"/proc/{p.pid}/ns/net").st_ino == me:
        time.sleep(0.05)
    sh(ip, "link", "set", "lo", "up")
    sh(ip, "link", "add", "v0", "type", "veth", "peer", "name", "v1", "netns", str(p.pid))
    sh(ip, "addr", "add", "10.77.0.2/24", "dev", "v0")
    sh(ip, "link", "set", "v0", "up")
    sh(ip, "route", "add", "default", "via", "10.77.0.1")
    enter = ["nsenter", "-t", str(p.pid), "-n", "--", ip]
    for a in ("10.77.0.1/24", S1 + "/32", S2 + "/32"):
        sh(*enter, "addr", "add", a, "dev", "v1")
    sh(*enter, "link", "set", "v1", "up")
    p.stdin.write("\n")
    p.stdin.flush()
    assert p.stdout.readline() == "up\n"


def only_net_raw():
    """in the child: the system unit's privileges (uid 0 has what the bounding set allows)"""
    libc = ctypes.CDLL(None, use_errno=True)
    for cap in range(41):
        if cap != 13:  # CAP_NET_RAW
            libc.prctl(24, cap, 0, 0, 0)  # PR_CAPBSET_DROP


def start(args, log, **kw):
    p = subprocess.Popen(args, stdout=open(work / log, "wb"), stderr=subprocess.STDOUT, start_new_session=True, **kw)
    procs.append(p)
    return p


def wait_for(log, text, secs):
    end = time.time() + secs
    while time.time() < end:
        if text in (work / log).read_text(errors="replace"):
            return True
        time.sleep(0.1)
    return False


def fakelag():
    p = start([wine, "fakelag.exe"], "fakelag.log", cwd=work, env={**os.environ, "WINEDEBUG": "-all"})
    check("the shim is up in the fake ExitLag", wait_for("fakelag.log", "control: listening", 40),
          (work / "fakelag.log").read_text(errors="replace")[-800:])
    return p


def game(scope, code):
    """run `code` as a game: in cgroup `scope` of the game slice (or not, if None); -> its output"""
    def enter():
        if scope:
            d = cgroot / slice_ / scope
            d.mkdir(exist_ok=True)
            (d / "cgroup.procs").write_text(str(os.getpid()))
    pre = f"""
import socket, time
S1, S2 = "{S1}", "{S2}"
def udp():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(4); return s
def ask(s, h, p, d):
    s.sendto(d.encode(), (h, p))
    try: r, a = s.recvfrom(4096)
    except OSError as e: return repr(e)
    return r.decode() + ("" if a == (h, p) else f" from {{a}}")
"""
    r = subprocess.run([sys.executable, "-Ic", pre + code], preexec_fn=enter, capture_output=True, text=True, timeout=30)
    return (r.stdout + r.stderr).strip()


def main():
    servers(None)
    for f in ("all", "lo", "v0"):  # the strict setting some distributions ship
        pathlib.Path(f"/proc/sys/net/ipv4/conf/{f}/rp_filter").write_text("1")
    redirector = [sys.executable, "-I", str(repo / "redirector/exitlag-redirect.py"), "--games", "poe2"]
    uid = os.environ["REAL_UID"]
    # the slice belongs to the real uid's user manager, the sockets to uid 0 of this namespace
    rules = work / "print-nft"
    rules.write_text("#!/bin/sh\n" + " ".join(redirector) + f' "$@" | sed "s/skuid {uid}/skuid 0/"\n')
    rules.chmod(0o755)
    sh(str(repo / "redirector/rules.sh"), "apply", nft, ip, uid, str(rules))
    sh(str(repo / "redirector/rules.sh"), "apply", nft, ip, uid, str(rules))  # again: a reload
    n = subprocess.run([ip, "-4", "rule", "show", "pref", "100"], capture_output=True, text=True).stdout.count("0x2f74")
    check("applying the rules twice leaves one routing rule", n == 1, n)
    start([*redirector, "--user", uid], "redirector.log", preexec_fn=only_net_raw)
    check("the redirector is up", wait_for("redirector.log", "listening on", 10), (work / "redirector.log").read_text())
    log = lambda: (work / "redirector.log").read_text()  # noqa: E731
    lag = lambda: (work / "fakelag.log").read_text(errors="replace")  # noqa: E731

    # ---- ExitLag not running
    out = game("exitlaggame-dota-2-1.scope", 's = udp(); print(ask(s, S1, 27015, "a"))')
    check("no ExitLag: UDP goes direct", out == "server:a", out)
    out = game("exitlaggame-dota-2-1.scope",
               's = socket.create_connection((S1, 50000), 5); s.sendall(b"t"); print(s.recv(100).decode())')
    check("no ExitLag: TCP goes direct", out == "server:t" and "dota-2" in log(), out)

    out = game("exitlaggame-dota-2-1.scope", 's = udp(); print(ask(s, S1, 443, "q"))')
    check("a server port below 1024", out == "server:q", out)
    out = game("exitlaggame-dota-2-1.scope", 's = udp(); s.bind(("0.0.0.0", 40001)); print(ask(s, S1, 40001, "same"))')
    check("a game bound to the server's port number", out == "server:same", out)
    out = game(None, 's = udp(); s.bind(("0.0.0.0", 40001)); print("free")')
    check("replies leave no port taken", out == "free", out)
    holder = {}
    host = 's = udp(); s.bind(("0.0.0.0", 5500)); d, a = s.recvfrom(100); s.sendto(b"welcome", a); print(d.decode())'
    t = threading.Thread(target=lambda: holder.update(out=game("exitlaggame-dota-2-1.scope", host)))
    t.start()
    time.sleep(0.7)
    out = game(None, 's = udp(); print(ask(s, S1, 40000, "poke"))')
    t.join()
    check("a peer that contacts the game gets the answer from the game's port",
          out == "server:answer from 5500" and holder["out"] == "hello", f"{out} / {holder}")

    # ---- ExitLag running
    client = fakelag()
    time.sleep(5.5)  # the redirector tries the shim again after 5 s
    out = game("exitlaggame-dota-2-2.scope", """
s = udp()
print(ask(s, S1, 27015, "one"), ask(s, S2, 27016, "two"), ask(s, S1, 40000, "three"), ask(s, S1, 40000, "four"),
      ask(s, S2, 40000, "five"), ask(s, S1, 27015, "six"))
""")
    check("one socket, several servers: relayed and passed, each reply from the right address",
          out == "relay:one relay:two server:three server:four server:five relay:six", out)
    dota = re.search(r"udpCreated (\d+) \[([^\]]*)\] family 2", lag())
    check("announced once, as the game's process", dota and dota[2].lower().endswith("dota2.exe") and
          len(re.findall(r"(?m)^udpCreated", lag())) == 1, lag()[-600:])
    check("a passed server is asked about once (offload)", lag().count(" 40000 -> pass") == 2, lag()[-600:])
    out = game("exitlaggame-dota-2-3.scope", """
s = udp()
print(ask(s, S1, 40000, "reset")); time.sleep(0.3); print(ask(s, S1, 40000, "again"))
""")
    check("after EnableFiltering ExitLag is asked again", out == "server:reset\nserver:again" and
          lag().count(" 40000 -> pass") == 4, out + lag()[-600:])
    timeouts = [pathlib.Path("/proc/sys/net/netfilter/nf_conntrack_udp_timeout" + x) for x in ("", "_stream")]
    old = [t.read_text() for t in timeouts]
    for t in timeouts:
        t.write_text("1")
    out = game("exitlaggame-dota-2-3.scope", 's = udp(); print(ask(s, S1, 27015, "late"), ask(s, S1, 27015, "next"))')
    check("still captured after a reply that came later than conntrack remembers", out == "relay:late relay:next", out)
    for t, v in zip(timeouts, old):
        t.write_text(v)
    out = game("exitlaggame-dota-2-3.scope", 's = udp(); print(ask(s, S1, 27015, "x" * 1900) == "relay:" + "x" * 1900)')
    check("a datagram larger than the MTU", out == "True", out)
    out = game("exitlaggame-counter-strike-2-7.scope",
               's = socket.create_connection((S1, 50000), 5); s.sendall(b"t"); print(s.recv(100).decode())')
    check("TCP by process, announced as another game", out == "server:t" and
          re.search(r"tcpConnectRequest \d+ \[.*csgos2\.exe\]", lag(), re.I), out + lag()[-300:])
    out = game("exitlaggame-no-such-game-9.scope", 's = udp(); print(ask(s, S1, 27015, "u"))')
    check("unknown game id: direct, with a warning", out == "server:u" and "no-such-game" in log(), out)
    before = lag().count("udpSend")
    out = game(None, 's = udp(); print(ask(s, S1, 27015, "p"))')
    check("a program outside the slice is not captured", out == "server:p" and lag().count("udpSend") == before, out)

    # ---- latency of the detour (Python -> Wine -> Python), against the network alone
    bench = """
s = udp(); t = []
for i in range(1500):
    a = time.perf_counter(); s.sendto(b"x" * 100, (S1, %d)); s.recvfrom(4096); t.append(time.perf_counter() - a); time.sleep(0.001)
t = sorted(t[100:]); print(*(f"{x * 1e6:.0f}" for x in (t[len(t) // 2], t[len(t) * 99 // 100], t[-1])))
"""
    for name, scope, port in (("not captured", None, 40000), ("passed (redirector only)", "exitlaggame-dota-2-4.scope", 40000),
                              ("through the shim and back", "exitlaggame-dota-2-5.scope", 27015)):
        print(f"round trip, {name}: median / p99 / max us =", game(scope, bench % port), flush=True)

    # ---- ExitLag stops and comes back under a live flow
    holder = {}
    def play():
        holder["out"] = game("exitlaggame-dota-2-6.scope", """
s = udp(); s.settimeout(0.5); seen = []
for i in range(240):
    r = ask(s, S1, 27015, "k").split(":")[0]
    if not seen or seen[-1] != r: seen.append(r)
    time.sleep(0.1)
print(seen)
""")
    t = threading.Thread(target=play)
    t.start()
    time.sleep(1.5)
    os.killpg(client.pid, signal.SIGKILL)
    subprocess.run([str(pathlib.Path(wine).with_name("wineserver")), "-k"], check=False)
    time.sleep(1.5)
    fakelag()
    t.join()
    seen = [x for x in eval(holder["out"], {}) if not x.startswith("TimeoutError")] if holder["out"].startswith("[") else holder["out"]
    check("ExitLag stops and restarts under a live flow: relay, direct, relay", seen == ["relay", "server", "relay"], holder["out"])

    sh(str(repo / "redirector/rules.sh"), "remove", nft, ip)
    left = subprocess.run(f"{nft} list ruleset; {ip} -4 rule; {ip} -4 route show table all", shell=True, capture_output=True, text=True).stdout
    check("remove leaves nothing", "exitlag" not in left and "0x2f74" not in left and "47802" not in left, left)
    if failed:
        print("---- redirector.log\n" + log()[-3000:])


try:
    main()
finally:
    subprocess.run([str(pathlib.Path(wine).with_name("wineserver")), "-k"], check=False)
    for p in procs:
        try:
            os.killpg(p.pid, signal.SIGKILL) if p.args[0] != "unshare" else p.kill()
        except ProcessLookupError:
            pass
print("ALL-PASSED" if not failed else f"FAILED: {len(failed)}")
sys.exit(bool(failed))
