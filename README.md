# exitlag-linux

> **READ THE [DISCLAIMER](#disclaimer)** before using this launcher.

Run the [ExitLag](https://www.exitlag.com) Windows client on Linux and route your games'
connections through it, as you would on Windows.

**Status:** working with ExitLag 5.25.0 and Path of Exile 2 (Steam/Proton), tested in play. About
290 more games that connect over TCP come pre-configured from ExitLag's catalog, untested one by one
([Configure a game](#configure-a-game)); games that play over UDP are not supported yet.

## Contents

- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Install](#install)
- [Using it](#using-it)
- [Configure a game](#configure-a-game)
- [Build from source](#build-from-source)
- [NixOS and the Nix flake](#nixos-and-the-nix-flake)
- [Troubleshooting](#troubleshooting)
- [Uninstall](#uninstall)
- [Privacy and security](#privacy-and-security)
- [For developers](#for-developers)
- [License](#license)
- [Disclaimer](#disclaimer)

## How it works

![How exitlag-linux routes a game connection through ExitLag](docs/how-it-works.svg)

1. Your game connects to its server as usual.
2. An nftables rule redirects **your user's** connections to that game's ports to the
   **redirector**, a small Linux program.
3. The redirector tells the **shim** about the connection: "the game is connecting to this
   server". On Windows, ExitLag learns this from its network driver; under Wine, the shim takes the
   driver's place.
4. ExitLag decides, as on Windows, to relay the connection, and the redirector passes the game's
   data through ExitLag.
5. ExitLag sends it through its relay servers to the game server.

If ExitLag does not relay a connection (the game is not enabled in ExitLag, or ExitLag is not
running), the redirector connects straight to the server, so the game keeps working.

ExitLag itself runs under Wine inside a sandbox that cannot see your home directory. Technical
details: [`docs/internals.md`](docs/internals.md).

## Requirements

- Linux on x86_64, with an X11 display (Xorg, or XWayland on a Wayland desktop: KDE, GNOME,
  Hyprland, … all provide it).
- An ExitLag account, and its Windows installer (`SetupExitLag-<version>-x64.exe`), downloaded from
  your account on exitlag.com. This release supports **5.25.0**; each release supports one ExitLag
  version ([Updating](#using-it)).
- These packages (exact commands per distribution below):

  | Package | Why |
  |---|---|
  | Wine **11 or newer**, with 32-bit support | runs ExitLag (its installer is 32-bit) |
  | bubblewrap | the sandbox around ExitLag |
  | nftables | the rule that redirects the game's connections |
  | python3 | the redirector |
  | sudo | installing the rule (once, see step 4 of [Install](#install)) |
  | MinGW-w64 | only when building the shim yourself ([Build from source](#build-from-source)) |

- systemd and polkit (present on nearly every desktop distribution) let the redirector start
  without a password.

## Install

### 1. Install the dependencies

<details open>
<summary><b>Arch Linux, CachyOS, EndeavourOS, Manjaro</b></summary>

```sh
sudo pacman -S --needed wine bubblewrap nftables python mingw-w64-gcc
```

</details>

<details>
<summary><b>Fedora, Nobara</b></summary>

```sh
sudo dnf install wine bubblewrap nftables python3 mingw64-gcc
```

</details>

<details>
<summary><b>Ubuntu, Linux Mint, Pop!_OS</b></summary>

Ubuntu's own Wine is usually older than 11, so install Wine from WineHQ
([their instructions](https://gitlab.winehq.org/wine/wine/-/wikis/Debian-Ubuntu)):

```sh
sudo dpkg --add-architecture i386
sudo mkdir -pm755 /etc/apt/keyrings
sudo wget -O /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key
codename=$(. /etc/os-release && echo "${UBUNTU_CODENAME:-$VERSION_CODENAME}")
sudo wget -NP /etc/apt/sources.list.d/ "https://dl.winehq.org/wine-builds/ubuntu/dists/$codename/winehq-$codename.sources"
sudo apt update
sudo apt install --install-recommends winehq-stable
sudo apt install bubblewrap nftables python3 gcc-mingw-w64-x86-64
```

</details>

<details>
<summary><b>Debian</b></summary>

Same as Ubuntu, with Debian's WineHQ repository:

```sh
sudo dpkg --add-architecture i386
sudo mkdir -pm755 /etc/apt/keyrings
sudo wget -O /etc/apt/keyrings/winehq-archive.key https://dl.winehq.org/wine-builds/winehq.key
codename=$(. /etc/os-release && echo "$VERSION_CODENAME")
sudo wget -NP /etc/apt/sources.list.d/ "https://dl.winehq.org/wine-builds/debian/dists/$codename/winehq-$codename.sources"
sudo apt update
sudo apt install --install-recommends winehq-stable
sudo apt install bubblewrap nftables python3 gcc-mingw-w64-x86-64
```

</details>

<details>
<summary><b>NixOS, or any distribution with Nix</b></summary>

Nothing to install: when `nix` is available, the scripts fetch pinned, tested versions of Wine and
the other tools themselves. On NixOS, also see [NixOS and the Nix flake](#nixos-and-the-nix-flake)
for step 4.

</details>

<details>
<summary><b>Other distributions</b></summary>

Install the packages from [Requirements](#requirements) with your package manager. Untested so
far: immutable systems such as SteamOS or Fedora Silverblue, where step 4 cannot write to
`/usr/local`.

</details>

Check the Wine version: `wine --version` should print `wine-11` or newer.

### 2. Get exitlag-linux

**Either** download the latest release, which includes the shim already built (no MinGW needed):

```sh
# from https://github.com/femoral/exitlag-linux/releases/latest
tar -xzf exitlag-linux-<version>.tar.gz
cd exitlag-linux-<version>
```

**or** clone the repository; `install.sh` then builds the shim from source (needs MinGW-w64, see
[Build from source](#build-from-source)):

```sh
git clone https://github.com/femoral/exitlag-linux
cd exitlag-linux
```

### 3. Install ExitLag

```sh
./install.sh ~/Downloads/SetupExitLag-5.25.0-x64.exe
```

This creates a private Wine prefix in `state/`, runs ExitLag's installer there without network
access, and puts the shim in place. During the install:

- "It was not possible to install the NDIS driver": click **OK**. That driver is what the shim
  replaces.
- At the end, ExitLag starts and may ask "WMI is not accessible … repair?": click **No**.
  `install.sh` closes it again by itself.

It ends with `install OK`.

### 4. Let the redirector start without a password (recommended)

```sh
sudo redirector/system-install.sh
```

This installs a system service that `./launch.sh` starts together with ExitLag and stops when
ExitLag exits; a polkit rule allows only you to do that, without a password. If you skip this
step, `./launch.sh` asks for your sudo password each time instead. On NixOS, use the module
instead: [NixOS and the Nix flake](#nixos-and-the-nix-flake).

### 5. First start

```sh
./launch.sh
```

1. "WMI is not accessible … repair?" → **No**. "Cannot modify startup" → **OK**. Both come from
   Wine's limits and are harmless.
2. Sign in with **Google** or **Discord**; they open in your normal browser. (The e-mail form's
   captcha does not work under Wine.)
3. In ExitLag, select your game (e.g. Path of Exile 2) and enable it, as on Windows.

Done. From now on, [Using it](#using-it) is all you need.

## Using it

1. Start ExitLag with `./launch.sh` (it starts the redirector as well).
2. Start your game as usual, e.g. from Steam.
3. When you are done, quit ExitLag from its tray icon (right-click → Exit), press Ctrl-C in its
   terminal, or run `./launch.sh --kill`. The redirector stops with it, and its rule is removed.

**Is it working?** Each connection the redirector handles is logged as `via exitlag` (relayed) or
`via direct` (ExitLag passed it, or isn't running):

```sh
journalctl -fu exitlag-redirect -o cat     # with the system service from step 4
```

The same lines appear in `./launch.sh`'s terminal, prefixed `redirect:`, if your user may read the
system journal (on Debian/Ubuntu: member of the `adm` or `systemd-journal` group), and always
without the system service. More evidence:

```sh
sudo nft list table ip exitlag_redirect               # the rule; its counter grows per connection
grep -E '\] -> (proxify|pass)' state/home/client.log  # ExitLag's decision for each connection
```

**Options:** `./launch.sh --help` lists them: `--no-redirect` (ExitLag only), `--software` (if the
window renders black), `--kill`, `-- winecfg` (run something else in the prefix), and more.

**Tray icon:** Wine shows tray icons the old X11 way (XEmbed). KDE Plasma and Xfce display them as
they are; GNOME needs the "AppIndicator and KStatusNotifierItem Support" extension; bars that only
speak StatusNotifierItem (waybar, quickshell, …) need a bridge such as KDE's `xembedsniproxy` or
`snixembed`. Without a tray, Wine shows a small floating window instead.

**Updating exitlag-linux:** download the new release (or `git pull`), then run step 4 again so
the system service gets the new redirector, with your `--games` if you chose others than `poe2`
(it does not remember them). ExitLag's own updater is turned off.

**Updating ExitLag:** each exitlag-linux release supports one ExitLag version, because the shim
must carry that version's driver numbers:

| exitlag-linux | ExitLag |
|---|---|
| v0.2.0 | 5.25.0 |
| v0.1.0 | 5.24.0 |

Update exitlag-linux first, then run `./install.sh` with the new installer (step 3). A newer
ExitLag than the latest release supports needs a new release first
([`docs/upgrading.md`](docs/upgrading.md)). From 5.24 to 5.25: sign in again afterwards, 5.25 does
not keep the 5.24 session.

## Configure a game

The redirector needs to know, for each game, **which connections are the game's** (the server
ports) and **which process name ExitLag expects** for it. These come from ExitLag's own rules for
the game. About 290 games are configured already:

- [`redirector/games.json`](redirector/games.json): checked by hand and tested in play.

  | Id | Game | TCP ports |
  |---|---|---|
  | `poe2` | Path of Exile 2 | 13000–13400, 21200–21400 |
  | `mabinogi` | Mabinogi | 8000–9000 except 8080, 8443, 8888; 11000–11100 |

- [`redirector/games-catalog.json`](redirector/games-catalog.json): generated from ExitLag's game
  catalog, for every game whose rules name specific TCP ports. Untested one by one; please report
  what works.

Find a game's id by part of its name:

```sh
python3 -I redirector/exitlag-redirect.py --list "lost ark"
```

Games that are missing could not be generated: about 1100 let ExitLag relay *all* of the game's
TCP connections, which this launcher cannot single out yet (it selects connections by port, for
all of your programs), and about 800 play over UDP only.

### Choose the games

`poe2` is the default. To route other or several games, give their ids:

```sh
EXITLAG_GAMES=poe2,mygame ./launch.sh                    # without the system service
sudo redirector/system-install.sh --games poe2,mygame    # with it (run again to change)
```

On NixOS: `services.exitlag-redirect.games = [ "poe2" "mygame" ];`. In every case, also enable
the game inside ExitLag.

### Add a game

Add an entry to `redirector/games.json`, or keep your own entries in a separate file (same format)
and pass it with `EXITLAG_GAMES_FILE=/path/to/my-games.json` or
`sudo redirector/system-install.sh --games-file /path/to/my-games.json`:

```json
{
  "mygame": {
    "name": "My Game",
    "exe": "C:\\Program Files\\My Game\\MyGame.exe",
    "tcp": "7000-7100, 9000",
    "dest": "203.0.113.0/24"
  }
}
```

| Field | Meaning |
|---|---|
| `name` | Display name, for you. |
| `exe` | The game's process as ExitLag knows it. Only the file name matters (`MyGame.exe`), and it must be one ExitLag lists for that game. |
| `tcp` | The server ports ExitLag relays for the game. Connections from your user to these ports are captured. |
| `dest` | Optional: only capture connections to this IPv4 range. |
| `app`, `note` | Optional, for you: ExitLag's app id, and what of the game is not routed (in generated entries). |

Both `exe` and `tcp` come from ExitLag's own rules for the game, which are not shown in its
interface. With ExitLag running, `python3 -I scripts/shimctl.py catalog` lists every game's rules,
and `redirector/gen-games.py` turns them into entries
([`docs/internals.md`](docs/internals.md), "The app catalog"). If you check a game in play, please
contribute its entry so others can use it.

Limits:
- **TCP only.** Games that play over UDP (most shooters) cannot be routed yet. Entries in
  `games-catalog.json` whose `note` says so have their TCP part routed only.
- **Matching is by port.** Other programs of yours that connect to the same ports are routed too,
  and two selected games must not share ports.

## Build from source

Everything in a release can be built from this repository; this section does not use any release
file. The only compiled part is the **shim**: three small Windows binaries, cross-compiled with
MinGW-w64.

1. Install the dependencies for your distribution ([Install, step 1](#1-install-the-dependencies)),
   including the MinGW-w64 package listed there.
2. Clone and build:

   ```sh
   git clone https://github.com/femoral/exitlag-linux
   cd exitlag-linux
   shim/build.sh
   ```

   This writes `shim/build/nfapi.dll`, `nfextlag.sys` and `standin.exe`. It needs neither ExitLag
   nor network access.
3. Continue with [Install, step 3](#3-install-exitlag). `install.sh` uses the binaries you just
   built (and would build them itself if `shim/build/` were empty).

To replace the shim in an existing install (after changing it, or after `git pull`):
`shim/build.sh && shim/apply.sh`, then restart ExitLag.

**Toolchain:** the scripts use your distribution's tools, or the pinned nixpkgs when `nix` is
installed. `EXITLAG_DEPS=host` or `EXITLAG_DEPS=nix` forces one.

**Reproducible:** the same toolchain gives byte-identical files. Releases are built by CI with
Ubuntu's MinGW-w64 and list their checksums in `shim/build/SHA256SUMS`.

## NixOS and the Nix flake

The flake provides a NixOS module that does what `redirector/system-install.sh` does
([Install, step 4](#4-let-the-redirector-start-without-a-password-recommended)), declaratively.

1. Add the input to your system flake:

   ```nix
   inputs.exitlag-linux.url = "github:femoral/exitlag-linux";
   ```

2. Import the module and enable it, e.g. in your `configuration.nix` (with `inputs` passed in
   through `specialArgs`):

   ```nix
   imports = [ inputs.exitlag-linux.nixosModules.default ];

   services.exitlag-redirect = {
     enable = true;
     user = "alice";              # your user name: whose connections are routed, who may start it
     games = [ "poe2" ];          # optional, the default
     # extraGames.mygame = {      # optional, your own game entries (see Configure a game)
     #   exe = ''C:\Program Files\My Game\MyGame.exe'';
     #   tcp = "7000-7100";
     # };
   };
   ```

3. Rebuild: `sudo nixos-rebuild switch --flake .#<your host>`.
4. Follow [Install](#install) steps 2, 3 and 5 (skip step 1: with Nix the scripts bring their own
   Wine; skip step 4: the module replaces it).

| Option | Default | Meaning |
|---|---|---|
| `enable` | `false` | Install the `exitlag-redirect` service and its polkit rule. |
| `user` | (required) | Your user name. |
| `games` | `[ "poe2" ]` | Game ids to route ([Configure a game](#configure-a-game)). |
| `extraGames` | `{ }` | More game definitions: `name`, `exe`, `tcp`, `dest`, as in `games.json`. |

The service does not start at boot; `./launch.sh` starts and stops it with ExitLag.

## Troubleshooting

| Problem | Fix |
|---|---|
| `wine: command not found`, or a warning that Wine is older than 11 | Install Wine 11 or newer ([Install, step 1](#1-install-the-dependencies)). |
| The install waits at "It was not possible to install the NDIS driver" | Click **OK**; it is expected. |
| Black or garbled ExitLag window | `./launch.sh --software` |
| "ExitLag is already running in this prefix" | `./launch.sh --kill` |
| Asked for the sudo password at every start | Run [Install, step 4](#4-let-the-redirector-start-without-a-password-recommended). |
| Connections show `via direct` | Enable the game in ExitLag, and make sure you are signed in. |
| ExitLag stops at start with "Wrong DLL present", or `client.log` says `Nfsdk bad driver version` | Your ExitLag version and the exitlag-linux release do not match ([Updating ExitLag](#using-it)): update exitlag-linux, or install the ExitLag version it supports. |
| No connections show up at all | The game uses other ports than its `tcp` entry, or UDP (not supported), or it is not in `EXITLAG_GAMES`. |
| Sign-in with e-mail fails at the captcha | Use Google or Discord. |
| No tray icon | See **Tray icon** in [Using it](#using-it). |
| Anything else | `state/home/client.log` is ExitLag's full debug log, `state/logs/` has each session's console. When you report a problem, remove your e-mail address and IP addresses from them first. |

Please report problems with this launcher [here](https://github.com/femoral/exitlag-linux/issues),
**not** to ExitLag ([Disclaimer](#disclaimer)).

## Uninstall

```sh
./launch.sh --kill                              # if ExitLag is running
sudo redirector/system-install.sh --uninstall   # the system service and polkit rule
```

Then delete the `exitlag-linux` directory. Its `state/` holds the Wine prefix with ExitLag and your
session. On NixOS, remove the module from your configuration instead of the second command.

## Privacy and security

- ExitLag runs in a bubblewrap sandbox. It sees the system's software read-only, a few `/etc`
  files, the X display, the GPU, and its own home directory `state/home`. Your real home directory,
  SSH keys and `/run` are hidden. It uses your network connection, which it needs.
- Links ExitLag opens (sign-in) go to your normal browser; only `http(s)` links are passed on.
- Root is used for one thing: adding and removing the nftables rule. The redirector itself runs as
  an unprivileged system user (system service) or under sudo (without it). The system service runs
  a root-owned copy in `/usr/local/lib/exitlag-linux`, never files from your checkout.
- While ExitLag runs, the shim listens on `127.0.0.1:47800`; local programs can talk to it.
- `state/` contains your ExitLag session and logs with your e-mail address. Do not share it
  unredacted.

## For developers

| Path | What |
|---|---|
| `install.sh`, `launch.sh` | install ExitLag into the prefix; run it together with the redirector |
| `redirector/` | the redirector, `games.json` (by hand), `games-catalog.json` + `gen-games.py` (generated from ExitLag's catalog), `system-install.sh`, `redirect.sh` (sudo fallback), `selftest.py` |
| `shim/` | the shim's sources, `build.sh`, `apply.sh` |
| `scripts/` | the sandbox (`common.sh`), `headless.sh` (ExitLag on a virtual display), debugging and reverse-engineering tools |
| `nix/`, `flake.nix` | the NixOS module and its VM test |
| `tests/distro/` | container tests for other distributions |
| `docs/` | how ExitLag works under Wine, notes per ExitLag version, upgrade steps, reverse-engineering notes; the diagram (`how-it-works.excalidraw`, editable on excalidraw.com, exported to SVG with embedded fonts) |
| `state/`, `vendor/` | your prefix, logs and ExitLag's installer; local only, never committed |

Tests:

| Command | Checks |
|---|---|
| `tests/distro/run.sh build` | the shim builds on Arch, Debian and Fedora and needs no MinGW runtime DLLs |
| `tests/distro/run.sh system-install` | the system service on Fedora and Debian: passwordless start, redirect, cleanup |
| `tests/distro/run.sh fresh-install <installer.exe>` | a fresh install with Arch's Wine, up to ExitLag accepting the shim |
| the VM test in [`nix/vm-test.nix`](nix/vm-test.nix) | the NixOS module |
| `python3 -I redirector/selftest.py` | with ExitLag running and signed in: one connection relayed end to end |

New ExitLag versions: [`docs/upgrading.md`](docs/upgrading.md). Orientation for coding agents:
[`AGENTS.md`](AGENTS.md).

## License

[MIT](LICENSE). This covers this repository's own code and documentation only. ExitLag is
proprietary software of its owners; none of it is included here.

## Disclaimer

- **No affiliation.** exitlag-linux is an independent, unofficial project. It is not affiliated
  with, endorsed by, or supported by ExitLag or its team. "ExitLag" is a trademark of its owner,
  used here only to say what this launcher runs.
- **ExitLag does not support Linux.** Their support team cannot help with anything that comes from
  running ExitLag this way. **If you use this launcher, do not open support tickets or ask in
  ExitLag's channels about it**: they will not be able to help you. Report problems with this
  launcher [in this repository](https://github.com/femoral/exitlag-linux/issues) instead.
- **Read ExitLag's Terms of Service** (on [exitlag.com](https://www.exitlag.com)) before using
  this launcher, and make sure your use complies with them. The same applies to the terms of the
  games you play.
- **Use at your own risk.** The software is provided as is, without warranty of any kind (see the
  [license](LICENSE)). You are responsible for how you use it, including any consequences for your
  ExitLag or game accounts.
- This repository contains no ExitLag software. You download and install ExitLag yourself, from
  your own account.
