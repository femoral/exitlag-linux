# exitlag-linux

Runs the ExitLag Windows client under Wine and routes games (Path of Exile 2 is the reference)
through its relays.
ExitLag's NetFilter SDK driver is replaced by our **shim** (`nfapi.dll` in the Wine prefix), which a
Linux **redirector** feeds with the game's connections. Working on ExitLag 5.25.0 (Themida-packed);
the shim follows the newest build only (one per release). User-facing setup: `README.md`.

## Vocabulary

- **shim**: `shim/nfapi/nfapi.c`, ExitLag's driver API. Control channel on `127.0.0.1:47800`.
- **redirector**: `redirector/`: capture (nftables, `rules.sh`) → **announce** → through ExitLag, or
  direct. TCP: REDIRECT, spliced through ExitLag's local proxy. UDP: TPROXY, datagrams to the shim's
  **datagram channel** and back. Started and stopped by `launch.sh`: the `exitlag-redirect` system unit
  when installed (`redirector/system-install.sh`, or `nix/module.nix` on NixOS), else
  `redirector/redirect.sh` via sudo.
- **deps**: where Wine, bash, nft, python3, MinGW come from: the pinned nixpkgs, or the host's
  packages (`EXITLAG_DEPS=nix|host`; default nix when installed). `scripts/common.sh`: `tool`,
  `resolve_deps`. Both must keep working.
- **capture by process / by port**: `exitlag-run <game>` puts a game in a cgroup below
  `exitlaggame.slice`, whose traffic is taken; or the ports of the games in `--games`, for all of the
  user's programs. ExitLag itself runs in `exitlagclient.slice`, never captured.
- **game**: an entry in `redirector/games.json` (checked by hand) or `redirector/games-catalog.json`
  (generated): process path reported to ExitLag, and TCP/UDP ports if it can be captured by port.
- **catalog**: ExitLag's app list with each app's rule script, downloaded at sign-in. The shim's
  `catalog` command lists it; `redirector/gen-games.py` turns it into `games-catalog.json`.
- **announce**: `tcp_connect` / `tcp_connected` / `tcp_closed`, `udp_created` / `udp_closed` to the
  shim, i.e. what the real driver would report.
- **offload**: ExitLag passed a UDP server for good: the redirector sends to it without the shim, and
  once the server has answered, the game talks to it without us.
- **proxify / pass**: ExitLag's per-connection verdict, logged as `[TCP] … -> proxify|pass` in
  `state/home/client.log` (its full debug log).
- **zombie check**: ExitLag closing relays whose original connection it cannot see; the shim lists
  announced connections for it.
- **build**: one ExitLag release, identified by ExitLag.exe's TimeDateStamp + SizeOfImage.
  Addresses, offsets, sizes and rule data are per build.
- **prefix**: `state/home/pfx`. One ExitLag per prefix at a time.

## Working rules

- A running `./launch.sh` session or redirector belongs to the user while they play. Before
  starting, stopping or reinstalling anything, confirm no session runs
  (`bash -c 'source scripts/common.sh; sandbox_pids'` prints nothing) or ask. Test with
  `scripts/headless.sh`, which refuses to start next to a session.
- Install shim changes with `shim/apply.sh` (atomic rename, safe while ExitLag runs; takes effect on
  restart). The shim's export list is `shim/nfapi/nfapi.def`, committed so fresh clones build without
  ExitLag; `shim/build.sh --update-def` regenerates it from the prefix's ExitLag.exe.
- Knowledge that holds across builds goes in `docs/internals.md`; anything with an address, offset,
  size or app rule goes in `docs/versions/<version>.md`. Each fact lives in one place.
- The repo is headed for publication. It holds our own code and docs only: `vendor/` (ExitLag's
  binaries) and `state/` (the user's account, `client.log` with their e-mail, `storage.db`) stay
  local and ignored.
- Nothing about the user's machine or person goes into the repo: no absolute paths outside it, user
  or host names, e-mail addresses, their IP or the servers/region they play on, VPN or other setup.
  Example addresses come from the documentation ranges (192.0.2.0/24, 198.51.100.0/24,
  203.0.113.0/24). Quote logs with e-mail and IP addresses redacted.
- Project Python runs as `python3 -I`; `scripts/repy` provides `pefile` + `capstone` for the PE tools.

## Verify a change

1. `shim/build.sh && tests/e2e/run.sh` when the shim, the redirector or the rules changed. *Done when*
   it ends on `ALL-PASSED`. Safe next to a session of the user's; then `shim/apply.sh`.
2. `scripts/headless.sh start`, which ends on "ready".
3. `python3 -I redirector/selftest.py`. *Done when* it logs `via exitlag` with `HTTP/1.1 200 OK` and
   `state/home/client.log` has no `Closing zombie connection`. Then with `--udp` (Mabinogi enabled in
   ExitLag). *Done when* it prints `PASS`.
4. `scripts/headless.sh stop`.
5. When `nix/module.nix`, `exitlag-run` or the rules (`rules.sh`, `--print-nft`) changed: the VM test (command in
   `nix/vm-test.nix`). *Done when* the build succeeds.
6. When the deps, sandbox, build, system install or `exitlag-run` changed: `tests/distro/run.sh build`,
   `system-install`, and `fresh-install vendor/SetupExitLag-*.exe` (each needs podman). *Done when*
   each ends on `ALL-PASSED` or lists only system DLL imports. Also shellcheck (command in
   `.github/workflows/ci.yml`).

Behaviour in the real game only the user can confirm; ask them to play and report.

## Docs

- `docs/internals.md`: how ExitLag decides and relays, the NFSDK contract, Wine and Linux gotchas.
  Read before changing the shim or the redirector.
- `docs/versions/<version>.md`: one build's addresses (with anchor strings), structure offsets, app
  rules. Read when reverse-engineering, or when ExitLag behaves differently from `internals.md`.
- `docs/upgrading.md`: steps for a new build: a newer installer in `vendor/`, or a new `Version:`
  in `client.log`.
- `docs/reverse-engineering.md`: techniques and dead ends: `client.log`, xref/disasm, shim debug
  commands, driving the UI headless.
- `docs/how-it-works.excalidraw` → `docs/how-it-works.svg`: the README's diagram. Edit the scene on
  excalidraw.com, export SVG with "Embed scene" off and fonts embedded, replace both files.

## Direction

Next: more reports of catalog games in play (list in `docs/versions/5.25.0.md`), then publication once
ExitLag agrees.
