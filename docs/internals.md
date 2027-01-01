# How ExitLag works, and how this project feeds it

Version-independent behaviour. Addresses, sizes and data for a specific build live in
`docs/versions/<version>.md`; when one of those contradicts this file, the build changed and this
file needs updating.

## Components

| Binary | Role |
|---|---|
| `ExitLag.exe` | Qt 6 Quick GUI **and** the capture layer: the only module importing `nfapi.dll` / `ndisapi.dll`. Decides per connection whether to proxify it. |
| `libexitlag.dll` | Relay engine (boost.asio, OpenSSL, Winsock). No driver access. Exports full MSVC C++ symbols (`BridgePool`, `FinalServer`, `API::set_multibridge_routes`, …). From 5.25 on the engine is linked into ExitLag.exe and the DLL is an unused, older copy: good for names, not for facts. |
| `nfapi.dll` + `nfextlag.sys` | NetFilter SDK (commercial, netfiltersdk.com), driver renamed. ExitLag's "WFP" packet-redirection method. **Replaced by the shim.** |
| `ndisapi.dll` + `ndextlag.sys` | Windows Packet Filter (NDISAPI), the "NDIS" method. Unused here: its driver fails to install under Wine, so ExitLag falls back to NFSDK. |
| `ExitLagPmService.exe` | FPS overlay / hardware telemetry. Not networking. |
| `handler.exe` | Updater and crash handler. |

From 5.25 on `ExitLag.exe` is packed with **Themida**: the file's import table is a stub, the code
exists only in the running process (`scripts/unpacked-exe.py` saves it), and the unpacker resolves
the real imports itself at start (see "Running under Wine"). Earlier builds had no packer. No
signature checks (`WinVerifyTrust` is not imported). Qt and OpenSSL are the vendors' official builds.

## Relay model

ExitLag is an L4 **payload relay**, not a packet tunnel. The game's TCP connection is terminated at
a local proxy inside ExitLag.exe; libexitlag carries the byte stream over several **bridges** at once
(multipath) to a **final server** near the game server, which opens the real connection. Loss on the
long haul is repaired between bridges and final server, so it never stalls the game's own TCP
retransmit timer. That is the "smoother inventory" effect.

**Bridges are TCP or UDP, whatever the game's protocol.** "TCP routes" and "UDP routes" under a game's
Advanced settings say how many of each carry its *TCP* connections (`tcp_connection__tcp_routes` /
`…__udp_routes` in `storage.db`; most games default to 2 TCP). Over UDP bridges only, data is split into small packets.
With at least one TCP bridge it is not: what one read returns (up to 32 KiB) is one packet, sent over
every bridge, on the UDP ones as one datagram. The servers do the same, and what exceeds ExitLag's
receive buffer (16 KiB) is logged as `Received packet from UDP-socket … is incomplete or/and corrupted` and
arrives over the TCP bridge instead. Harmless in itself, but see `WSAEMSGSIZE` in "Running under Wine".
The first connection after a start can still use the default routes.

When the server sends its last bytes and closes at once, ExitLag sometimes acts on the close
(`DS sent TCP FIN`, `Close: DS and app sent TCP FIN`) before the data that arrives on another bridge
right after it, and the app gets nothing or a truncated tail (seen with `Connection: close` HTTP,
about half of the runs). Long-lived game connections are not affected in practice; the selftest
uses keep-alive and reads `Content-Length` so it does not depend on this.

## The NFSDK contract (what the shim implements)

- ExitLag imports 18 `nfapi` functions. `shim/nfapi/gen-def.py` regenerates the export list from
  whatever ExitLag.exe imports and fails the build if `nfapi.c` lacks one. A packed build hides its
  imports; a missing function then shows as the unpacker's "Wrong DLL present" at start.
- `nf_init(driverName, handler)`: `handler` is an `NF_EventHandler`, an MSVC C++ object with 16
  virtual methods in SDK order (threadStart, threadEnd, tcpConnectRequest, tcpConnected, tcpClosed,
  tcpReceive, tcpSend, tcpCanReceive, tcpCanSend, udpCreated, udpConnectRequest, udpClosed,
  udpReceive, udpSend, udpCanReceive, udpCanSend). x64 member calls pass `this` in rcx, so the shim
  calls slot *n* as a plain C function of `(this, …)`.
- Events are delivered from threads the driver API announces with `threadStart`; the shim uses one
  such thread for everything.
- `NF_TCP_CONN_INFO` (packed, 67 bytes): +0 filteringFlag, +4 processId, +8 direction, +9 ip_family,
  +11 localAddress[28], +39 remoteAddress[28]. Addresses are Windows `sockaddr_in`/`sockaddr_in6`.
- ExitLag imports no `nf_tcpPostSend`/`nf_tcpPostReceive`: it never handles TCP payload through the
  driver. It **redirects**: inside `tcpConnectRequest` it rewrites `remoteAddress` to its own local
  proxy. This is why a Linux-side redirect plus one announcement per connection is enough.
- Startup checks ExitLag performs: the `nfextlag` service exists and runs (`nfsdk service:
  status=4`), `nf_init` succeeds, and the driver's version and `nf_getExtensionsVersion()` match what
  this ExitLag build expects (`Nfsdk bad driver version detected` otherwise). The stub
  `nfextlag.sys` carries the real driver's version resource for that reason.
- `nf_setRulesEx` receives a fixed set of allow-rules (loopback and similar); nothing is captured by
  rule. The per-connection decision happens in the handler.

### UDP

Unlike TCP, ExitLag handles every UDP datagram itself. An **endpoint** is one local socket of a
process, whatever the number of servers it talks to.

- `udpCreated(id, info)`: `NF_UDP_CONN_INFO` (packed, 34 bytes): +0 processId, +4 ip_family,
  +6 localAddress[28]. `udpClosed(id, info)` ends it (`info` unused).
  `udpConnectRequest` only serves ExitLag's DNS override; the shim does not send it.
- `udpSend(id, remote[28], data, len, options)`: a datagram the process sends. `options`
  (`NF_UDP_OPTIONS`, packed: flags u32, optionsLength i32, options[1]) must not be NULL: ExitLag copies
  9 + optionsLength bytes and hands them back with the replies. The decision is per endpoint and
  server, made on the first datagram by the same matcher as for TCP, logged as `[UDP] … -> proxify|pass`,
  and **visible in the calls made before `udpSend` returns**:

  | Decision | Calls inside `udpSend` |
  |---|---|
  | pass | `nf_udpPostSend` with the same data (the driver sends it), then, except for DNS, `nf_udpAddRemoteAddrRule(id, {ip[16], port, 1})`: "Offload", this endpoint's traffic with that server need not come here any more |
  | proxify | none: the data is copied to a queue (limited in datagrams and in their size) that ExitLag's own threads relay |
  | drop | none |
  | unknown endpoint | `nf_udpPostSend`, then `nf_udpDisableFiltering(id)` |

- **A relay stays bound to the endpoint that opened it.** Relays are looked up by local port, server
  address and server port; while one lives, a datagram from another endpoint with the same local port
  goes into it, but its replies still name the first endpoint. `udpClosed` closes the endpoint's relays,
  except for apps with "UDP bridges reuse" (remote config `win_reuse_udp_bridges`), whose relays are only
  *detached*: replies are dropped (`Ignore downstream for detatched connection`) until a **new** local
  port of the same app contacts the same server. The same local port never revives one. So an endpoint
  must be announced once and live exactly as long as the game's socket; closing it early, or announcing
  the socket again under another id, leaves the game without replies.
- Relay replies come from other threads, later, through `nf_udpPostReceive(id, remote, data, len,
  options)`, with the game server as `remote`.
- `udpReceive` is for datagrams that arrive for a filtered endpoint from the network. ExitLag gives them
  back with `nf_udpPostReceive` unless it relays that connection. The shim never calls it: the
  answers to what ExitLag passes reach the game without us.
- `nf_udpEnableFiltering(id)` is called for every endpoint when rules or routes change ("Reset UDP
  socket"): the offloads are void, ask again. It can come while a `udpSend` runs on another thread.
- `nf_setUDPFlowCtl` and the other flow-control calls belong to its traffic shaper; ignored.
- There is **no UDP zombie check**: the closer reads the TCP table only. `GetExtendedUdpTable` serves to
  find the owner of an endpoint announced without a pid.

## How ExitLag decides, per connection

1. **Own traffic:** connections from ExitLag's own pid are ignored.
   **Non-public remotes** (private and documentation ranges such as 10.0.0.0/8, 192.0.2.0/24,
   203.0.113.0/24) pass before any app lookup: logged as `<no-app>`, `filteringFlag` 0x12 instead of
   0x212.
2. **Process:** `nf_getProcessNameFromKernel(pid)`; the **basename** is used. No running process
   with that pid is needed; the shim answers with the path the redirector reported.
3. **App:** basename → apps through a map built at proxy start from the app catalog. The catalog is
   downloaded at login and only exists in memory. Only apps the user enabled count.
4. **Rules:** each matched app has a list of rules: action type, protocol/direction flags,
   remote-port ranges, local-port ranges (each range with exception ports), and optional IP sets
   and address lists, some gated by UI toggles (e.g. "Redirect login").
5. **Route:** a route builder turns the first matching rule into a route (final server chosen by
   region / automatically). No matching rule → `pass`.
6. **Decision:** `proxify` rewrites `remoteAddress` to the local proxy `127.0.0.1:<port>`; `pass`
   leaves it alone. Both are logged as
   `[TCP] local -> remote [process (pid) / app|<no-app>] -> proxify|pass` (`[UDP]` likewise).

For capture by port, the app's ports therefore decide what the redirector should take: the game's
`tcp` and `udp` (`redirector/games.json`, `games-catalog.json`) have to cover them; `docs/versions/`
records them per build.
Only the basename of the reported process path matters, so a game's `exe` can be any path ending
in a name the catalog lists.

## After proxify

- **Correlation by source port.** The local proxy matches the incoming connection to the
  announcement by its source port, which must equal the announced local port. Anything else is
  dropped (`No app, rule, or owner found for local port …`). The redirector therefore connects from
  `127.0.0.1:<game's source port>`.
- **Zombie check.** Every few seconds a `ZombieConnCloser` lists TCP connections with
  `GetExtendedTcpTable` (owner-pid connections, IPv4 and IPv6 separately) and closes any relay whose
  original tuple (local → original remote) is missing (`Closing zombie connection …` /
  `Close: Original connection does not exist`). With the real game this check fails: the game's
  socket does not appear the way ExitLag looks for it (probably a dual-stack socket listed under
  IPv6). **Fix in the shim:** it patches ExitLag.exe's `GetExtendedTcpTable` import and appends an
  ESTABLISHED row for every announced connection until `tcp_closed`. That is what Windows would list
  with the real driver. The patch is by import name, so it carries across builds. A packed build has
  no import table to patch: there the shim's DllMain points iphlpapi's `GetExtendedTcpTable` export
  at the wrapper before the unpacker resolves it (`fix_exports`).
- **Known issue:** the last bytes before a close can get lost ("Relay model" above). Data on open
  connections is delivered without delay.

## Running under Wine

Sandbox, display and URL bridge are described at the top of `scripts/common.sh`.

| Symptom | Cause | Handling |
|---|---|---|
| "An Error has ocurred while loading imports. Wrong DLL present." and no `client.log` (5.25 on) | Themida's unpacker resolves every import by name and stops at one Wine does not export: `iphlpapi` `GetOwnerModuleFrom{Tcp,Udp,Tcp6,Udp6}Entry`, `InitializeIpInterfaceEntry`, `SetIpInterfaceEntry`, `{Get,Set,Free}InterfaceDnsSettings`, `ResolveIpNetEntry2`; `powrprof` `PowerWriteDCValueIndex`, `PowerWriteFriendlyName`, `PowerDuplicateScheme` (Wine's loader just stubs these for an unpacked exe) | the shim (loaded first: the exe's stub import table names `nfapi.dll`) adds them to those DLLs' export tables in its DllMain, as stubs failing with `ERROR_NOT_SUPPORTED` (`fix_exports`). A function Wine does have is left alone. A new one: compare Wine's exports with the last unpacked build's imports (5.24), or ExitLag's later imports, and add it to the shim's table |
| ExitLag crashes seconds after a game's TCP connection starts, last lines `… is incomplete or/and corrupted` and `Cannot send packet: More data available`; only with TCP *and* UDP routes, not every time | Wine reports an overlapped socket call twice when a datagram is too big for the buffer and already there: the call fails with `WSAEMSGSIZE` *and* its completion is queued (`STATUS_BUFFER_OVERFLOW` is a warning, not an error, for wineserver). boost.asio then completes an operation that is gone, or the one that reuses its memory. Wine 11.0, and master in 2026-12 | the shim redirects `WSARecv`, `WSARecvFrom`, `WSASend` and `WSASendTo` in ws2_32's export table and turns that failure into "pending" (`once` in `shim/nfapi/nfapi.c`; checked by `tests/e2e`) |
| X error "BadValue … MIT-SHM … X_ShmPutImage", ExitLag exits right after start (5.25 on) | Wine's window surfaces use SysV shared memory; the sandbox has its own IPC namespace, so its segment ids mean other segments (or none) to the X server | test display: Xvfb without MIT-SHM (`scripts/headless.sh`). Not seen so far on a desktop session; if it shows up there, sharing the host's IPC namespace (as Flatpak does for X11 apps) is the usual fix |
| Window frozen ("Logging in… 0%", "Looking for updates… 0%") while `client.log` shows progress | Qt Quick's default Direct3D 11 RHI stops presenting under wined3d | `QSG_RHI_BACKEND=opengl`, `launch.sh` default |
| Update check never finishes | (likely the same freeze) | `--skip-update`; upgrades go through `install.sh` |
| Onboarding carousel never advances | "Next" only opens the website | `launch.sh` sets `state__integer.general_onboarding_state = 1` in `AppData/Local/ExitLag/storage.db` before each start while it is unset or 0 (ExitLag later moves it to 2; tables are `(name, value)`, created lazily, so pre-seeding one before the first start works; table has no unique key: delete, then insert) |
| "WMI is not accessable … repair?" | Wine's wbemprox lacks classes ExitLag probes | answer No |
| "Cannot modify startup … COM-error" | Wine Task Scheduler E_NOTIMPL | OK; autostart is irrelevant |
| E-mail sign-in captcha | WebView2 popup | sign in with Google/Discord: OAuth opens the host browser through the URL bridge and returns on localhost |
| `Proxy error - No packet redirection methods available` | no working driver | the shim + stub driver |
| `Cannot send ICMP-echo`, `SIO_SET_QOS failed`, `Could not set up crash handler` | Wine gaps (ICMP pinger failures seen on IPv6 only) | harmless so far |
| No tray icon on an SNI-only bar (waybar, quickshell); a small floating "systray" window instead | Wine (11) docks tray icons only via XEmbed (`_NET_SYSTEM_TRAY_S0`) | run an XEmbed→SNI bridge on the host, e.g. KDE's `xembedsniproxy`; the sandbox's X socket is enough, no D-Bus inside. The bridged icon has no D-Bus menu: right-click works only if the bar calls the SNI `ContextMenu` method when `Menu` is absent (Quickshell 0.3's `display()` doesn't) |

- `client.log` in the sandbox HOME (`state/home/client.log`) is ExitLag's **complete debug log**,
  rewritten on every start. It is far more detailed than the console and is the first place to look.
- Each sandbox has a private `/tmp` and therefore its own wineserver. Two sandboxes on the same prefix
  would run two wineservers against one registry. `launch.sh --kill` stops this prefix's sandboxes by
  pid (`sandbox_pids` in `scripts/common.sh`); `wineserver -k` from a new sandbox reaches nothing.
- Qt ships only the Schannel TLS backend. Adding the official OpenSSL backend plugin changed nothing
  observable; it is optional.

## Linux side

**Which traffic is captured** (nftables table `exitlag_redirect`, `exitlag-redirect.py --print-nft`):

- **By process:** `exitlag-run <id>` starts a game in a scope `exitlaggame-<id>-<pid>.scope` of the
  user's systemd manager, below `exitlaggame.slice`. The rules match the slice's cgroup (`socket
  cgroupv2`; children inherit it). nftables resolves the path to a cgroup **when the rules are
  loaded**, so `launch.sh` starts the slice before the unit loads them. The redirector asks the kernel
  for the cgroup of each connection's socket (sock_diag, `INET_DIAG_CGROUP_ID`, no privileges needed; the
  id is the inode of the cgroup's directory) and reads the game id from the scope's name. Private
  networks and DNS stay out: ExitLag passes them anyway.
  Steam can undo this: its `steam-launch-wrapper` (part of `%command%`, so started by `exitlag-run`) and
  its container (pressure-vessel) each move the game to `app.slice/app-steam-app<id>-<pid>.scope` when
  `STEAM_LAUNCH_WRAPPER_SCOPE` or `PRESSURE_VESSEL_SYSTEMD_SCOPE` is 1, or the wrapper gets `--scope`. The
  Steam client sets the first to 1 for every game. `exitlag-run` turns all of these off. To check a running game:
  `cat /proc/<pid>/cgroup` must name `exitlaggame.slice`.
- **By port:** the ports of the games selected with `--games`, for all of the user's programs. The
  redirector picks the first selected game whose ports match.
- **Never ExitLag's own traffic:** ExitLag runs as the same user and its relays use arbitrary ports, UDP
  included, so a game's port range could feed its relay traffic back to it. `launch.sh` runs it in
  `exitlagclient.slice`, which the rules accept first. Without that slice, UDP is not captured by port.
- The redirector runs as another user (root under `redirect.sh`, a dynamic user as a system unit),
  outside the uid match, so its direct connections are not captured again.

**TCP:** `nat output` REDIRECT. The redirected socket keeps its original source address, and
`SO_ORIGINAL_DST` on the accepted socket yields the original destination.

**UDP:** `SO_ORIGINAL_DST` does not exist for UDP, so it is diverted with TPROXY: a `route` chain in
`output` marks the datagram (0x2f74), a routing rule sends that mark to a table whose only route is
"everything is local, on lo", and in `prerouting` `tproxy` assigns it to the redirector's socket, with
its destination intact (`IP_RECVORIGDSTADDR`). From there the redirector sends packets built on a raw
socket, since sockets bound to these addresses would collide with local ones on the same port, the
game's own included, and need more privileges below port 1024:

- **relayed:** ExitLag's replies go to the game with the *server's* address as source;
- **passed**, or without ExitLag: the datagram goes to the server with the *game's* address and port as
  source, as if never diverted. The answer reaches the game directly, ICMP errors included.

`CAP_NET_RAW` covers this and TPROXY, and is the redirector's only privilege. Reverse-path filters do
not get in the way: datagrams looped over lo keep their route and skip the check.
`redirector/rules.sh` installs and removes table, rule and route. If something else deletes the routing
rule (systemd-networkd removes foreign ones when it restarts), games' UDP goes direct, unrouted.
If the kernel, nft or ip refuses any of the rules, only the TCP capture by port is installed.

- **Conversations that connection tracking has seen answered are left alone** (`ct state established`):
  servers ExitLag passed, peers that contacted the game first (hosting, peer to peer), and whatever was
  already going when the rules were loaded, since diverting it would change the address the server sees.
  They stay direct until conntrack forgets them (by default after 2 minutes of silence), even if ExitLag
  starts or changes its rules meanwhile. What ExitLag relays must never look answered, so the
  redirector's replies to the game are not tracked (`udp_replies`).
- One flow per game address and port = one endpoint for ExitLag. It is closed when sock_diag misses the
  socket in two checks 10 s apart ("A relay stays bound…" above). A new socket of the same game on that
  port keeps the endpoint; another game's closes it and announces a new one. After a restart, the redirector announces the sockets again and the shim answers with
  the endpoint it already has.
- **wg-quick**, for a tunnel that takes all traffic, installs a rule that drops packets addressed to the
  tunnel's address which do not come out of the tunnel, and that includes ours, looped over lo.
  `rules.sh` finds that rule in the nftables ruleset and leaves connections through such an interface
  alone, with a message. It looks once, when the rules are loaded.
- Datagrams go to the shim over a datagram channel (UDP on the control channel's port, frames
  described in `shim/nfapi/nfapi.c`, "UDP endpoints"). The shim sees from the calls ExitLag makes inside
  `udpSend` whether it passed the datagram, and hands it back for the redirector to send. Once
  ExitLag offloads a server, the redirector sends to it without the shim, until the server's first answer
  ends the capture of that conversation.
- Cost of the detour, local round trip in `tests/e2e` (median): 0.05 ms without capture and
  once passed, 0.4 ms through the shim under Wine and back.
- IPv4 only: a game's IPv6 traffic is not captured.

**Announcements:** each game has a made-up pid, derived from its id so that it stays the same
across redirector restarts; the shim keeps one process name per pid. One persistent control
connection to the shim (`127.0.0.1:47800`), one request at a time; the shim multiplexes up to 8 clients.
Protocol: comment block "Control channel" in `shim/nfapi/nfapi.c`.

**Game definitions:** `redirector/games.json` (checked by hand, wins on equal ids) and
`redirector/games-catalog.json` (generated from the catalog). An entry without `tcp` and `udp` can only
be captured by process: its rules proxify every port of the process or more than 2000 (by port, that would
hand all of the user's traffic to ExitLag as that game), only common ports such as 443, or only certain
hosts.

## The app catalog and its rule scripts

At sign-in ExitLag downloads its catalog of apps (thousands, most of them games; counts per build in
`docs/versions/`) and keeps one record per app: id, category (`Game`, `Launcher`, `Browser`, …),
name, search keywords, icon URL, a hash, and the app's **rule script**. The shim's `catalog` command finds the records by their layout
(`docs/versions/<version>.md`) and lists them; `redirector/gen-games.py` turns the scripts into
redirector entries (`redirector/games-catalog.json`). The records stay in memory after a sign-out.

A rule script is a sequence of blocks, evaluated top to bottom, first match wins:

```
DEFAULT { tcp_connection_routes: 2 tcp; udp_connection_routes: 2 udp; semi_auto_fs: true; }
DEFINE  { game: a.exe, b*.exe; launcher: l.exe; }   # process-name lists, used as $game, $launcher
PASS    { file: $game; remote_port: 53, 443, 853; }
PROXIFY TCP { file: $game; remote_port: 21350-21400; }
[launcher]                                          # the following rules are an optional part
PROXIFY TCP VIA 1 TCP { file: $game; domain_name: *.login.example.com; remote_port: 80, 21200-21300; }
```

- Actions: `PASS`, `PROXIFY` (with `TCP`/`UDP`, none = both; `VIA n TCP|UDP` picks the relay
  transport), `DROP`, `LOGCONNECTION` (with `duration`).
- Fields: `file` (a `DEFINE` list or names), `remote_port` (ports and ranges; a few scripts use
  `except`), `domain_name` (wildcards; ExitLag resolves them, logged as `DNS redirection rule`),
  `remote_ip` (CIDR), `remote_dc`.
- Process names are basenames, `\ ` escapes a space, `*` is a wildcard. `DEFINE` names besides
  `game`: `launcher`, `browser`, `anticheat`, `client`, `lobby`, …
- A `[label]` line starts an optional part, switched by a UI toggle (e.g. `[launcher]`: "Redirect
  login"). `gen-games.py` includes its ports and names those only it proxifies in the entry's `note`.
- Most games proxify every port of the process (`PROXIFY UDP { file: $game; }`): those cannot be
  captured by port, only by process (see "Linux side").

## Other observations

- Command-line flags (boost::program_options): `--skip-update`, `--logging`, `--log-to-console`,
  `--minimized`, `--diagnostics`, `--enable-ping-monitoring`, `--debug-report`, `--no-nlm`,
  `--debug-rt-opt`, `--debug-overlay`, `--verify-proxy-rule`, `--print-memory-usage`,
  `--dont-ignore-19216800`. `launch.sh` passes the first three.
- ExitLag fingerprints its environment: WMI queries for antivirus, firewall, hotfixes and disk
  serials; strings name `vmware`, `virtualbox`, `Hyper-V` (VM detection or telemetry, purpose
  unknown).
- `storage.db` (SQLite, `AppData/Local/ExitLag/`) holds user settings only: per-app route choices
  (`tcp_bridges`, `prefer_local_bridges`, …) and UI state. App definitions come from the server.
