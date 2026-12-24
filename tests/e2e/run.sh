#!/usr/bin/env bash
# End-to-end test of the capture without ExitLag, root or an account: the real rules, redirector and
# shim, with fakelag.exe (under Wine) in ExitLag's place, in a private user + network namespace.
# Nothing outside it is touched; the only trace is an empty exitlaggame.slice and
# exitlagclient.slice of your user manager.
#
#   tests/e2e/run.sh        a bit over a minute; ends on ALL-PASSED
#
# Needs: unprivileged user namespaces, a systemd user manager, and the shim built (shim/build.sh).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
source "$here/../../scripts/common.sh"

[[ -f $ROOT/shim/build/nfapi.dll ]] || die "build the shim first: shim/build.sh"
if [[ $DEPS == nix ]]; then cc=$(nixpkg pkgsCross.mingwW64.buildPackages.gcc)/bin/x86_64-w64-mingw32-gcc
  mcf=$(nix build --no-link --print-out-paths "$NIXPKGS#pkgsCross.mingwW64.windows.mcfgthreads" 2>/dev/null | grep -v -- '-dev$' | tail -n1)
  cflags=(-L"$mcf/lib")
else cc=$(tool x86_64-w64-mingw32-gcc -) cflags=(); fi
nft=$(tool nft nftables) ip=$(tool ip iproute2) wine=$(tool wine wineWow64Packages.stable)

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
"$cc" -O2 -s -static "${cflags[@]}" -o "$work/fakelag.exe" "$here/fakelag.c" -lws2_32
cp "$ROOT/shim/build/nfapi.dll" "$work/"

start_slices
((${#SCOPE[@]})) || die "needs a systemd user manager"
uid=$(id -u)
export WINEPREFIX=$work/pfx WINEDLLOVERRIDES="mscoree,mshtml=" REAL_UID=$uid
unset DISPLAY WAYLAND_DISPLAY
# in a scope of the user manager, so that the test may move its "game" into the game slice
systemd-run --user --scope --quiet --collect -- timeout 170 unshare -Urn python3 -uI "$here/inner.py" \
  "$nft" "$ip" "$wine" "$ROOT" "$work" "user.slice/user-$uid.slice/user@$uid.service/exitlaggame.slice"
