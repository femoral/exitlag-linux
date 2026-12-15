# How ExitLag works, and how this project feeds it

Version-independent behaviour. Addresses, sizes and data for a specific build live in
`docs/versions/<version>.md`; when one of those contradicts this file, the build changed and this
file needs updating.

## Components

| Binary | Role |
|---|---|
| `ExitLag.exe` | Qt 6 Quick GUI **and** the capture layer: the only module importing `nfapi.dll` / `ndisapi.dll`. Decides per connection whether to proxify it. |
| `libexitlag.dll` | Relay engine (boost.asio, OpenSSL, Winsock). No driver access. Exports full MSVC C++ symbols (`BridgePool`, `FinalServer`, `API::set_multibridge_routes`, …). |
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
   `[TCP] local -> remote [process (pid) / app|<no-app>] -> proxify|pass`.

The app's ports therefore decide what the redirector should capture; `docs/versions/` records them
per build, and the game's `tcp` (`redirector/games.json`, `games-catalog.json`) has to cover them.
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
- **Known issue:** when the far side sends its last data together with FIN, ExitLag sometimes
  closes the local socket before writing the last chunk (no RST; the bridge delivered everything).
  Long-lived game connections are unaffected. Data on open connections is delivered without delay.

## Running under Wine

Sandbox, display and URL bridge are described at the top of `scripts/common.sh`.

| Symptom | Cause | Handling |
|---|---|---|
| "An Error has ocurred while loading imports. Wrong DLL present." and no `client.log` (5.25 on) | Themida's unpacker resolves every import by name and stops at one Wine does not export: `iphlpapi` `GetOwnerModuleFrom{Tcp,Udp,Tcp6,Udp6}Entry`, `InitializeIpInterfaceEntry`, `SetIpInterfaceEntry`, `{Get,Set,Free}InterfaceDnsSettings`, `ResolveIpNetEntry2`; `powrprof` `PowerWriteDCValueIndex`, `PowerWriteFriendlyName`, `PowerDuplicateScheme` (Wine's loader just stubs these for an unpacked exe) | the shim (loaded first: the exe's stub import table names `nfapi.dll`) adds them to those DLLs' export tables in its DllMain, as stubs failing with `ERROR_NOT_SUPPORTED` (`fix_exports`). A function Wine does have is left alone. A new one: compare Wine's exports with the last unpacked build's imports (5.24), or ExitLag's later imports, and add it to the shim's table |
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

- nftables `nat output` **REDIRECT** of the user's uid and the app's ports to the redirector.
  For locally originated connections the redirected socket keeps its original source address, and
  `SO_ORIGINAL_DST` on the accepted socket yields the original destination.
- The redirector runs as another user (root under `redirect.sh`, a systemd dynamic user under
  `nix/module.nix`), outside the uid match, so its direct connections (ExitLag passed, or is not
  running) are not redirected again.
- **Several games:** one rule per selected game (its ports, optional destination prefix), all to the
  same listen port. The redirector picks the game by the original destination, the first match in
  the selection order, and announces the connection with that game's `exe` and its own made-up pid
  (40000, 40004, …). The shim keeps one process name per pid and lists each announced connection under
  its pid for the zombie check. Overlapping ports go to the first game. TCP only: UDP is not wired
  (neither the shim's UDP calls nor a UDP path in the redirector).
- **Game definitions:** `redirector/games.json` (checked by hand, wins on equal ids) and
  `redirector/games-catalog.json` (generated from the catalog). Capture is by port for all of the
  user's programs, so a game whose rules proxify every TCP port, or a huge range, is left out: capturing it
  would hand all of the user's traffic to ExitLag as that game. Covering those needs per-process
  capture (e.g. nftables `socket cgroupv2` with the game started in its own cgroup).
- One persistent control connection to the shim (`127.0.0.1:47800`), one request at a time; the shim
  multiplexes up to 8 clients. Protocol: comment block "Control channel" in `shim/nfapi/nfapi.c`.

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
- Many games proxify every TCP port of the process (`PROXIFY TCP { file: $game; }`) or only UDP:
  neither can be captured by port (see "Linux side").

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
