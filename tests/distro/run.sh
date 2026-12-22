#!/usr/bin/env bash
# Distribution tests in containers (podman or docker), on a copy of the working tree.
#
#   tests/distro/run.sh build [image...]          build the shim with each distro's MinGW-w64;
#                                                 print every output's DLL imports
#   tests/distro/run.sh system-install [os...]    redirector/system-install.sh under a booted
#                                                 systemd (fedora, debian): polkit start as the
#                                                 user, TCP and UDP capture by port and by process
#                                                 (exitlag-run), no capture of other users,
#                                                 cleanup on stop and uninstall
#   tests/distro/run.sh fresh-install <installer.exe>
#                                                 Arch + its Wine on a virtual display: install.sh,
#                                                 shim build + apply, first start (no account needed)
#
# Nothing touches state/ or vendor/: each test works in its own container.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
root=$(cd "$here/../.." && pwd)
engine=${CONTAINER_ENGINE:-$(command -v podman || command -v docker)} || { echo "need podman or docker" >&2; exit 1; }

src=$(mktemp -d)
chmod 755 "$src"  # readable by the unprivileged user inside the containers
trap 'rm -rf "$src"' EXIT
( cd "$root" && { git ls-files; git ls-files --others --exclude-standard; } | sort -u |
    while read -r f; do [[ -e $f ]] && echo "$f"; done | tar -cf - -T - ) | tar -xf - -C "$src"

declare -A install=(
  [docker.io/library/archlinux:latest]="pacman -Sy --noconfirm mingw-w64-gcc python"
  [docker.io/library/debian:stable]="apt-get update && apt-get install -y gcc-mingw-w64-x86-64 binutils-mingw-w64-x86-64 python3"
  [registry.fedoraproject.org/fedora:latest]="dnf install -y mingw64-gcc python3"
)

case ${1:-} in
  build)
    shift
    (($#)) || set -- "${!install[@]}"
    for img; do
      echo "== $img"
      "$engine" run --rm -v "$src":/src:ro -v "$here/build.sh":/test.sh:ro "$img" \
        bash -c "${install[$img]} >/tmp/install.log 2>&1 || { tail -20 /tmp/install.log; exit 1; }; /test.sh"
    done ;;
  system-install)
    shift
    (($#)) || set -- fedora debian
    for os; do
      echo "== $os"
      "$engine" build -q -t "exitlag-test-$os" -f "$here/Containerfile.$os" "$here" >/dev/null
      name=exitlag-test-$os-$$
      "$engine" run -d --name "$name" --systemd=always --cap-add NET_ADMIN --cap-add NET_RAW --cap-add SYS_ADMIN \
        -v "$src":/src:ro -v "$here/system-install.sh":/test.sh:ro "exitlag-test-$os" >/dev/null
      "$engine" exec "$name" /test.sh || rc=$?
      "$engine" rm -f "$name" >/dev/null
      ((${rc:-0} == 0)) || exit "$rc"
    done ;;
  fresh-install)
    [[ -f ${2:-} ]] || { echo "usage: $0 fresh-install <SetupExitLag-*.exe>" >&2; exit 1; }
    "$engine" build -q -t exitlag-test-arch-wine -f "$here/Containerfile.arch-wine" "$here" >/dev/null
    out=$(mktemp -d /tmp/exitlag-fresh-install.XXXXXX)
    chmod 777 "$out"
    # bubblewrap inside the container needs user namespaces (no seccomp filter) and an unmasked /proc
    "$engine" run --rm --security-opt seccomp=unconfined --security-opt label=disable --security-opt unmask=ALL \
      --user tester -v "$src":/src:ro -v "$(realpath "$2")":/installer.exe:ro -v "$out":/out \
      -v "$here/fresh-install.sh":/test.sh:ro exitlag-test-arch-wine bash /test.sh || rc=$?
    if ((${rc:-0})) && compgen -G "$out/*.png" >/dev/null; then echo "screenshots: $out"; else rm -rf "$out"; fi
    exit "${rc:-0}" ;;
  *) sed -n '2,14p' "$0"; exit 1 ;;
esac
