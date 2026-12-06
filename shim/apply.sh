#!/usr/bin/env bash
# Put the built shims into the Wine prefix (or take them out again).
#
#   shim/apply.sh            install shim/build/{nfapi.dll,nfextlag.sys}
#   shim/apply.sh --revert   restore ExitLag's originals from vendor/original/
#
# Originals are backed up to vendor/original/ the first time. Stop ExitLag first (./launch.sh --kill).
set -euo pipefail
source "$(dirname "$0")/../scripts/common.sh"

C=$SBX_HOME/pfx/drive_c
DLL=$C/exitlag/nfapi.dll
SYS=$C/windows/system32/drivers/nfextlag.sys
BAK=$ROOT/vendor/original
mkdir -p "$BAK"

# copy-then-rename: a running ExitLag keeps its mapped copy intact (in-place overwrite could crash it)
put() { cp -f "$1" "$2.new" && mv -f "$2.new" "$2"; }

is_shim() { grep -qa 'exitlag-linux shim' "$1" 2>/dev/null || grep -qa 'nfextlag stub' "$1" 2>/dev/null; }

if [[ ${1:-} == --revert ]]; then
  [[ -f $BAK/nfapi.dll && -f $BAK/nfextlag.sys ]] || die "no originals in vendor/original/"
  put "$BAK/nfapi.dll" "$DLL"; put "$BAK/nfextlag.sys" "$SYS"; rm -f "$C/exitlag/standin.exe"
  echo "restored originals" >&2; exit 0
fi

for f in "$DLL" "$SYS"; do
  b=$BAK/$(basename "$f")
  if [[ ! -f $b ]]; then
    is_shim "$f" && die "$f is already a shim but no original is backed up — reinstall ExitLag"
    cp -f "$f" "$b"; echo "backed up $(basename "$f") -> vendor/original/" >&2
  fi
done
put "$ROOT/shim/build/nfapi.dll" "$DLL"
put "$ROOT/shim/build/nfextlag.sys" "$SYS"
put "$ROOT/shim/build/standin.exe" "$C/exitlag/standin.exe"
echo "shims installed" >&2
if [[ -n $(sandbox_pids) ]]; then echo "restart ExitLag (./launch.sh --kill, then ./launch.sh) to load them" >&2; fi
