"""selftest.py: check that ExitLag relays a connection tagged as the game, without root and without
the game. Run while ExitLag is up (../launch.sh) with Path of Exile 2 enabled.

It runs the redirector in-process with only SO_ORIGINAL_DST stubbed (that one needs the nftables
rule), and plays the game's part with real sockets: one real connection to the target, standing in for
the game's own NATed socket (ExitLag checks it exists), plus one from the same address:port into the
redirector, which sends an HTTP request.

Target: portquiz.net answers HTTP on every TCP port, and 21360 falls inside PoE2's rule (TCP
21350-21400, any address), so ExitLag proxifies it through its bridges and final server.

usage: python3 -I selftest.py [host [port]]
"""
import asyncio
import importlib.util
import logging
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

host = sys.argv[1] if len(sys.argv) > 1 else "portquiz.net"
port = int(sys.argv[2]) if len(sys.argv) > 2 else 21360
ip = socket.gethostbyname(host)
er.original_dst = lambda sock: (ip, port)
result = {}


class Args:
    listen = ("127.0.0.1", 47811)
    shim = ("127.0.0.1", 47800)
    games = er.load_games(["poe2"])


def body_complete(data):
    """True once `data` holds a whole HTTP response (Content-Length or chunked)."""
    head, sep, body = data.partition(b"\r\n\r\n")
    if not sep:
        return False
    length = re.search(rb"(?im)^content-length:\s*(\d+)", head)
    if length:
        return len(body) >= int(length.group(1))
    return re.search(rb"(?im)^transfer-encoding:\s*chunked", head) is not None and body.endswith(b"0\r\n\r\n")


def game():
    time.sleep(0.3)
    probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    probe.connect((ip, port))  # no packets sent: just picks the source address
    lan = probe.getsockname()[0]
    probe.close()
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


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    r = er.Redirector(Args)
    server = await asyncio.start_server(r.handle, *Args.listen, reuse_address=True)
    t = threading.Thread(target=game, daemon=True)
    t.start()
    while t.is_alive():
        await asyncio.sleep(0.1)
    await asyncio.sleep(0.5)
    server.close()


asyncio.run(main())
print(f"{host}:{port}: {result.get('status') or 'no response'} — {result.get('bytes', 0)} bytes in "
      f"{result.get('secs', 0):.2f} s" + (f" ({result['error']})" if "error" in result else ""))
print("PASS if the redirector logged 'via exitlag' above and the status is 200; ExitLag's log (state/home/client.log)\n"
      "shows the route ('[BridgePool #n] FinalServer: ...').")
