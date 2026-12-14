"""shimctl.py: send one command to the nfapi shim's control channel and print the reply.

usage: python3 -I shimctl.py <command...>
  e.g. shimctl.py hook                      (debug: log ExitLag's app match + rules per connection)
       shimctl.py memscan pathofexile       (debug: find strings in ExitLag's memory)
       shimctl.py catalog > state/catalog.txt   (the app catalog, for redirector/gen-games.py)
       shimctl.py tcp_connect 1 40000 192.0.2.2 50000 203.0.113.10 21360 C:\\x\\Path of Exile 2\\PathOfExileSteam.exe
         (ExitLag passes documentation and private remotes like this one before matching the app;
          use one of the game's real server addresses to see proxify)
Commands are listed in shim/nfapi/nfapi.c ("Control channel"). Port: $EXITLAG_SHIM_PORT or 47800.
"""
import os
import socket
import sys

if len(sys.argv) < 2:
    sys.exit(__doc__)
c = socket.create_connection(("127.0.0.1", int(os.environ.get("EXITLAG_SHIM_PORT", "47800"))), timeout=120)
f = c.makefile("rwb")
f.write(" ".join(sys.argv[1:]).encode() + b"\n")
f.flush()
while line := f.readline():
    if line.startswith(b"data "):  # memdump: raw bytes follow
        sys.stdout.buffer.write(f.read(int(line.split()[1])))
        continue
    sys.stdout.write(line.decode(errors="replace"))
    if line.startswith((b"ok", b"err", b"end")):
        break
