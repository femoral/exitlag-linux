"""exitlag-redirect: hand the games' TCP connections to ExitLag (running under Wine) as if ExitLag's
WFP driver had caught them.

An nftables rule (--print-nft) REDIRECTs the user's connections to the selected games' ports to this
process. For each one:

  1. read the original destination (SO_ORIGINAL_DST) and the game's own (address, port), and pick
     the game whose ports (and destination, if it has one) match;
  2. announce it to the nfapi shim inside ExitLag ("tcp_connect ..."), tagged with that game's
     process path: ExitLag's tcpConnectRequest handler decides per process/port rules and rewrites
     the destination to its local proxy;
  3. connect to that proxy *from 127.0.0.1:<game's source port>* (ExitLag keys the proxied
     connection by local port), report tcp_connected, and splice both directions;
  4. if ExitLag says "pass", or is not running, connect straight to the original destination.

ExitLag also checks that the original connection still exists in the system TCP table: it does,
because the game's own socket keeps (game address -> original destination) under NAT.

Games: games-catalog.json (generated from ExitLag's catalog by gen-games.py) and games.json (checked
by hand, wins) next to this file, plus --games-file; --list searches them. Must not be subject to the redirect itself:
the rule matches only the game user's sockets, and this runs as another user (root under
redirect.sh, a dynamic user under the NixOS module).
"""
import argparse
import asyncio
import ipaddress
import itertools
import json
import logging
import pathlib
import pwd
import socket
import struct
import sys
import time
from dataclasses import dataclass

SO_ORIGINAL_DST = 80
HERE = pathlib.Path(__file__).resolve().parent
# generated from ExitLag's catalog (gen-games.py), then the hand-checked entries, which win
GAMES_FILES = (HERE / "games-catalog.json", HERE / "games.json")
NFT_TABLE = "exitlag_redirect"
log = logging.getLogger("exitlag-redirect")


@dataclass(frozen=True)
class Game:
    id: str
    exe: str  # Windows path reported to ExitLag; its basename selects the app in ExitLag's catalog
    tcp: tuple  # ((lo, hi), ...) remote ports
    dest: object  # ipaddress.IPv4Network or None (any address)
    pid: int  # made-up process id, one per game

    def matches(self, ip, port):
        return (any(lo <= port <= hi for lo, hi in self.tcp)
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


def load_games(ids, files=()):
    """The games named in `ids`, in that order (see read_catalog)."""
    catalog = read_catalog(files)
    games = []
    for n, gid in enumerate(ids):
        if gid not in catalog:
            raise SystemExit(f"unknown game {gid!r}; find its id with --list <part of its name>")
        g = catalog[gid]
        try:
            dest = ipaddress.IPv4Network(g["dest"]) if g.get("dest") else None
            games.append(Game(gid, g["exe"], parse_ports(g["tcp"]), dest, 40000 + 4 * n))
        except (KeyError, ValueError) as e:
            raise SystemExit(f"game {gid!r}: {e}")
    return games


def list_games(catalog, text):
    text = text.lower()
    for gid, g in sorted(catalog.items()):
        if text in gid or text in g.get("name", "").lower():
            note = g.get("note")
            print(f"{gid:32} {g.get('name', '')[:40]:40} tcp {g.get('tcp', '?')}" + (f"  ({note})" if note else ""))


def nft_ruleset(games, user, listen_port):
    """nftables script that (re)creates the redirect table for `user`'s sockets."""
    uid = int(user) if str(user).isdigit() else pwd.getpwnam(user).pw_uid
    lines = []
    for g in games:
        match = f"meta skuid {uid} ip daddr != 127.0.0.0/8"
        if g.dest:
            match += f" ip daddr {g.dest}"
        ports = ", ".join(str(lo) if lo == hi else f"{lo}-{hi}" for lo, hi in g.tcp)
        lines.append(f"    {match} tcp dport {{ {ports} }} counter redirect to :{listen_port}  # {g.id}")
    rules = "\n".join(lines)
    # "add" first so that "delete" also succeeds when the table does not exist yet: one atomic replace
    return (f"add table ip {NFT_TABLE}\ndelete table ip {NFT_TABLE}\n"
            f"table ip {NFT_TABLE} {{\n  chain output {{\n"
            f"    type nat hook output priority dstnat; policy accept;\n{rules}\n  }}\n}}\n")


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
        self.ids = itertools.count(int(time.time() * 1000) % 10**9 * 1000 + 1)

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
        game = next((g for g in self.args.games if g.matches(oip, oport)), None)
        reply = None
        if game:
            reply = await self.shim.request(
                f"tcp_connect {cid} {game.pid} {gip} {gport} {oip} {oport} {game.exe}")
        else:
            log.warning("#%d %s:%d matches no selected game (stale nftables rule?)", cid, oip, oport)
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


def hostport(s):
    host, _, port = s.rpartition(":")
    return host, int(port)


async def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--games", default="poe2", help="comma-separated game ids (default: poe2)")
    ap.add_argument("--games-file", action="append", default=[], metavar="JSON",
                    help="more game definitions, same format as games.json (repeatable)")
    ap.add_argument("--listen", type=hostport, default=("127.0.0.1", 47801), help="redirect target (default 127.0.0.1:47801)")
    ap.add_argument("--shim", type=hostport, default=("127.0.0.1", 47800), help="nfapi shim control port (default 127.0.0.1:47800)")
    ap.add_argument("--print-nft", metavar="USER", help="print the nftables ruleset redirecting USER's sockets, then exit")
    ap.add_argument("--list", nargs="?", const="", metavar="TEXT",
                    help="list the known games (whose id or name contains TEXT), then exit")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    if args.list is not None:
        list_games(read_catalog(args.games_file), args.list)
        return
    args.games = load_games([g for g in args.games.split(",") if g], args.games_file)
    if not args.games:
        raise SystemExit("no games selected")
    if args.print_nft:
        sys.stdout.write(nft_ruleset(args.games, args.print_nft, args.listen[1]))
        return
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    r = Redirector(args)
    server = await asyncio.start_server(r.handle, *args.listen, reuse_address=True)
    log.info("listening on %s:%d, shim at %s:%d, games: %s", *args.listen, *args.shim,
             ", ".join(g.id for g in args.games))
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
