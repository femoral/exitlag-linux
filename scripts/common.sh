# shellcheck shell=bash
# Shared plumbing for launch.sh / install.sh and the helper scripts.
#
# Dependencies (wine, bash, nft, python3, ...) come from one of two places:
#   - nix:  nixpkgs pinned below, so Wine cannot drift under a working prefix. The default when
#           `nix` is installed.
#   - host: the distribution's packages, found on PATH. The default without `nix`.
# EXITLAG_DEPS=host|nix overrides the choice.
#
# ExitLag runs under Wine inside a bubblewrap sandbox:
#   - the sandbox HOME is state/home (bound at /home/sbx); the Wine prefix is state/home/pfx
#   - it sees the system's software read-only (/nix/store, or /usr and friends), a few /etc files
#   - the real home directory, /run, ssh keys etc. are NOT visible
#   - network is shared with the host (ExitLag needs it) unless offline mode is requested
#   - display: the host X server socket only (XWayland), plus the GPU device nodes
#   - URLs Wine wants to open (OAuth sign-in) go through a FIFO to the host's xdg-open

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
STATE=${EXITLAG_STATE:-$ROOT/state}  # prefix, account, logs; another directory = another install
SBX_HOME=$STATE/home          # bound at /home/sbx inside the sandbox
IN_HOME=/home/sbx
IN_PREFIX=$IN_HOME/pfx

# The nixpkgs revision this was tested with (Wine 11.0).
NIXPKGS=${EXITLAG_NIXPKGS:-github:NixOS/nixpkgs/2786a2a72088ecf32aea5b3ec52099e6a7cff78f}
WINE_TESTED=11

die() { echo "exitlag-linux: $*" >&2; exit 1; }

case ${EXITLAG_DEPS:-} in
  nix|host) DEPS=$EXITLAG_DEPS ;;
  '') if command -v nix >/dev/null; then DEPS=nix; else DEPS=host; fi ;;
  *) die "EXITLAG_DEPS: 'host' or 'nix', not '$EXITLAG_DEPS'" ;;
esac

nixpkg() { # nixpkg <attr> -> store path of its default output
  nix build --no-link --print-out-paths "$NIXPKGS#$1^out" | head -n1
}

# tool <command> <nixpkgs attr>: absolute path of a command from the selected dependency source.
# Host lookups include the sbin directories, which are often not on a user's PATH (nft).
tool() {
  if [[ $DEPS == nix ]]; then
    local pkg; pkg=$(nixpkg "$2") || die "could not build $2 from nixpkgs"
    echo "$pkg/bin/$1"
  else
    PATH=$PATH:/usr/local/sbin:/usr/sbin:/sbin command -v "$1" ||
      die "'$1' not found: install it with your package manager (README, Requirements)"
  fi
}

# ExitLag and the games run in cgroups of their own (slices of the systemd user manager): the capture
# leaves the first alone and takes the second (exitlag-run). Both slices must exist before the rules
# are loaded. Without a user manager: no capture by process and none of UDP.
SCOPE=()  # command prefix that runs ExitLag in its slice
start_slices() {
  local run=(systemd-run --user --scope --quiet --collect --slice=exitlagclient.slice)
  # newer versions expand $VARIABLES in the command, unless told not to; older ones lack the option
  if "${run[@]}" --expand-environment=no -- true 2>/dev/null; then run+=(--expand-environment=no); fi
  if systemctl --user start exitlagclient.slice exitlaggame.slice 2>/dev/null &&
     "${run[@]}" -- true 2>/dev/null; then
    SCOPE=("${run[@]}" --)
  else
    # the rules take an existing slice for "ExitLag runs in it"
    systemctl --user stop exitlagclient.slice exitlaggame.slice 2>/dev/null || true
    echo "exitlag-linux: no systemd user manager: only games' TCP is routed, by port" >&2
  fi
}

# pids of the bubblewrap processes running this prefix (each sandbox binds $SBX_HOME at $IN_HOME)
sandbox_pids() { pgrep -f -- "^[^ ]*bwrap .*--bind $SBX_HOME $IN_HOME( |\$)" | tr '\n' ' '; }

# Sets SBX_BASH (bash inside the sandbox), SBX_PATH (its PATH) and SBX_SYSTEM (bwrap arguments
# exposing the system's software read-only).
resolve_deps() {
  command -v bwrap >/dev/null || die "'bwrap' not found: install bubblewrap (README, Requirements)"
  local wine
  if [[ $DEPS == nix ]]; then
    wine=$(tool wine wineWow64Packages.stable)
    SBX_BASH=$(tool bash bash)
    SBX_PATH=${wine%/*}:${SBX_BASH%/*}:$(dirname "$(tool ls coreutils)")
    SBX_SYSTEM=(--ro-bind /nix/store /nix/store --symlink "$SBX_BASH" /bin/sh)
  else
    wine=$(command -v wine) || die "'wine' not found: install Wine $WINE_TESTED or newer (README, Requirements)"
    SBX_BASH=$(command -v bash)
    SBX_PATH=${wine%/*}:/usr/local/bin:/usr/bin:/bin
    SBX_SYSTEM=(--ro-bind /usr /usr)
    local d target
    for d in /bin /sbin /lib /lib32 /lib64 /libx32; do  # merged-/usr symlinks or real directories
      if [[ -L $d ]]; then SBX_SYSTEM+=(--symlink "$(readlink "$d")" "$d")
      elif [[ -d $d ]]; then SBX_SYSTEM+=(--ro-bind "$d" "$d"); fi
    done
    target=$(readlink -f "$wine")
    for d in /opt /nix/store; do  # WineHQ's packages live in /opt; a Nix profile's in /nix/store
      [[ -d $d && ($wine == "$d"/* || $target == "$d"/*) ]] && SBX_SYSTEM+=(--ro-bind "$d" "$d")
    done
  fi
  local version
  version=$("$wine" --version 2>/dev/null) || die "'$wine --version' failed"
  if [[ $version =~ ^wine-([0-9]+) ]] && ((BASH_REMATCH[1] < WINE_TESTED)); then
    echo "exitlag-linux: warning: $version is older than the tested Wine $WINE_TESTED" >&2
  fi
}

# Writes the in-sandbox xdg-open shim and starts the host-side URL reader.
# Only http(s) URLs are forwarded to the host browser.
start_url_bridge() {
  mkdir -p "$SBX_HOME/.bin" "$STATE/run"
  URL_FIFO=$STATE/run/open-url.fifo
  rm -f "$URL_FIFO"; mkfifo -m 600 "$URL_FIFO"
  cat >"$SBX_HOME/.bin/xdg-open" <<EOF
#!$SBX_BASH
printf '%s\n' "\$1" > $IN_HOME/.run/open-url.fifo
EOF
  chmod +x "$SBX_HOME/.bin/xdg-open"
  (
    while true; do
      while IFS= read -r url; do
        if [[ $url =~ ^https?://[^[:space:]]+$ ]]; then
          echo "exitlag-linux: opening in host browser: ${url:0:120}" >&2
          xdg-open "$url" >/dev/null 2>&1 &
        else
          echo "exitlag-linux: refused to open non-http URL: ${url:0:120}" >&2
        fi
      done <"$URL_FIFO"
    done
  ) &
  URL_BRIDGE_PID=$!
}

stop_url_bridge() {
  # Ctrl-C signals the whole process group, so the reader may already be gone: never fail here
  # (set -e inside an EXIT trap would abort before the rm).
  if [[ -n ${URL_BRIDGE_PID:-} ]]; then kill "$URL_BRIDGE_PID" 2>/dev/null || true; fi
  rm -f "${URL_FIFO:-}"
}

# sbx_run <online|offline> <shell command run inside the sandbox>
sbx_run() {
  local net=$1; shift
  local display=${EXITLAG_DISPLAY:-${DISPLAY:-}}
  [[ $display =~ ^:([0-9]+) ]] || die "need an X display (DISPLAY=:N); got '${display}'"
  local xsock=/tmp/.X11-unix/X${BASH_REMATCH[1]}
  [[ -S $xsock ]] || die "X socket $xsock not found"

  local -a args=(
    --unshare-all --die-with-parent --new-session
    "${SBX_SYSTEM[@]}"
    --proc /proc --dev /dev --tmpfs /tmp
    --ro-bind "$xsock" "$xsock"
    --bind "$SBX_HOME" "$IN_HOME"
    --bind "$STATE/run" "$IN_HOME/.run"
    --clearenv
    --setenv HOME "$IN_HOME"
    --setenv USER "$(id -un)"
    --setenv WINEPREFIX "$IN_PREFIX"
    --setenv WINEDEBUG "${EXITLAG_WINEDEBUG:--all}"
    --setenv WINEDLLOVERRIDES "mscoree,mshtml="
    --setenv DISPLAY "$display"
    --setenv LANG C.UTF-8
    --setenv PATH "$IN_HOME/.bin:$SBX_PATH"
    --chdir "$IN_HOME"
  )
  [[ $net == online ]] && args+=(--share-net)

  local f
  for f in /etc/static /etc/passwd /etc/group /etc/fonts /etc/ssl /etc/pki /etc/ca-certificates \
           /etc/resolv.conf /etc/hosts /etc/nsswitch.conf /etc/localtime /etc/machine-id \
           /etc/ld.so.cache /etc/ld.so.conf /etc/ld.so.conf.d /etc/alternatives /etc/vulkan /etc/drirc; do
    [[ -e $f ]] && args+=(--ro-bind "$f" "$f")
  done
  # GPU: mesa/nvidia userspace + device nodes (Qt Quick renders via D3D11 -> wined3d -> GL/Vulkan)
  [[ -e /run/opengl-driver ]] && args+=(--ro-bind /run/opengl-driver /run/opengl-driver)
  # mesa's loader identifies /dev/dri nodes via /sys/dev/char/*; without it: "failed to create dri2 screen"
  args+=(--ro-bind /sys /sys)
  for f in /dev/dri /dev/nvidia0 /dev/nvidiactl /dev/nvidia-modeset /dev/nvidia-uvm /dev/nvidia-uvm-tools; do
    [[ -e $f ]] && args+=(--dev-bind "$f" "$f")
  done
  if [[ -n ${XAUTHORITY:-} && -f $XAUTHORITY ]]; then
    args+=(--ro-bind "$XAUTHORITY" "$IN_HOME/.Xauthority" --setenv XAUTHORITY "$IN_HOME/.Xauthority")
  fi
  local e
  for e in ${EXITLAG_EXTRA_ENV:-}; do  # e.g. EXITLAG_EXTRA_ENV="QT_QUICK_BACKEND=software"
    args+=(--setenv "${e%%=*}" "${e#*=}")
  done

  ${SCOPE[@]+"${SCOPE[@]}"} bwrap "${args[@]}" "$SBX_BASH" -c "$*"
}
