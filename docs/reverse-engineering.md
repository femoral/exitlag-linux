# Reverse-engineering ExitLag: what works

Ordered by cost; reach for the cheaper one first.

## 1. Read `client.log`

`state/home/client.log` is ExitLag's complete debug log (Debug level, every subsystem, rewritten on
each start). Most questions ("is it waiting?", "what did it decide?", "why did it close?") are
answered there. The console log (`state/logs/`) is a filtered subset. Redact the account e-mail
before quoting from it.

## 2. Strings → code

- `vendor/exitlag.strings` is a string dump of ExitLag.exe (regenerate per build:
  `strings -n 4 <exe>` plus `strings -n 4 -e l <exe>` for UTF-16): grep it to find the exact text, e.g. a
  log format string such as `Closing zombie connection: %1%:%2% -> %3%:%4%`.
- Packed builds (5.25 on): first `scripts/repy scripts/unpacked-exe.py <file>` (ExitLag running and
  signed in) and use that file as `<exe>` below; `vendor/exitlag.strings` then comes from it too.
- `scripts/repy scripts/xref.py <exe> "<exact string>"` lists every instruction with a RIP-relative
  operand pointing at it. That includes MSVC's `movups`/`movsd` copies of short literals into a
  `std::string`, which plain `lea` searches miss.
- `scripts/repy scripts/disasm.py <exe> <rva> [before] [after]` disassembles with strings, imports and
  exports annotated. Grep its output for `call|str|IMPORT|ret|cmp|test` to see the shape of a
  function.
- Low RVAs (< 0x50000) are incremental-link `jmp` thunks: `disasm.py <exe> <rva> 0 5` gives the
  real target.
- Vtable entries: `nf_init` logs the handler's vtable as `exe+0x…` offsets in the console log.

## 3. Look inside the running process (shim debug commands)

The shim runs inside ExitLag.exe, so it can observe ExitLag from the inside. Commands go through
`python3 -I scripts/shimctl.py …` while ExitLag runs (`scripts/headless.sh start`):

- `memscan <text>`: ASCII (case-insensitive) or UTF-16 hits in readable memory, with context. Use
  it for data that only exists at runtime (the app catalog, process names).
- `memdump <hexaddr> <len>`: raw bytes, e.g. around a `memscan` hit.
- `hook`: redirects the matcher's two call sites (find apps by name, route builder) to logging
  wrappers. They log the app count per connection, the route result, and the first time per app its
  full rule list (structure offsets in `docs/versions/<version>.md`). Requires a `k_builds` entry
  for the running build.
- `spawn <windows path>`: copies `standin.exe` to that path and starts it, giving ExitLag a real
  process with a game's path. Not needed by the current matching, kept for experiments.
- `tcp_connect` with made-up tuples tests the decision path without the redirector: ExitLag logs its
  verdict (`[TCP] … -> proxify|pass`). The remote must be a **public** address (one of the game's
  servers): private and documentation ranges pass as `<no-app>` before ExitLag looks at the app.
  Close each test with `tcp_closed <id>`. UDP likewise: `udp_created <id> <pid> <ip> <port> <path>`,
  `udp_send <id> <public ip> <port> <text>` (answers `ok pass|offload|taken …`; replies are only
  logged), `udp_closed <id>`.
- `catalog`: every app's id, category, name and rule script, one JSON line each (what
  `redirector/gen-games.py` reads). Language: `docs/internals.md`, "The app catalog".
- `memscan "DEFINE {"` finds the catalog's per-app **rule scripts** in memory (UTF-16), for every app,
  enabled or not: `DEFINE { game: <exe>, …; }` gives the process names, `PASS { remote_port: …; }` /
  `PROXIFY [TCP|UDP] { remote_port: …; }` the rules. A script does not name its app; when several
  apps share an exe, enable the one you want and confirm with `hook` + `tcp_connect`.

To add a hook: `hook_call(rva_of_call_instruction, wrapper)` in `shim/nfapi/nfapi.c` patches a
`call rel32` through a trampoline near the exe. The wrapper must mirror the callee's signature
exactly (x64 MSVC: rcx, rdx, r8, r9, then stack). MSVC `std::string`/`std::wstring`: 16-byte inline
buffer or pointer, then size, then capacity (`msvc_str`).

## 4. Drive the UI

`scripts/headless.sh start | shot | click | type | key | stop` runs ExitLag on a private virtual
display. Screenshot first, then click by window coordinates. Identical screenshots seconds apart
mean the renderer froze, not the app (`docs/internals.md`, "Running under Wine").

## Dead ends (already tried)

- Entering the sandbox's namespaces with `nsenter` (EPERM), and so attaching a host debugger to the
  running ExitLag. `winedbg` works only when started inside the same sandbox as ExitLag.
- `innoextract` cannot read Inno Setup 6.7 installers; install under Wine instead (`install.sh`).
- Reading ExitLag's memory from Linux (`/proc/<pid>/mem`): with `kernel.yama.ptrace_scope=1` only an
  ancestor of the process may, i.e. a program that itself starts `launch.sh`. The shim's `memdump`
  works from anywhere.
- The app's rules are not in `storage.db`; that only holds user settings.
