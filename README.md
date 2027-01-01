# exitlag-linux

> **READ THE [DISCLAIMER](#disclaimer)** before using this launcher.

Run the [ExitLag](https://www.exitlag.com) Windows client on Linux and route your games'
connections through it, as you would on Windows.

**Status:** working with ExitLag 5.25.0 and Path of Exile 2 (Steam/Proton), tested in play. The
other games ExitLag supports (about 2690) come pre-configured from its catalog, over TCP and UDP,
untested one by one ([Configure a game](#configure-a-game)).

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
2. nftables rules divert the game's connections to the **redirector**, a small Linux program: either
   everything a game sends that you start with `exitlag-run`, or **your user's** connections to the
   ports of the games you selected.
3. The redirector tells the **shim** about the connection: "the game is connecting to this
   server". On Windows, ExitLag learns this from its network driver; under Wine, the shim takes the
   driver's place. (For UDP, the game's datagrams take this way too.)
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
  | nftables, iproute2 | the rules that divert the game's connections |
  | python3 | the redirector |
  | sudo | installing the rules (once, see step 4 of [Install](#install)) |
  | MinGW-w64 | only when building the shim yourself ([Build from source](#build-from-source)) |

- systemd (present on nearly every desktop distribution): recognizes the games started with
  `exitlag-run`, and is needed for any UDP. With polkit, it lets the redirector start without a
  password.

## Install

### 1. Install the dependencies

<details open>
<summary><b>Arch Linux, CachyOS, EndeavourOS, Manjaro</b></summary>

```sh
sudo pacman -S --needed wine bubblewrap nftables iproute2 python mingw-w64-gcc
```

</details>

<details>
<summary><b>Fedora, Nobara</b></summary>

```sh
sudo dnf install wine bubblewrap nftables iproute python3 mingw64-gcc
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
sudo apt install bubblewrap nftables iproute2 python3 gcc-mingw-w64-x86-64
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
sudo apt install bubblewrap nftables iproute2 python3 gcc-mingw-w64-x86-64
```

</details>

<details>
<summary><b>NixOS, or any distribution with Nix</b></summary>

Install `bubblewrap` and `python3` (NixOS:
`environment.systemPackages = [ pkgs.bubblewrap pkgs.python3 ];`), and enable the Nix features
`nix-command` and `flakes`. The scripts fetch pinned, tested versions of Wine and the other tools
themselves. On NixOS, see [NixOS and the Nix flake](#nixos-and-the-nix-flake) for step 4; elsewhere, step 4
also needs your distribution's `nftables` and `iproute2`.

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
ExitLag exits; a polkit rule allows only you to do that, without a password. It also installs the
`exitlag-run` command. If you skip this step, `./launch.sh` asks for your sudo password each time instead. On NixOS, use the module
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

1. Start ExitLag with `./launch.sh`, always: it starts the redirector as well, and without that nothing
   is routed.
2. Start your game as usual, e.g. from Steam (games other than Path of Exile 2: see
   [Configure a game](#configure-a-game) once).
3. When you are done, quit ExitLag from its tray icon (right-click → Exit), press Ctrl-C in its
   terminal, or run `./launch.sh --kill`. The redirector stops with it, and its rules are removed.

**Is it working?** Each connection the redirector handles (for UDP, each server) is logged as `via exitlag` (relayed) or
`via direct` (ExitLag passed it, or isn't running). Some `via direct` lines are normal: ExitLag's own
rules leave part of most games' traffic alone, such as Warframe's UDP to ports 4950–4999.

```sh
journalctl -fu exitlag-redirect -o cat     # with the system service from step 4
```

The same lines appear in `./launch.sh`'s terminal, prefixed `redirect:`, if your user may read the
system journal (on Debian/Ubuntu: member of the `adm` or `systemd-journal` group), and always
without the system service. More evidence:

```sh
sudo nft list table ip exitlag_redirect               # the rules; their counters grow
grep -E '\] -> (proxify|pass)' state/home/client.log  # ExitLag's decision for each connection
```

**Options:** `./launch.sh --help` lists them: `--no-redirect` (ExitLag only), `--software` (if the
window renders black), `--kill`, `-- winecfg` (run something else in the prefix), and more.

**Tray icon:** Wine shows tray icons the old X11 way (XEmbed). KDE Plasma and Xfce display them as
they are; GNOME needs the "AppIndicator and KStatusNotifierItem Support" extension; bars that only
speak StatusNotifierItem (waybar, quickshell, …) need a bridge such as KDE's `xembedsniproxy` or
`snixembed`. Without a tray, Wine shows a small floating window instead.

**Updating exitlag-linux:** quit ExitLag, then unpack the new release over your existing folder. That
keeps `state/`, with ExitLag and your sign-in; a new folder would start without them. If you added
entries to `redirector/games.json`, first move them to [a file of your own](#add-a-game): the update
overwrites it.

```sh
cd /path/to/your/exitlag-linux
./launch.sh --kill
tar -xzf ~/Downloads/exitlag-linux-<version>.tar.gz --strip-components=1
shim/apply.sh                          # the new shim, into ExitLag
sudo redirector/system-install.sh      # the new redirector, if you use the system service (step 4)
./launch.sh
```

Give `system-install.sh` your `--games` and `--games-file` again if you used them; it does not remember
them. With a git clone, `git pull` and `shim/build.sh` take the place of unpacking. On NixOS, set the
flake input to the same version and rebuild, instead of running `system-install.sh`. ExitLag's own
updater is turned off.

**Updating ExitLag:** each exitlag-linux release supports one ExitLag version, because the shim
must carry that version's driver numbers:

| exitlag-linux | ExitLag |
|---|---|
| v0.3.0 | 5.25.0 |
| v0.2.0 | 5.25.0 |
| v0.1.0 | 5.24.0 |

Update exitlag-linux first, then run `./install.sh` with the new installer (step 3). A newer
ExitLag than the latest release supports needs a new release first
([`docs/upgrading.md`](docs/upgrading.md)). From 5.24 to 5.25: sign in again afterwards, 5.25 does
not keep the 5.24 session.

## Configure a game

ExitLag relays about 2690 games, and all of them are configured already. Find yours by part of its
name:

```sh
python3 -I redirector/exitlag-redirect.py --list "dota"
```

There are two ways to tell the launcher which connections are the game's. In both cases, also enable
the game inside ExitLag.

### Start the game with `exitlag-run` (any game)

All connections of the game, TCP and UDP, go to ExitLag, which relays those its rules name; your other
programs are not touched. In Steam, open the game's Properties → General → Launch options, and enter
(with the path to your copy, and the id from `--list`):

```
/path/to/exitlag-linux/exitlag-run dota-2 -- %command%
```

In launchers with a setting for a wrapper or command prefix (Lutris, Heroic, Nightcap for Roblox), enter
`/path/to/exitlag-linux/exitlag-run dota-2 --` there. In a terminal: `exitlag-run dota-2 -- ./game`.
After step 4 of the install, and on NixOS with the module, `exitlag-run` is also on the `PATH`;
an application may have a different `PATH`, so use the full path if in doubt.

- **No entry of your own is needed** for a game `--list` shows, nor any ports.
- Upper and lower case do not matter in the id here (they do in `--games`).
- Native Linux and macOS builds of a game work too: ExitLag is told the name of the Windows program.
- If the launcher itself starts the game, wrap the game, or close the launcher completely and start it
  through `exitlag-run`. A launcher that is already running would start the game outside of it.

To check, while the game runs: `systemd-cgls --user-unit exitlaggame.slice` has to list its processes.

Start ExitLag (`./launch.sh`) before the game connects. Without ExitLag, the game runs as usual, direct.
This needs systemd; the Flatpak version of Steam, whose sandbox cannot reach it, is untested.

### Or select it by its ports (some games)

About 560 games use few enough ports to be recognized by them, without changing how you start them.
`--list` shows their `tcp` and `udp` ports; the others say `exitlag-run only`. `poe2` is selected by
default. To select other or several games, give their ids:

```sh
EXITLAG_GAMES=poe2,mygame ./launch.sh                    # without the system service
sudo redirector/system-install.sh --games poe2,mygame    # with it (run again to change, then restart ExitLag)
```

On NixOS: `services.exitlag-redirect.games = [ "poe2" "mygame" ];`.

- **All your programs' connections to these ports are captured**, and two selected games must not
  share ports. Voice chat uses random high UDP ports, for example; if a game's range catches it, use
  `exitlag-run` for that game instead.
- **Do not select ports such as 443 this way:** that takes all your web traffic, as this game's.
- A `note` in the list says what of a game this way does not route, e.g. `only exitlag-run routes its
  UDP`.

### Where the entries come from

- [`redirector/games.json`](redirector/games.json): checked by hand and tested in play.

  | Id | Game | TCP ports |
  |---|---|---|
  | `poe2` | Path of Exile 2 | 13000–13400, 21200–21400 |
  | `mabinogi` | Mabinogi | 8000–9000 except 8080, 8443, 8888; 11000–11100 |

- [`redirector/games-catalog.json`](redirector/games-catalog.json): generated from ExitLag's game
  catalog. Untested one by one; please report what works. Reported so far, with `exitlag-run`: Warframe
  (Steam) and Roblox (Nightcap).

### Add a game

Only for a game that `--list` does not show: an entry of your own replaces the one that is there. Keep
your entries in a file of your own and pass it with `EXITLAG_GAMES_FILE=/path/to/my-games.json` or
`sudo redirector/system-install.sh --games-file /path/to/my-games.json` (run it again after a change,
then restart ExitLag):

```json
{
  "mygame": {
    "name": "My Game",
    "exe": "C:\\Program Files\\My Game\\MyGame.exe",
    "tcp": "7000-7100, 9000",
    "udp": "7000-7100",
    "dest": "203.0.113.0/24"
  }
}
```

| Field | Meaning |
|---|---|
| `name` | Display name, for you. |
| `exe` | The game's **Windows** program as ExitLag knows it, not where the game is on your disk. Only the file name matters (`MyGame.exe`), and it must be one ExitLag lists for that game; with any other, ExitLag relays nothing. Backslashes are doubled (`\\`). |
| `tcp`, `udp` | Optional: the server ports ExitLag relays for the game, for capture by port. Without both, start the game with `exitlag-run`. |
| `dest` | Optional: by port, only capture connections to this IPv4 range. |
| `app`, `note` | Optional, for you: ExitLag's app id, and what of the game is not routed by port (in generated entries). |

`exe` and the ports come from ExitLag's own rules for the game, which are not shown in its
interface. With ExitLag running, `python3 -I scripts/shimctl.py catalog` lists every game's rules,
and `redirector/gen-games.py` turns them into entries
([`docs/internals.md`](docs/internals.md), "The app catalog"). If you check a game in play, please
contribute its entry so others can use it.

Limits:

- **IPv4 only.** What a game sends over IPv6 goes direct.
- **WireGuard VPN through `wg-quick` that takes all traffic:** games' connections through it are not
  routed; the redirector's log says so. Start such a VPN before ExitLag, not after: its rules would
  otherwise cut the games' connections off.
- A UDP conversation that began without ExitLag stays direct until the game reconnects.
- If systemd-networkd restarts while you play, games' UDP may go direct: restart ExitLag.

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
   # the version of the release you use (install step 2): the redirector and the shim belong together
   inputs.exitlag-linux.url = "github:femoral/exitlag-linux/<version>";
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
4. Follow [Install](#install) steps 1 (only its NixOS entry), 2, 3 and 5. The module replaces step 4.

| Option | Default | Meaning |
|---|---|---|
| `enable` | `false` | Install the `exitlag-redirect` service, its polkit rule and `exitlag-run`. |
| `user` | (required) | Your user name. |
| `games` | `[ "poe2" ]` | Ids of the games to capture by port ([Configure a game](#configure-a-game)). |
| `extraGames` | `{ }` | More game definitions: `name`, `exe`, `tcp`, `udp`, `dest`, as in `games.json`. |

The service does not start at boot; `./launch.sh` starts and stops it with ExitLag.

## Troubleshooting

| Problem | Fix |
|---|---|
| `wine: command not found`, or a warning that Wine is older than 11 | Install Wine 11 or newer ([Install, step 1](#1-install-the-dependencies)). |
| The install waits at "It was not possible to install the NDIS driver" | Click **OK**; it is expected. |
| `bwrap: setting up uid map: Permission denied` (Ubuntu 24.04) | Ubuntu blocks the sandbox until its own AppArmor profile for `bwrap` is enabled: `sudo apt install apparmor-profiles && sudo cp /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/ && sudo systemctl reload apparmor`. Not tested by us yet; please report. |
| Black or garbled ExitLag window | `./launch.sh --software` |
| "ExitLag is already running in this prefix" | `./launch.sh --kill` |
| Asked for the sudo password at every start | Run [Install, step 4](#4-let-the-redirector-start-without-a-password-recommended). |
| All connections show `via direct` | Enable the game in ExitLag, and make sure you are signed in. If you added an entry for the game yourself, remove it: its `exe` may be wrong ([Add a game](#add-a-game)). If the log says `no valid game with this id`, correct the id after `exitlag-run` (`--list` shows it). |
| ExitLag stops at start with "Wrong DLL present", or `client.log` says `Nfsdk bad driver version` | Your ExitLag version and the exitlag-linux release do not match ([Updating ExitLag](#using-it)): update exitlag-linux, or install the ExitLag version it supports. |
| ExitLag closes seconds after a game connects, now and then | Known in v0.3.0 and older, for a game with both TCP and UDP routes set under **Advanced**: set its **UDP Routes** to 0 (the usual default is 2 TCP, 0 UDP), or update exitlag-linux. |
| No connections show up at all | 1. The redirector must run: with the system service (step 4), `systemctl is-active exitlag-redirect` says `active`; without it, `./launch.sh`'s terminal shows `redirect: … listening on …`. If not, quit ExitLag and start it with `./launch.sh`. 2. Start the game with [`exitlag-run`](#configure-a-game), after ExitLag. 3. `systemd-cgls --user-unit exitlaggame.slice` must list the game; if not, its launcher starts it outside `exitlag-run`. By port: the game uses other ports than its entry, or it is not selected. |
| `exitlag-run: no scope from the systemd user manager` | The game runs without ExitLag: there is no systemd user session, or the game's launcher is in a sandbox that hides it (Flatpak). |
| `shim: err unknown command (UDP goes direct …)` | The installed shim is older than the redirector: `shim/apply.sh`, then restart ExitLag. |
| Sign-in with e-mail fails at the captcha | Use Google or Discord. |
| No tray icon | See **Tray icon** in [Using it](#using-it). |
| Anything else | `state/home/client.log` is ExitLag's full debug log, `state/logs/` has each session's console. When you report a problem, remove your e-mail address and IP addresses from them first. |

Please report problems with this launcher [here](https://github.com/femoral/exitlag-linux/issues),
**not** to ExitLag ([Disclaimer](#disclaimer)).

## Uninstall

First remove `exitlag-run` from your games' launch options and launcher settings: those games would no
longer start. Then:

```sh
./launch.sh --kill                              # if ExitLag is running
sudo redirector/system-install.sh --uninstall   # the system service, its polkit rule and exitlag-run
```

Then delete the `exitlag-linux` directory. Its `state/` holds the Wine prefix with ExitLag and your
session. On NixOS, remove the module from your configuration instead of the second command.

## Privacy and security

- ExitLag runs in a bubblewrap sandbox. It sees the system's software read-only, a few `/etc`
  files, the X display, the GPU, and its own home directory `state/home`. Your real home directory,
  SSH keys and `/run` are hidden. It uses your network connection, which it needs.
- Links ExitLag opens (sign-in) go to your normal browser; only `http(s)` links are passed on.
- Root is used for one thing: adding and removing the nftables table and one routing rule. The redirector
  itself runs as a system user whose only privilege is `CAP_NET_RAW`, needed to take in and pass
  on games' UDP under its original addresses (system service), or under sudo (without it). The system service runs
  a root-owned copy in `/usr/local/lib/exitlag-linux`, never files from your checkout.
- While ExitLag runs, the shim listens on `127.0.0.1:47800` (TCP and UDP) and the redirector on
  `127.0.0.1:47801` (TCP) and `47802` (UDP); local programs can talk to them.
- `state/` contains your ExitLag session and logs with your e-mail address. Do not share it
  unredacted.

## For developers

| Path | What |
|---|---|
| `install.sh`, `launch.sh` | install ExitLag into the prefix; run it together with the redirector |
| `exitlag-run` | starts a game so that all its connections are captured |
| `redirector/` | the redirector, `rules.sh` (nftables and routing), `games.json` (by hand), `games-catalog.json` + `gen-games.py` (generated from ExitLag's catalog), `system-install.sh`, `redirect.sh` (sudo fallback), `selftest.py` |
| `shim/` | the shim's sources, `build.sh`, `apply.sh` |
| `scripts/` | the sandbox (`common.sh`), `headless.sh` (ExitLag on a virtual display), debugging and reverse-engineering tools |
| `nix/`, `flake.nix` | the NixOS module and its VM test |
| `tests/distro/`, `tests/e2e/` | container tests for other distributions; the capture end to end with a fake ExitLag |
| `docs/` | how ExitLag works under Wine, notes per ExitLag version, upgrade steps, reverse-engineering notes; the diagram (`how-it-works.excalidraw`, editable on excalidraw.com, exported to SVG with embedded fonts) |
| `state/`, `vendor/` | your prefix, logs and ExitLag's installer; local only, never committed |

Tests:

| Command | Checks |
|---|---|
| `tests/distro/run.sh build` | the shim builds on Arch, Debian and Fedora and needs no MinGW runtime DLLs |
| `tests/distro/run.sh system-install` | the system service on Fedora and Debian: passwordless start, capture of TCP and UDP by port and by process, cleanup |
| `tests/e2e/run.sh` | capture, redirector and shim together under Wine, with a small program in ExitLag's place; no root, no account |
| `tests/distro/run.sh fresh-install <installer.exe>` | a fresh install with Arch's Wine, up to ExitLag accepting the shim |
| the VM test in [`nix/vm-test.nix`](nix/vm-test.nix) | the NixOS module |
| `python3 -I redirector/selftest.py [--udp]` | with ExitLag running, signed in and the game enabled (Path of Exile 2; Mabinogi for `--udp`): traffic relayed end to end |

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
