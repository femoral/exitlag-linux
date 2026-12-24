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
sees it through the shim's datagram channel. If it takes the datagram, its relay's replies are sent
to the game as packets from the server's address. If it passes it, or is not running, the datagram
goes out as the game sent it, from the game's own address and port; the server's answer then
reaches the game without us, and the rules leave that conversation alone from then on. Both need a
raw socket (CAP_NET_RAW).

Games: games-catalog.json (generated from ExitLag's catalog by gen-games.py) and games.json (checked
by hand, wins) next to this file, plus --games-file; --list searches them. Must not be subject to the
capture itself: the rules match only the game user's sockets, and this runs as another user (root
under redirect.sh, a dynamic user as a system unit).
"""
import argparse
import array
import asyncio
import errno
import ipaddress
import itertools
import json
import logging
import os
import pathlib
import pwd
import random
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


def nft_ruleset(games, user, listen_port, udp_port, tcp_ports_only=False, skip_oif=()):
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
    for name in skip_oif:  # see rules.sh
        tcp.append(f'oifname "{name}" accept')
        udp.append(f'oifname "{name}" accept')
    if CLIENT_SLICE in in_slice:  # ExitLag's own connections to its relays use any port
        tcp.append(f"{in_slice[CLIENT_SLICE]} accept")
        udp.append(f"{in_slice[CLIENT_SLICE]} accept")
    udp.append("fib daddr type != unicast accept  # local, broadcast, multicast")
    # conversations with an answer that came past us: servers ExitLag passed, those already going when
    # the rules were loaded (diverting them now would change the address the server knows), and peers
    # that contacted the game first
    udp.append("ct state established accept")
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
            # the relay's replies to the game stay out of connection tracking: to it, what ExitLag relays has
            # no answer, so it is never "established" and all of it keeps coming here
            + chain("udp_replies", "filter hook output priority raw",
                    ['oifname "lo" meta l4proto udp fib saddr type != local notrack'])
            # the mark reroutes the datagram to lo (rules.sh), where TPROXY hands it to UdpRelay
            + chain("udp_output", "route hook output priority mangle", udp)
            + chain("udp_divert", "filter hook prerouting priority mangle",
                    [f'iifname "lo" meta l4proto udp meta mark {UDP_MARK:#x} tproxy to 127.0.0.1:{udp_port} accept'])
            + "}\n")


def socket_info(proto, local, remote):
    """(cookie, cgroup id) of the user's socket local -> remote, or None (sock_diag; needs no
    privileges). The cookie is unique per socket; the cgroup id is the inode of its directory."""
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
        cookie, cgroup = struct.unpack_from("=Q", msg, 16 + 4 + 40)[0], None
        off, end = 88, struct.unpack_from("=I", msg)[0]
        while off + 4 <= end:
            size, kind = struct.unpack_from("=HH", msg, off)
            if size < 4:
                break
            if kind == 21 and size >= 12:  # INET_DIAG_CGROUP_ID
                cgroup = struct.unpack_from("=Q", msg, off + 4)[0]
            off += (size + 3) & ~3
        return cookie, cgroup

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

    def find(self, cgroup):
        """-> (game id or None if exitlag-run did not start it, Game or None if the id is unknown)"""
        if cgroup is None or not self.root or not self.root.is_dir():
            return None, None
        if cgroup not in self.ids:
            self.scan()
        gid = self.ids.get(cgroup)
        if gid is not None and gid not in self.games:
            try:
                # typed by hand in a launch option: "Warframe" will do for warframe
                key = gid if gid in self.catalog else next((k for k in self.catalog if k.lower() == gid.lower()), gid)
                self.games[gid] = make_game(key, self.catalog[key])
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

    def find_game(self, proto, remote, info):
        """The Game a captured connection to `remote` belongs to, or None (then it goes direct); `info` is
        its socket_info()."""
        gid, game = self.launched.find(info and info[1])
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
        game = self.find_game(socket.IPPROTO_TCP, (oip, oport),
                              socket_info(socket.IPPROTO_TCP, (gip, gport), (oip, oport)))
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


IP_PKTINFO = 8
FRAGMENT = 1200  # bytes per fragment when a datagram exceeds the interface's MTU


def udp_packets(src, dst, data, checksum=True, fragment=False):
    """IPv4 packet(s) src -> dst for a raw socket. The kernel fills in length and header checksum, and
    the id where it is 0. Without `checksum`, the UDP checksum is 0 = none (on lo it is not needed)."""
    saddr, daddr = socket.inet_aton(src[0]), socket.inet_aton(dst[0])
    size = 8 + len(data)
    payload = struct.pack("!HHHH", src[1], dst[1], size, 0) + data
    if checksum:
        words = array.array("H", saddr + daddr + struct.pack("!HH", socket.IPPROTO_UDP, size) + payload + bytes(size % 2))
        total = sum(words)
        while total >> 16:
            total = (total & 0xffff) + (total >> 16)
        payload = payload[:6] + struct.pack("=H", ~total & 0xffff or 0xffff) + payload[8:]

    def header(ident, frag):
        return struct.pack("!BBHHHBBH4s4s", 0x45, 0, 0, ident, frag, 64, socket.IPPROTO_UDP, 0, saddr, daddr)

    if not fragment:
        return [header(0, 0) + payload]
    ident = random.randrange(1, 65536)
    return [header(ident, off // 8 | (0x2000 if off + FRAGMENT < len(payload) else 0)) + payload[off:off + FRAGMENT]
            for off in range(0, len(payload), FRAGMENT)]


class UdpFlow:
    """One UDP socket of a game (its address:port), which may talk to many servers."""
    ANNOUNCING, SHIM, DIRECT = range(3)

    def __init__(self, game_addr, game, server, cookie):
        self.addr = game_addr
        self.game = game
        self.server = server  # the one it sent to last
        self.cookie = cookie  # of the socket, or None if it could not be found
        self.id = 0  # endpoint id at the shim, while announced
        self.state = self.DIRECT
        self.retry = 0.0  # DIRECT: when to try the shim again
        self.pending = []  # (server, data) while ANNOUNCING
        self.offloaded = set()  # servers ExitLag passed for good
        self.logged = set()  # servers whose verdict is known
        self.used = self.checked = time.monotonic()
        self.gone = 0  # checks in a row that did not find the socket


class UdpRelay:
    """A flow lives as long as the game's socket, like the driver's endpoints: ExitLag keeps relays per
    local port and server, and one whose endpoint was closed early does not work again."""
    CHECK = 10  # seconds between checks whether a quiet flow's socket still exists
    RESUME = 1  # seconds of silence after which the port may be another socket's
    RETRY = 5  # seconds between attempts to reach the shim
    MAX_FLOWS = 3000
    MAX_PENDING = 64
    MAX_SERVERS = 4096  # per flow (a server browser asks thousands)
    BATCH = 64  # datagrams per wakeup of a socket, so that others get their turn

    def __init__(self, redirector, listen):
        self.r = redirector
        self.loop = asyncio.get_running_loop()
        self.flows = {}  # game (ip, port) -> UdpFlow
        self.by_id = {}
        self.tasks = set()
        self.to_shim = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.to_shim.setblocking(False)
        self.to_shim.connect(redirector.args.shim)
        self.to_shim.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
        self.listener = self.raw = None
        if listen:
            self.raw = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_RAW)
            self.raw.setblocking(False)
            self.raw.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 << 20)
            self.listener = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.listener.setblocking(False)
            self.listener.setsockopt(socket.SOL_IP, IP_TRANSPARENT, 1)
            self.listener.setsockopt(socket.SOL_IP, IP_RECVORIGDSTADDR, 1)
            self.listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
            self.listener.bind(listen)
            self.loop.add_reader(self.listener, self.on_game)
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
        now = time.monotonic()
        flow = self.flows.get(src)
        if flow and now - flow.used > self.RESUME:
            flow = self.same_game(flow, dst)
        if not flow:
            if len(self.flows) >= self.MAX_FLOWS:
                self.close(min(self.flows.values(), key=lambda f: f.used))
            info = socket_info(socket.IPPROTO_UDP, src, dst)
            flow = self.flows[src] = UdpFlow(src, self.r.find_game(socket.IPPROTO_UDP, dst, info), dst, info and info[0])
        flow.used, flow.server = now, dst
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

    def same_game(self, flow, dst):
        """The flow, or None after closing it because its port now belongs to another game's socket. A new
        socket of the same game keeps the endpoint: ExitLag's relays go on working for it."""
        info = socket_info(socket.IPPROTO_UDP, flow.addr, dst)
        if info and info[0] != flow.cookie:
            if self.r.find_game(socket.IPPROTO_UDP, dst, info) != flow.game:
                self.close(flow)
                return None
            flow.cookie = info[0]
        return flow

    async def announce(self, flow):
        flow.id = asked = next(self.r.ids)
        reply = await self.r.shim.request(
            f"udp_created {asked} {flow.game.pid} {flow.addr[0]} {flow.addr[1]} {flow.game.exe}")
        # the shim may know this socket already (from before a restart of ours) and tell that endpoint's id
        ident = int(reply.split()[1]) if reply and reply.startswith("ok ") else 0
        if flow.id != asked:  # closed meanwhile
            if ident:
                await self.r.shim.request(f"udp_closed {ident}")
            return
        flow.id = ident
        if ident:
            self.by_id[ident] = flow
            flow.state = flow.SHIM
        else:
            if reply:  # an older shim: it answers, but has no UDP
                log.warning("shim: %s (UDP goes direct; is the shim up to date? shim/apply.sh, then restart ExitLag)", reply)
            flow.state = flow.DIRECT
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

    # ---- out: raw packets, so no port is taken here (a socket bound to these addresses would collide
    # ---- with the game's own, or with others on the same port number)

    def send_direct(self, flow, dst, data):
        """To the server, as if the game's datagram had never been diverted."""
        source = [(socket.SOL_IP, IP_PKTINFO, struct.pack("=I4s4s", 0, socket.inet_aton(flow.addr[0]), bytes(4)))]
        try:
            try:
                self.raw.sendmsg(udp_packets(flow.addr, dst, data), source, 0, (dst[0], 0))
            except OSError as e:
                if e.errno != errno.EMSGSIZE:
                    raise
                for packet in udp_packets(flow.addr, dst, data, fragment=True):
                    self.raw.sendmsg([packet], source, 0, (dst[0], 0))
        except OSError as e:
            log.debug("udp to %s:%d: %s", *dst, e)

    def deliver(self, flow, server, data):
        """To the game, as coming from `server`."""
        try:
            self.raw.sendto(udp_packets(server, flow.addr, data, checksum=False)[0], (flow.addr[0], 0))
        except OSError as e:
            log.debug("udp reply from %s:%d: %s", *server, e)

    # ---- the end of a flow ----

    def close(self, flow):
        self.flows.pop(flow.addr, None)
        if flow.state == flow.SHIM:
            self.spawn(self.r.shim.request(f"udp_closed {flow.id}"))
        self.by_id.pop(flow.id, None)
        flow.id = 0

    async def expire(self):
        while True:
            await asyncio.sleep(1)
            for n, flow in enumerate(list(self.flows.values())):
                now = time.monotonic()
                if now - max(flow.used, flow.checked) < self.CHECK or flow.state == flow.ANNOUNCING:
                    continue
                flow.checked = now
                flow.gone = 0 if socket_info(socket.IPPROTO_UDP, flow.addr, flow.server) else flow.gone + 1
                if flow.gone >= 2 and self.flows.get(flow.addr) is flow:
                    self.close(flow)
                if n % 50 == 49:
                    await asyncio.sleep(0)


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
    ap.add_argument("--skip-oif", action="append", default=[], metavar="INTERFACE",
                    help="with --print-nft: leave traffic going out there alone (repeatable)")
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
                                     args.tcp_ports_only, args.skip_oif))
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
