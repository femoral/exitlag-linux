"""exitlag-redirect: hand the games' connections to ExitLag (running under Wine) as if ExitLag's WFP
driver had caught them.

Which traffic is a game's (nftables rules: --print-nft, installed by rules.sh):
  by process  everything a game started with `exitlag-run <game id>` sends: it runs in a cgroup below
              exitlaggame.slice, which nftables matches, and whose name tells the game id
  by port     everything of the user's to the ports of the games selected with --games

TCP is REDIRECTed to this process. For each connection:
  1. read the original destination (SO_ORIGINAL_DST) and the game's own (address, port), and find
     the game: by the cgroup of its socket, else the first selected game whose ports match;
  2. announce it to the nfapi shim inside ExitLag ("tcp_connect ..."), tagged with that game's
     process path: ExitLag's tcpConnectRequest handler decides per process/port rules and rewrites
     the destination to its local proxy;
  3. connect to that proxy *from 127.0.0.1:<game's source port>* (ExitLag keys the proxied
     connection by local port), report tcp_connected, and splice both directions;
  4. if ExitLag says "pass", or is not running, connect straight to the original destination.
ExitLag also checks that the original connection still exists in the system TCP table: it does,
because the game's own socket keeps (game address -> original destination) under NAT.

UDP is diverted here with TPROXY, which keeps each datagram's destination (class UdpRelay). ExitLag
sees every datagram, through the shim's datagram channel, until it passes one: the rest between
that socket and that server then goes direct, without the detour. Replies are sent to the game
as packets from the server's address (raw socket: needs CAP_NET_RAW).

Games: games-catalog.json (generated from ExitLag's catalog by gen-games.py) and games.json (checked
by hand, wins) next to this file, plus --games-file; --list searches them. Must not be subject to the
capture itself: the rules match only the game user's sockets, and this runs as another user (root
under redirect.sh, a dynamic user as a system unit).
"""
import argparse
import asyncio
import ipaddress
import itertools
import json
import logging
import os
import pathlib
import pwd
import re
import socket
import struct
import sys
import time
import zlib
from dataclasses import dataclass

SO_ORIGINAL_DST = 80
IP_TRANSPARENT = 19
IP_RECVORIGDSTADDR = 20
HERE = pathlib.Path(__file__).resolve().parent
# generated from ExitLag's catalog (gen-games.py), then the hand-checked entries, which win
GAMES_FILES = (HERE / "games-catalog.json", HERE / "games.json")
NFT_TABLE = "exitlag_redirect"
UDP_MARK = 0x2f74  # diverted datagrams; rules.sh routes this mark to lo
CGROUPS = pathlib.Path("/sys/fs/cgroup")
GAME_SLICE = "exitlaggame.slice"  # games started with exitlag-run, scopes exitlaggame-<id>-<pid>
CLIENT_SLICE = "exitlagclient.slice"  # ExitLag itself (launch.sh)
# captured by process, these stay out: DNS (ExitLag passes it), and private networks (likewise)
DNS_PORTS = "53, 853"
PRIVATE_NETS = "10.0.0.0/8, 100.64.0.0/10, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16"
log = logging.getLogger("exitlag-redirect")


@dataclass(frozen=True)
class Game:
    id: str
    exe: str  # Windows path reported to ExitLag; its basename selects the app in ExitLag's catalog
    tcp: tuple  # ((lo, hi), ...) remote ports captured by port; empty: only by process
    udp: tuple
    dest: object  # ipaddress.IPv4Network or None (any address); limits the capture by port

    @property
    def pid(self):
        """Made-up process id: the same for a game in every run, since ExitLag may outlive this one."""
        return 40000 + 4 * (zlib.crc32(self.id.encode()) % 2**24)

    def matches(self, proto, ip, port):
        return (any(lo <= port <= hi for lo, hi in getattr(self, proto))
                and (self.dest is None or ipaddress.IPv4Address(ip) in self.dest))


def parse_ports(text):
    ranges = []
    for part in text.split(","):
        lo, _, hi = part.strip().partition("-")
        lo, hi = int(lo), int(hi or lo)
        if not 1 <= lo <= hi <= 65535:
            raise ValueError(f"bad port range {part.strip()!r}")
        ranges.append((lo, hi))
    if not ranges:
        raise ValueError("no ports")
    return tuple(ranges)


def read_catalog(files=()):
    """All game definitions: games-catalog.json, games.json, then `files` (later wins)."""
    catalog = {}
    for f in (*GAMES_FILES, *files):
        f = pathlib.Path(f)
        if f.exists() or f not in GAMES_FILES:
            catalog.update(json.loads(f.read_text()))
    return catalog


def make_game(gid, g):
    """A Game from its definition; ValueError or KeyError if it is not valid."""
    return Game(gid, g["exe"], parse_ports(g["tcp"]) if g.get("tcp") else (),
                parse_ports(g["udp"]) if g.get("udp") else (),
                ipaddress.IPv4Network(g["dest"]) if g.get("dest") else None)


def load_games(ids, catalog):
    """The games named in `ids`, in that order, for capture by port."""
    games = []
    for gid in ids:
        if gid not in catalog:
            raise SystemExit(f"unknown game {gid!r}; find its id with --list <part of its name>")
        try:
            game = make_game(gid, catalog[gid])
        except (KeyError, ValueError) as e:
            raise SystemExit(f"game {gid!r}: {e}")
        if not game.tcp and not game.udp:
            raise SystemExit(f"game {gid!r} cannot be captured by port: leave it out of the selection and "
                             f"start it with `exitlag-run {gid}` (README, Configure a game)")
        games.append(game)
    return games


def list_games(catalog, text):
    text = text.lower()
    for gid, g in sorted(catalog.items()):
        if text in gid or text in g.get("name", "").lower():
            ports = "  ".join(f"{p} {g[p]}" for p in ("tcp", "udp") if g.get(p)) or "exitlag-run only"
            note = g.get("note")
            print(f"{gid:32} {g.get('name', '')[:40]:40} {ports}" + (f"  ({note})" if note else ""))


def user_uid(user):
    return int(user) if str(user).isdigit() else pwd.getpwnam(user).pw_uid


def user_slice(uid, name):
    """cgroup path of a slice of the user's systemd manager, relative to the cgroup root"""
    return f"user.slice/user-{uid}.slice/user@{uid}.service/{name}"


def nft_ruleset(games, user, listen_port, udp_port, tcp_ports_only=False):
    """nftables script that (re)creates the capture table for `user`'s sockets.

    A cgroup match is resolved to the cgroup when the rules are loaded, and fails if it does not
    exist: launch.sh starts both slices first, and a rule whose slice is missing is left out."""
    uid = user_uid(user)
    in_slice = {}
    for name in (GAME_SLICE, CLIENT_SLICE) if not tcp_ports_only else ():
        path = user_slice(uid, name)
        if (CGROUPS / path).is_dir():
            in_slice[name] = f'socket cgroupv2 level {path.count("/") + 1} "{path}"'
    tcp, udp = [], []
    if CLIENT_SLICE in in_slice:  # ExitLag's own connections to its relays use any port
        tcp.append(f"{in_slice[CLIENT_SLICE]} accept")
        udp.append(f"{in_slice[CLIENT_SLICE]} accept")
    udp.append("fib daddr type != unicast accept  # local, broadcast, multicast")
    # a peer that contacted the game first (hosting, peer to peer) must get its answers from the port it
    # sent to, so those go out as they are
    udp.append("ct direction reply accept")
    to_tcp, to_udp = f"counter redirect to :{listen_port}", f"counter meta mark set {UDP_MARK:#x}"
    if GAME_SLICE in in_slice:
        match = f"{in_slice[GAME_SLICE]} meta skuid {uid} ip daddr != {{ 127.0.0.0/8, {PRIVATE_NETS} }}"
        tcp.append(f"{match} tcp dport != {{ {DNS_PORTS} }} {to_tcp}  # exitlag-run")
        udp.append(f"{match} udp dport != {{ {DNS_PORTS} }} {to_udp}  # exitlag-run")
    for g in games:
        match = f"meta skuid {uid} ip daddr != 127.0.0.0/8"
        if g.dest:
            match += f" ip daddr {g.dest}"
        for proto, ranges, rules, action in (("tcp", g.tcp, tcp, to_tcp), ("udp", g.udp, udp, to_udp)):
            if not ranges:
                continue
            if proto == "udp" and CLIENT_SLICE not in in_slice:
                # ExitLag's own relay traffic could match and be fed back to it
                print(f"exitlag-redirect: UDP of {g.id} not captured: ExitLag does not run in its own "
                      f"cgroup ({CLIENT_SLICE}; start it with launch.sh, under systemd)", file=sys.stderr)
                continue
            ports = ", ".join(str(lo) if lo == hi else f"{lo}-{hi}" for lo, hi in ranges)
            rules.append(f"{match} {proto} dport {{ {ports} }} {action}  # {g.id}")

    def chain(name, hook, rules):
        return "\n".join([f"  chain {name} {{", f"    type {hook}; policy accept;", *(f"    {r}" for r in rules), "  }", ""])

    # "add" first so that "delete" also succeeds when the table does not exist yet: one atomic replace
    head = f"add table ip {NFT_TABLE}\ndelete table ip {NFT_TABLE}\ntable ip {NFT_TABLE} {{\n"
    if tcp_ports_only:
        return head + chain("output", "nat hook output priority dstnat", tcp) + "}\n"
    return (head + chain("output", "nat hook output priority dstnat", tcp)
            # UdpRelay's replies must not open connections of their own: after a pause that let the game's
            # expire, the game's next datagram would count as the answer to one ("ct direction" below)
            + chain("udp_replies", "filter hook output priority raw",
                    ['oifname "lo" meta l4proto udp fib saddr type != local notrack'])
            # the mark reroutes the datagram to lo (rules.sh), where TPROXY hands it to UdpRelay
            + chain("udp_output", "route hook output priority mangle", udp)
            + chain("udp_divert", "filter hook prerouting priority mangle",
                    [f'iifname "lo" meta l4proto udp meta mark {UDP_MARK:#x} tproxy to 127.0.0.1:{udp_port} accept'])
            + "}\n")


def socket_cgroup(proto, local, remote):
    """cgroup id (= inode of its directory) of the user's socket local -> remote, or None (sock_diag;
    needs no privileges)."""
    def diag(a, b):
        ident = struct.pack("!HH4s12x4s12x", a[1], b[1], socket.inet_aton(a[0]), socket.inet_aton(b[0]))
        req = struct.pack("=BBBxI", socket.AF_INET, proto, 0, 0xffffffff) + ident + struct.pack("=III", 0, 2**32 - 1, 2**32 - 1)
        with socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 4) as s:  # NETLINK_SOCK_DIAG
            s.settimeout(0.5)
            s.send(struct.pack("=IHHII", 16 + len(req), 20, 1, 1, 0) + req)  # SOCK_DIAG_BY_FAMILY, NLM_F_REQUEST
            msg = s.recv(8192)
        if len(msg) < 88 or struct.unpack_from("=H", msg, 4)[0] != 20:  # NLMSG_ERROR: no such socket
            return None
        if struct.unpack_from("!H", msg, 16 + 4)[0] != local[1]:
            return None  # somebody else's
        off, end = 88, struct.unpack_from("=I", msg)[0]
        while off + 4 <= end:
            size, kind = struct.unpack_from("=HH", msg, off)
            if size < 4:
                break
            if kind == 21 and size >= 12:  # INET_DIAG_CGROUP_ID
                return struct.unpack_from("=Q", msg, off + 4)[0]
            off += (size + 3) & ~3
        return None

    try:  # for UDP the kernel looks the two ends up swapped ("for historical reasons")
        return diag(local, remote) if proto == socket.IPPROTO_TCP else diag(remote, local) or diag(local, remote)
    except OSError:
        return None


class Launched:
    """Games started with exitlag-run: finds the one a connection belongs to."""

    def __init__(self, user, catalog):
        self.root = CGROUPS / user_slice(user_uid(user), GAME_SLICE) if user is not None else None
        self.catalog = catalog
        self.ids = {}  # cgroup id -> game id
        self.games = {}  # game id -> Game, or None if it is unknown or invalid

    def scan(self):
        self.ids = {}
        for scope in self.root.glob("exitlaggame-*.scope"):
            m = re.fullmatch(r"exitlaggame-(.+)-\d+\.scope", scope.name)
            if m:
                for path, _, _ in os.walk(scope):
                    try:
                        self.ids[os.stat(path).st_ino] = m[1]
                    except OSError:
                        pass  # gone meanwhile

    def find(self, proto, local, remote):
        """-> (game id or None if exitlag-run did not start it, Game or None if the id is unknown)"""
        if not self.root or not self.root.is_dir():
            return None, None
        cgroup = socket_cgroup(proto, local, remote)
        if cgroup is None:
            return None, None
        if cgroup not in self.ids:
            self.scan()
        gid = self.ids.get(cgroup)
        if gid is not None and gid not in self.games:
            try:
                self.games[gid] = make_game(gid, self.catalog[gid])
            except (KeyError, ValueError) as e:
                log.warning("exitlag-run %s: no valid game with this id (%s); its connections go direct", gid, e)
                self.games[gid] = None
        return gid, self.games.get(gid)


def original_dst(sock):
    raw = sock.getsockopt(socket.SOL_IP, SO_ORIGINAL_DST, 16)
    port, packed = struct.unpack_from("!2xH4s", raw)
    return socket.inet_ntoa(packed), port


def nodelay(sock):
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


class Shim:
    """Persistent line-protocol connection to the nfapi shim's control port; one request at a time."""

    def __init__(self, host, port):
        self.addr = (host, port)
        self.lock = asyncio.Lock()
        self.reader = self.writer = None
        self.down_until = 0.0

    async def request(self, line):
        """Returns the reply line, or None if the shim is unreachable (ExitLag not running)."""
        async with self.lock:
            if time.monotonic() < self.down_until:
                return None
            for attempt in (1, 2):  # reconnect once if a kept connection went stale
                try:
                    if not self.writer:
                        self.reader, self.writer = await asyncio.wait_for(
                            asyncio.open_connection(*self.addr), 1.0)
                        nodelay(self.writer.get_extra_info("socket"))
                    self.writer.write(line.encode() + b"\n")
                    await self.writer.drain()
                    reply = await asyncio.wait_for(self.reader.readline(), 2.0)
                    if not reply:
                        raise ConnectionError("shim closed the connection")
                    return reply.decode().strip()
                except (OSError, asyncio.TimeoutError, ConnectionError) as e:
                    if self.writer:
                        self.writer.close()
                    self.reader = self.writer = None
                    if attempt == 2:
                        log.warning("shim unreachable (%s): passing connections through directly for 5 s", e)
                        self.down_until = time.monotonic() + 5
            return None


async def pipe(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (OSError, ConnectionError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()  # half-close: let the other direction finish
        except (OSError, RuntimeError):
            pass


class Redirector:
    def __init__(self, args):
        self.args = args
        self.shim = Shim(*args.shim)
        self.launched = Launched(getattr(args, "user", None), getattr(args, "catalog", {}))
        self.ids = itertools.count(int(time.time() * 1000) % 10**9 * 1000 + 1)

    def find_game(self, proto, local, remote):
        """The Game a captured connection belongs to, or None (then it goes direct)."""
        gid, game = self.launched.find(proto, local, remote)
        if gid is not None:
            return game
        name = "tcp" if proto == socket.IPPROTO_TCP else "udp"
        game = next((g for g in self.args.games if g.matches(name, *remote)), None)
        if not game:
            log.warning("%s %s:%d matches no selected game (stale nftables rules?)", name, *remote)
        return game

    async def handle(self, creader, cwriter):
        csock = cwriter.get_extra_info("socket")
        nodelay(csock)
        gip, gport = cwriter.get_extra_info("peername")[:2]
        try:
            oip, oport = original_dst(csock)
        except OSError:
            cwriter.close()
            return
        if (oip, oport) == tuple(self.args.listen):
            cwriter.close()  # not redirected (someone connected to us directly)
            return
        cid = next(self.ids)
        announced = False
        dest = (oip, oport)
        game = self.find_game(socket.IPPROTO_TCP, (gip, gport), (oip, oport))
        reply = None
        if game:
            reply = await self.shim.request(
                f"tcp_connect {cid} {game.pid} {gip} {gport} {oip} {oport} {game.exe}")
        if reply and reply.startswith("ok "):
            _, _flags, nip, nport = reply.split()
            announced = True
            dest = (nip, int(nport))
        elif reply:
            log.warning("shim: %s", reply)
        via = "exitlag" if dest != (oip, oport) else "direct"
        log.info("#%d %s %s:%d -> %s:%d via %s", cid, game.id if game else "-", gip, gport, oip, oport, via)

        usock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        usock.setblocking(False)
        nodelay(usock)
        if via == "exitlag":
            try:
                usock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                usock.bind(("127.0.0.1", gport))  # ExitLag maps the proxied connection by this port
            except OSError as e:  # port taken on loopback: let the game through directly instead
                log.warning("#%d cannot bind 127.0.0.1:%d (%s), going direct", cid, gport, e)
                await self.shim.request(f"tcp_closed {cid}")
                announced, dest, via = False, (oip, oport), "direct"
                usock.close()
                usock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                usock.setblocking(False)
                nodelay(usock)
        try:
            await asyncio.wait_for(asyncio.get_running_loop().sock_connect(usock, dest), 10)
            ureader, uwriter = await asyncio.open_connection(sock=usock)
        except (OSError, asyncio.TimeoutError) as e:
            log.warning("#%d connect to %s:%d failed: %s", cid, *dest, e)
            usock.close()
            cwriter.close()
            if announced:
                await self.shim.request(f"tcp_closed {cid}")
            return
        if announced:
            await self.shim.request(f"tcp_connected {cid}")
        await asyncio.gather(pipe(creader, uwriter), pipe(ureader, cwriter))
        for w in (cwriter, uwriter):
            w.close()
        if announced:
            await self.shim.request(f"tcp_closed {cid}")
        log.info("#%d closed", cid)


# datagram channel to the shim: frame layout and types in shim/nfapi/nfapi.c, "UDP endpoints"
FRAME = struct.Struct("<BBH4sQ")
UF_SEND, UF_RECV, UF_PASS, UF_TAKEN, UF_REFILTER, UF_UNKNOWN = range(1, 7)
F_VERDICT = F_OFFLOAD = 1


def frame(kind, flags, addr, ident, data=b""):
    return FRAME.pack(kind, flags, socket.htons(addr[1]), socket.inet_aton(addr[0]), ident) + data


def udp_socket():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setblocking(False)
    return s


def udp_packet(src, dst, data):
    """IPv4 packet src -> dst for a raw socket. The kernel fills in the IP length, id and checksum; a
    UDP checksum of 0 means none, and the packet never leaves this machine."""
    return (struct.pack("!BBHHHBBH4s4s", 0x45, 0, 0, 0, 0, 64, socket.IPPROTO_UDP, 0,
                        socket.inet_aton(src[0]), socket.inet_aton(dst[0]))
            + struct.pack("!HHHH", src[1], dst[1], 8 + len(data), 0) + data)


class UdpFlow:
    """One UDP socket of a game (its address:port), which may talk to many servers."""
    ANNOUNCING, SHIM, DIRECT = range(3)

    def __init__(self, game_addr, game):
        self.addr = game_addr
        self.game = game
        self.id = 0  # endpoint id at the shim, while announced
        self.state = self.DIRECT
        self.retry = 0.0  # DIRECT: when to try the shim again
        self.pending = []  # (server, data) while ANNOUNCING
        self.offloaded = set()  # servers ExitLag passed for good
        self.logged = set()  # servers whose verdict is known
        self.sock = None  # towards the servers, for what ExitLag passes
        self.used = time.monotonic()


class UdpRelay:
    IDLE = 180  # seconds without a datagram until a flow is forgotten
    RETRY = 5  # seconds between attempts to reach the shim
    MAX_FLOWS = 400
    MAX_PENDING = 64
    MAX_SERVERS = 4096  # per flow (a server browser asks thousands)
    BATCH = 64  # datagrams per wakeup of a socket, so that others get their turn

    def __init__(self, redirector, listen):
        self.r = redirector
        self.loop = asyncio.get_running_loop()
        self.flows = {}  # game (ip, port) -> UdpFlow
        self.by_id = {}
        self.tasks = set()
        self.to_shim = udp_socket()
        self.to_shim.connect(redirector.args.shim)
        self.listener = self.to_game = None
        if listen:
            # raw, so that no port is taken: a socket bound to the server's address would collide with
            # local ones on the same port, and need privileges below 1024
            self.to_game = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_RAW)
            self.to_game.setblocking(False)
            self.to_game.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
            self.listener = udp_socket()
            self.listener.setsockopt(socket.SOL_IP, IP_TRANSPARENT, 1)
            self.listener.bind(listen)
            self.listener.setsockopt(socket.SOL_IP, IP_RECVORIGDSTADDR, 1)
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
            self.loop.add_reader(self.listener, self.on_game)
        self.to_shim.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self.loop.add_reader(self.to_shim, self.on_shim)
        self.spawn(self.expire())

    def spawn(self, coro):
        task = self.loop.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    # ---- from the game ----

    def on_game(self):
        for _ in range(self.BATCH):
            try:
                data, anc, _, src = self.listener.recvmsg(65535, socket.CMSG_SPACE(16))
            except BlockingIOError:
                return
            except OSError as e:
                log.warning("udp: %s", e)
                return
            for level, kind, value in anc:
                if level == socket.SOL_IP and kind == IP_RECVORIGDSTADDR:
                    port, packed = struct.unpack_from("!2xH4s", value)
                    if (dst := (socket.inet_ntoa(packed), port)) != self.r.args.udp_listen:
                        self.datagram(src, dst, data)

    def datagram(self, src, dst, data):
        flow = self.flows.get(src)
        now = time.monotonic()
        if not flow:
            if len(self.flows) >= self.MAX_FLOWS:
                self.close(min(self.flows.values(), key=lambda f: f.used))
            flow = self.flows[src] = UdpFlow(src, self.r.find_game(socket.IPPROTO_UDP, src, dst))
        flow.used = now
        if flow.state == flow.DIRECT and flow.game and now >= flow.retry:
            flow.state = flow.ANNOUNCING
            self.spawn(self.announce(flow))
        if flow.state == flow.ANNOUNCING:
            if len(flow.pending) < self.MAX_PENDING:
                flow.pending.append((dst, data))
        elif flow.state == flow.DIRECT or dst in flow.offloaded:
            self.verdict(flow, dst, "direct")
            self.send_direct(flow, dst, data)
        else:
            self.send_shim(flow, dst, data)

    async def announce(self, flow):
        ident = next(self.r.ids)
        self.by_id[ident] = flow
        flow.id = ident
        reply = await self.r.shim.request(
            f"udp_created {ident} {flow.game.pid} {flow.addr[0]} {flow.addr[1]} {flow.game.exe}")
        if flow.id != ident:  # closed meanwhile
            self.by_id.pop(ident, None)
            if reply == "ok":
                await self.r.shim.request(f"udp_closed {ident}")
            return
        if reply in ("ok", "err id in use"):  # the latter: asked twice, as the first answer took too long
            flow.state = flow.SHIM
        else:
            if reply:  # an older shim: it answers, but has no UDP
                log.warning("shim: %s (UDP goes direct; is the shim up to date? shim/apply.sh, then restart ExitLag)", reply)
            self.by_id.pop(ident, None)
            flow.id, flow.state = 0, flow.DIRECT
            flow.retry = time.monotonic() + (60 if reply else self.RETRY)
        pending, flow.pending = flow.pending, []
        for dst, data in pending:
            self.datagram(flow.addr, dst, data)

    # ---- the shim ----

    def send_shim(self, flow, dst, data):
        try:
            self.to_shim.send(frame(UF_SEND, 0 if dst in flow.logged else F_VERDICT, dst, flow.id, data))
        except ConnectionRefusedError:  # reports an earlier frame; this one was not sent
            self.shim_gone()
            self.datagram(flow.addr, dst, data)
        except OSError as e:  # full buffer, or too large for a frame: lost, as UDP may
            log.debug("udp to the shim: %s", e)

    def on_shim(self):
        for _ in range(self.BATCH):
            try:
                msg = self.to_shim.recv(65535)
            except BlockingIOError:
                return
            except ConnectionRefusedError:
                self.shim_gone()
                return
            except OSError as e:
                log.warning("udp from the shim: %s", e)
                return
            if len(msg) < FRAME.size:
                continue
            kind, flags, port, packed, ident = FRAME.unpack_from(msg)
            flow = self.by_id.get(ident)
            if not flow:
                continue
            addr, data = (socket.inet_ntoa(packed), socket.ntohs(port)), msg[FRAME.size:]
            if kind == UF_RECV:
                flow.used = time.monotonic()
                self.deliver(flow, addr, data)
            elif kind == UF_PASS:
                if flags & F_OFFLOAD:
                    if len(flow.offloaded) >= self.MAX_SERVERS:
                        flow.offloaded.clear()
                    flow.offloaded.add(addr)
                self.verdict(flow, addr, "direct")
                self.send_direct(flow, addr, data)
            elif kind == UF_TAKEN:
                self.verdict(flow, addr, "exitlag")
            elif kind == UF_REFILTER:
                flow.offloaded.clear()
                flow.logged.clear()
            elif kind == UF_UNKNOWN:  # ExitLag restarted
                self.forget_endpoint(flow)
                self.datagram(flow.addr, addr, data)

    def forget_endpoint(self, flow, retry=0.0):
        self.by_id.pop(flow.id, None)
        flow.id, flow.state, flow.retry = 0, flow.DIRECT, retry
        flow.offloaded.clear()
        flow.logged.clear()

    def shim_gone(self):
        """Nothing listens on the datagram channel: ExitLag stopped. Go direct, look again later."""
        for flow in self.flows.values():
            if flow.state == flow.SHIM:
                self.forget_endpoint(flow, time.monotonic() + self.RETRY)

    def verdict(self, flow, dst, via):
        if dst not in flow.logged:
            if len(flow.logged) >= self.MAX_SERVERS:
                flow.logged.clear()
            flow.logged.add(dst)
            log.info("udp %s %s:%d -> %s:%d via %s", flow.game.id if flow.game else "-", *flow.addr, *dst, via)

    # ---- the servers, for what ExitLag passes ----

    def send_direct(self, flow, dst, data):
        if not flow.sock:
            flow.sock = udp_socket()
            flow.sock.bind(("0.0.0.0", 0))
            self.loop.add_reader(flow.sock, self.on_direct, flow, flow.sock)
        try:
            flow.sock.sendto(data, dst)
        except OSError as e:
            log.debug("udp to %s:%d: %s", *dst, e)

    def on_direct(self, flow, sock):
        for _ in range(self.BATCH):
            try:
                data, src = sock.recvfrom(65535)
            except OSError:  # nothing (more) to read, or an ICMP error for an earlier datagram
                return
            flow.used = time.monotonic()
            self.deliver(flow, src, data)

    # ---- to the game ----

    def deliver(self, flow, server, data):
        """Send the game `data` as coming from `server`."""
        try:
            self.to_game.sendto(udp_packet(server, flow.addr, data), (flow.addr[0], 0))
        except OSError as e:
            log.debug("udp reply from %s:%d: %s", *server, e)

    # ---- the end of a flow ----

    def close(self, flow):
        self.flows.pop(flow.addr, None)
        if flow.sock:
            self.loop.remove_reader(flow.sock)
            flow.sock.close()
        if flow.state == flow.SHIM:
            self.spawn(self.r.shim.request(f"udp_closed {flow.id}"))
        self.by_id.pop(flow.id, None)
        flow.id = 0

    async def expire(self):
        while True:
            await asyncio.sleep(self.IDLE / 6)
            limit = time.monotonic() - self.IDLE
            for flow in [f for f in self.flows.values() if f.used < limit]:
                self.close(flow)


def hostport(s):
    host, _, port = s.rpartition(":")
    return host, int(port)


async def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", default="poe2",
                    help="comma-separated ids of the games to capture by port (default: poe2)")
    ap.add_argument("--games-file", action="append", default=[], metavar="JSON",
                    help="more game definitions, same format as games.json (repeatable)")
    ap.add_argument("--listen", type=hostport, default=("127.0.0.1", 47801), help="TCP redirect target (default 127.0.0.1:47801)")
    ap.add_argument("--udp-listen", type=hostport, default=("127.0.0.1", 47802), help="TPROXY target (default 127.0.0.1:47802)")
    ap.add_argument("--user", help="whose games started with exitlag-run to recognize (name or uid)")
    ap.add_argument("--shim", type=hostport, default=("127.0.0.1", 47800), help="nfapi shim control port (default 127.0.0.1:47800)")
    ap.add_argument("--print-nft", metavar="USER", help="print the nftables ruleset capturing USER's game traffic, then exit")
    ap.add_argument("--tcp-ports-only", action="store_true", help="with --print-nft: only the TCP capture by port")
    ap.add_argument("--check", action="store_true", help="check the games' definitions, then exit")
    ap.add_argument("--list", nargs="?", const="", metavar="TEXT",
                    help="list the known games (whose id or name contains TEXT), then exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    args.catalog = read_catalog(args.games_file)
    if args.list is not None:
        list_games(args.catalog, args.list)
        return
    args.games = load_games([g for g in args.games.split(",") if g], args.catalog)
    if args.check:
        for gid, g in args.catalog.items():
            try:
                make_game(gid, g)
            except (KeyError, ValueError) as e:
                raise SystemExit(f"game {gid!r}: {e}")
        return
    if args.print_nft:
        sys.stdout.write(nft_ruleset(args.games, args.print_nft, args.listen[1], args.udp_listen[1],
                                     args.tcp_ports_only))
        return
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    r = Redirector(args)
    server = await asyncio.start_server(r.handle, *args.listen, reuse_address=True)
    try:
        relay = UdpRelay(r, args.udp_listen)  # noqa: F841  (alive as long as this frame)
    except PermissionError:
        raise SystemExit("UDP needs CAP_NET_RAW: run as root or as the system unit")
    log.info("listening on %s:%d, shim at %s:%d, games by port: %s; by process: %s", *args.listen, *args.shim,
             ", ".join(g.id for g in args.games) or "none",
             f"those started with exitlag-run by {args.user}" if args.user is not None else "off (no --user)")
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
