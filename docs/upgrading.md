# Upgrading to a new ExitLag build

Run these steps in order whenever the installer in `vendor/` is newer than the newest
`docs/versions/*.md`, or ExitLag logs a different `Version:` line. Each step ends on its completion
criterion; the next step assumes it holds. Background for every step: `docs/internals.md`;
techniques for steps 5–6: `docs/reverse-engineering.md`.

Record findings in a new `docs/versions/<version>.md` as you go, structured like the previous one.

1. **Install.** The user places `SetupExitLag-<version>-x64.exe` in `vendor/` (it is downloaded from
   their account). Stop ExitLag (`./launch.sh --kill`). Move the old `vendor/original/` aside
   (`vendor/original-<old version>/`) so the install backs up the new build's originals. Then
   `./install.sh`: it installs, and `shim/apply.sh` backs up `C:\exitlag\nfapi.dll` and
   `windows\system32\drivers\nfextlag.sys` to `vendor/original/` before putting the current shim
   in place.
   *Done when* it reports "install OK" and `vendor/original/` holds the new originals.

2. **Compare the originals.** Compare their version resources (`scripts/repy scripts/peinfo.py
   vendor/original/<file>`) with `shim/nfapi/nfapi.rc`, `shim/nfextlag-stub/driver.rc` and
   `nf_getExtensionsVersion()` in `shim/nfapi/nfapi.c`, and update the shim to match. The shim
   then no longer works with the previous build (one build per release).
   *Done when* all three agree with the new originals.

3. **Rebuild the shim.** `shim/build.sh --update-def && shim/apply.sh`. `--update-def` regenerates
   `shim/nfapi/nfapi.def` from the new ExitLag.exe's imports; a function `nfapi.c` lacks fails the
   build. Implement it in `shim/nfapi/nfapi.c` following the SDK semantics, logged like its
   neighbours. Commit the regenerated `nfapi.def`: fresh clones build from it. A packed ExitLag.exe
   (5.25 on) hides its imports: `--update-def` says so and keeps `nfapi.def`; run `shim/build.sh`
   instead, and in step 4 "Wrong DLL present" means an import is missing (`docs/internals.md`,
   "Running under Wine"). Run `tests/e2e/run.sh` before `apply.sh`.
   *Done when* the build passes, the test ends on `ALL-PASSED` and `apply.sh` reports "shims installed".

4. **Start.** `scripts/headless.sh start`.
   *Done when* it prints "ready" and `state/home/client.log` contains `Nfsdk driver version`,
   `Nfsdk started` and `App status: running`, with no `Nfsdk bad driver version`. If it times out,
   read `client.log` from the end backwards for the first error and fix that.

5. **Relay check.** `python3 -I redirector/selftest.py`.
   *Done when* the redirector logs `via exitlag`, the response is `HTTP/1.1 200 OK`, and `client.log`
   has no `Closing zombie connection`. A `pass` means the decision path changed: walk
   `docs/internals.md` "How ExitLag decides" against the new build until the shown app is
   `Path of Exile 2` and the action is `proxify`. Then `selftest.py --udp` (Mabinogi enabled).
   *Done when* it prints `PASS`; otherwise compare the handler's UDP slots with `docs/internals.md`, "UDP".

6. **Re-map addresses.** `python3 -I scripts/shimctl.py hook` answers `err unknown ExitLag build`
   on a new build. For every row of the previous version's address table, find its anchor in the new
   exe (`scripts/xref.py`, `scripts/disasm.py`), confirm the code shape matches, and record the new
   RVA. A packed exe holds no readable code: run them on `scripts/repy scripts/unpacked-exe.py
   <file>` (saved from the running ExitLag) instead. Add a `k_builds` row (TimeDateStamp +
   SizeOfImage from `scripts/repy scripts/peinfo.py`) with the two call sites, rebuild, restart.
   *Done when* `hook` answers `ok <version>`, and after one selftest run the shim log shows the PoE2
   rule dump with no unreadable entries.

7. **Rules.** Compare the dumped rules of every game in `redirector/games.json` with the previous
   version's table. Then regenerate the catalog entries: `python3 -I scripts/shimctl.py catalog >
   state/catalog.txt` and `python3 -I redirector/gen-games.py state/catalog.txt
   redirector/games-catalog.json`. `catalog` relies on the App record layout; if it lists no apps,
   find a record next to a known game's name (`memscan`, `memdump`) and update the offsets.
   *Done when* each game's `tcp` and `udp` cover its proxify rules' ports (updated if they changed), except
   common web ports (`COMMON_PORTS` in `gen-games.py`) and protocols the game does not use; the
   regenerated `games-catalog.json` has about as many games as before, and the new version doc lists
   the rules and the catalog counts.

8. **Game.** `scripts/headless.sh stop`; the user runs `./launch.sh` and plays.
   *Done when* the user confirms several minutes of play with connections `via exitlag` and no
   disconnects. Set the new version doc's status line accordingly.

9. **Publish.** Update the version everywhere it is named: `README.md` (status line, Requirements,
   the install example, the release/ExitLag table under "Updating ExitLag" with the next release
   number), `AGENTS.md` ("Working on"), and the previous version doc's status (the last release and
   commit that support it). Then the release (Actions → release, `version` as in the README table,
   `dry_run` off) with a note in the release text naming the supported ExitLag version.
   *Done when* the release lists its tarball and the README table matches it.
