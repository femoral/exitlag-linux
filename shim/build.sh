#!/usr/bin/env bash
# Cross-build the shims with MinGW-w64. Output: shim/build/
#   nfapi.dll     NetFilter SDK API shim (exports listed in shim/nfapi/nfapi.def)
#   nfextlag.sys  do-nothing stand-in for the WFP driver, so the `nfextlag` service can start
#   standin.exe   stand-in game process (shim/standin/standin.c)
#
#   shim/build.sh               build; needs neither ExitLag nor network (with host tools)
#   shim/build.sh --update-def  first regenerate nfapi.def from the prefix's ExitLag.exe (after an
#                               ExitLag upgrade, docs/upgrading.md); needs python3 with pefile
#
# Toolchain: the pinned nixpkgs' MinGW-w64, or the host's x86_64-w64-mingw32-gcc / -windres
# (EXITLAG_DEPS, scripts/common.sh). Distribution packages: mingw-w64-gcc (Arch),
# gcc-mingw-w64-x86-64 (Debian/Ubuntu), mingw64-gcc (Fedora).
set -euo pipefail
source "$(dirname "$0")/../scripts/common.sh"

SHIM=$ROOT/shim
OUT=$SHIM/build
DEF=$SHIM/nfapi/nfapi.def
CFLAGS=(-O2 -Wall -Wextra -Wno-unused-parameter "-Wl,--no-insert-timestamp")  # reproducible output

if [[ $DEPS == nix ]]; then
  CC_PKG=$(nixpkg pkgsCross.mingwW64.buildPackages.gcc)
  BU_PKG=$(nixpkg pkgsCross.mingwW64.buildPackages.binutils)
  # nixpkgs' mingw gcc uses the mcfgthread thread model and always passes -lmcfgthread; link it
  # statically so the DLL does not need libmcfgthread-2.dll at runtime.
  MCF=$(nix build --no-link --print-out-paths "$NIXPKGS#pkgsCross.mingwW64.windows.mcfgthreads" 2>/dev/null | grep -v -- '-dev$' | tail -n1)
  CFLAGS+=(-L"$MCF/lib")
  CC=$CC_PKG/bin/x86_64-w64-mingw32-gcc
  WINDRES=$BU_PKG/bin/x86_64-w64-mingw32-windres
  export PATH=$CC_PKG/bin:$PATH  # windres runs x86_64-w64-mingw32-gcc as its preprocessor
else
  CC=$(tool x86_64-w64-mingw32-gcc -)
  WINDRES=$(tool x86_64-w64-mingw32-windres -)
fi
PY=$(tool python3 python3)

if [[ ${1:-} == --update-def ]]; then
  EXE=$SBX_HOME/pfx/drive_c/exitlag/ExitLag.exe
  [[ -f $EXE ]] || die "ExitLag.exe not found in the prefix — run ./install.sh first"
  "$ROOT/scripts/repy" "$SHIM/nfapi/gen-def.py" "$EXE" "$SHIM/nfapi/nfapi.c" "$DEF"
elif [[ -n ${1:-} ]]; then
  die "unknown option '$1' (see the header of this script)"
fi
"$PY" -I "$SHIM/nfapi/gen-def.py" --check "$DEF" "$SHIM/nfapi/nfapi.c"

mkdir -p "$OUT"

# nfapi.dll
"$WINDRES" "$SHIM/nfapi/nfapi.rc" -O coff -o "$OUT/nfapi.res.o"
"$CC" "${CFLAGS[@]}" -shared -s -static -o "$OUT/nfapi.dll" \
  "$SHIM/nfapi/nfapi.c" "$DEF" "$OUT/nfapi.res.o" -lws2_32 -liphlpapi

# nfextlag.sys
"$WINDRES" "$SHIM/nfextlag-stub/driver.rc" -O coff -o "$OUT/driver.res.o"
"$CC" "${CFLAGS[@]}" -s -nostdlib -Wl,--subsystem,native -Wl,-e,DriverEntry -Wl,--dynamicbase \
  -o "$OUT/nfextlag.sys" "$SHIM/nfextlag-stub/driver.c" "$OUT/driver.res.o" -lntoskrnl

# standin.exe
"$CC" "${CFLAGS[@]}" -s -static -mwindows -o "$OUT/standin.exe" "$SHIM/standin/standin.c"

rm -f "$OUT"/*.res.o
ls -la "$OUT"/nfapi.dll "$OUT"/nfextlag.sys "$OUT"/standin.exe
