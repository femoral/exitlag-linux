#!/usr/bin/env bash
# (Re)install or upgrade ExitLag into the sandboxed Wine prefix. Runs OFFLINE.
#
#   ./install.sh [path/to/SetupExitLag-X.Y.Z-x64.exe]   (default: newest vendor/SetupExitLag-*.exe)
#
# Expected noise: the installer fails to load its NetFilter / NDIS drivers under Wine and shows
# "It was not possible to install the NDIS driver" — click OK, the install still succeeds.
# It then starts ExitLag, which install.sh closes again. Last, the shim replaces ExitLag's driver
# files (built first if shim/build/ is empty; shim/apply.sh).
set -euo pipefail
source "$(dirname "$0")/scripts/common.sh"

inst=${1:-$(find "$ROOT/vendor" -maxdepth 1 -name 'SetupExitLag-*.exe' | sort -V | tail -n1)}
[[ -f $inst ]] || die "installer not found: '${inst}'"

resolve_deps
mkdir -p "$SBX_HOME" "$STATE/logs" "$STATE/run"
cp -f "$inst" "$SBX_HOME/setup.exe"
trap 'rm -f "$SBX_HOME/setup.exe"' EXIT

if [[ ! -f $SBX_HOME/pfx/system.reg ]]; then
  echo "exitlag-linux: creating Wine prefix" >&2
  sbx_run offline 'wineboot -i; wineserver -w'
fi

log=$STATE/logs/install-$(date +%Y%m%d-%H%M%S).log
echo "exitlag-linux: installing $(basename "$inst"), log: ${log#"$ROOT"/}" >&2
# `wine setup.exe` returns when the installer has finished. The ExitLag it starts (stuck on its WMI
# question, deaf to an end-session request), its service and a reboot helper would keep the prefix
# alive: ask them to close, then end the rest. `wineserver -k` saves the registry as it exits.
sbx_run offline "wine $IN_HOME/setup.exe /SILENT /SP- /NORESTART /NOICONS '/DIR=C:\\exitlag' '/LOG=C:\\setup.log'; wineboot --end-session --shutdown --force; wineserver -k; wineserver -w" 2>&1 | tee "$log"
grep -q 'Installation process succeeded' "$SBX_HOME/pfx/drive_c/setup.log" ||
  die "install did not report success; see state/home/pfx/drive_c/setup.log"

if [[ ! -f $ROOT/shim/build/nfapi.dll ]]; then
  echo "exitlag-linux: building the shim" >&2
  "$ROOT/shim/build.sh" ||
    die "shim build failed: install MinGW-w64 (README, Requirements), then run shim/build.sh && shim/apply.sh"
fi
"$ROOT/shim/apply.sh"
echo "exitlag-linux: install OK — start it with ./launch.sh" >&2
