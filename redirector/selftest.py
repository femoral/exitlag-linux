"""selftest.py: check that ExitLag relays traffic tagged as a game, without root and without the
game. Run while ExitLag is up (../launch.sh) with the game enabled in it.

  python3 -I selftest.py [host [port]]          TCP, as Path of Exile 2
  python3 -I selftest.py --udp [host [port]]    UDP, as Mabinogi

It runs the redirector in-process, without the capture (that needs the nftables rules), and plays the
game's part.
TCP: one real connection to the target, standing in for the game's own NATed socket (ExitLag checks it
exists), plus one from the same address:port into the redirector, which sends an HTTP request.
portquiz.net answers HTTP on every TCP port, and 21360 falls inside PoE2's rule (TCP 21350-21400, any
address), so ExitLag proxifies it through its bridges and final server.
UDP: a few datagrams, each a QUIC packet of a version nobody speaks, which every QUIC server answers
with one "version negotiation" packet. cloudflare-quic.com does on 8443, and Mabinogi's rule (any
protocol, ports 8000-9000, any address) covers that. Replies must come back through ExitLag.
"""
import asyncio
import dataclasses
import importlib.util
import logging
import os
import pathlib
import re
import socket
import sys
import threading
import time

here = pathlib.Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("redirect", here / "exitlag-redirect.py")
er = importlib.util.module_from_spec(spec)
spec.loader.exec_module(er)

argv = sys.argv[1:]
udp = argv[:1] == ["--udp"]
argv = argv[udp:]
host = argv[0] if argv else ("cloudflare-quic.com" if udp else "portquiz.net")
port = int(argv[1]) if len(argv) > 1 else (8443 if udp else 21360)
ip = socket.gethostbyname(host)
er.original_dst = lambda sock: (ip, port)
result = {}


class Args:
    listen = ("127.0.0.1", 47811)
    shim = ("127.0.0.1", 47800)
    games = er.load_games(["mabinogi" if udp else "poe2"], er.read_catalog())


def body_complete(data):
    """True once `data` holds a whole HTTP response (Content-Length or chunked)."""
    head, sep, body = data.partition(b"\r\n\r\n")
    if not sep:
        return False
    length = re.search(rb"(?im)^content-length:\s*(\d+)", head)
    if length:
        return len(body) >= int(length.group(1))
    return re.search(rb"(?im)^transfer-encoding:\s*chunked", head) is not None and body.endswith(b"0\r\n\r\n")


def lan_address():
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.connect((ip, port))  # no packets sent: just picks the source address
    lan = probe.getsockname()[0]
    probe.close()
    return lan


def game():
    time.sleep(0.3)
    lan = lan_address()
    own = socket.socket()  # what the game's NATed socket looks like in the TCP table
    own.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    own.bind((lan, 0))
    own.connect((ip, port))
    c = socket.socket()
    c.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    c.bind(own.getsockname())
    c.connect(Args.listen)
    c.settimeout(15)
    t0 = time.time()
    # keep-alive, read up to the end of the body: with "Connection: close" the server closes right
    # after its last bytes, and ExitLag sometimes drops those (docs/internals.md, "Relay model")
    c.sendall(f"GET / HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
    data = b""
    try:
        while b := c.recv(65536):
            data += b
            if body_complete(data):
                break
    except OSError as e:
        result["error"] = e
    result.update(bytes=len(data), secs=time.time() - t0, status=data.split(b"\r\n")[0].decode(errors="replace"))
    c.close()
    own.close()


async def main_tcp():
    r = er.Redirector(Args)
    server = await asyncio.start_server(r.handle, *Args.listen, reuse_address=True)
    t = threading.Thread(target=game, daemon=True)
    t.start()
    while t.is_alive():
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.5)
    server.close()
    print(f"{host}:{port}: {result.get('status') or 'no response'} — {result.get('bytes', 0)} bytes in "
          f"{result.get('secs', 0):.2f} s" + (f" ({result['error']})" if "error" in result else ""))
    print("PASS if the redirector logged 'via exitlag' above and the status is 200; ExitLag's log (state/home/client.log)\n"
          "shows the route ('[BridgePool #n] FinalServer: ...').")


async def main_udp():
    Args.games = [dataclasses.replace(Args.games[0], udp=((port, port),))]
    r = er.Redirector(Args)
    relay = er.UdpRelay(r, None)
    replies, direct = [], []
    relay.send_direct = lambda flow, server, data: direct.append(server)
    relay.deliver = lambda flow, server, data: replies.append((time.monotonic(), server, data))
    own = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # the game's socket: only its address is used
    own.bind((lan_address(), 0))
    times, answered = [], 0
    for _ in range(8):
        count, t0 = len(replies), time.monotonic()
        relay.datagram(own.getsockname(), (ip, port),
                       bytes([0xC0]) + bytes.fromhex("1a2a3a4a") + b"\x08" + os.urandom(8) + b"\x08" + os.urandom(8) + bytes(1177))
        while len(replies) == count and time.monotonic() < t0 + 3:
            await asyncio.sleep(0.002)
        if len(replies) > count:
            when, server, data = replies[-1]
            if server == (ip, port) and data[:1] >= b"\x80" and data[1:5] == bytes(4):  # version 0: negotiation
                answered += 1
                times.append(when - t0)
    flow = relay.flows[own.getsockname()]
    relayed = flow.state == flow.SHIM and not direct
    relay.close(flow)
    await asyncio.sleep(0.3)  # let udp_closed out
    print(f"{host}:{port}/udp: {answered} of 8 datagrams answered" +
          (f", fastest in {min(times) * 1000:.0f} ms" if times else "") + (", all through ExitLag" if relayed else ", NOT through ExitLag"))
    print("PASS" if relayed and answered >= 6 else
          "FAIL: is Mabinogi enabled in ExitLag? Its log (state/home/client.log) has the decision: '[UDP] ... -> proxify'")


logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
asyncio.run(main_udp() if udp else main_tcp())
