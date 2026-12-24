"""gen-games.py: turn ExitLag's app catalog into redirector game entries (games-catalog.json).

  python3 -I scripts/shimctl.py catalog > state/catalog.txt      (ExitLag running, signed in)
  python3 -I redirector/gen-games.py state/catalog.txt redirector/games-catalog.json

Input: the shim's `catalog` reply, one `app {json}` line per app (id, category, name, rule script).
Output: one entry per game that ExitLag relays anything of, keyed by an id made from its name.
Entries already in games.json (hand-checked, matched by their "app" number) are left out.

From a game's rule script (language in docs/internals.md, "The app catalog and its rule scripts"):
  exe       a process name from `DEFINE { game: … }`: the first that is no wildcard and not Steam or a
            browser if there is one (a wildcard `*` is dropped: it matches empty). ExitLag applies the
            same rules to every name in the list.
  tcp, udp  for capture by port, per protocol: the remote ports of every PROXIFY rule for it (or for
            any protocol) that applies to $game, minus ports an earlier unconditional PASS already let
            through, minus COMMON_PORTS. Ports that only rules under a "[label]" (an optional part,
            e.g. the login/launcher option) proxify are named in the entry's "note".
Capture by port takes the ports of all the user's programs, so a protocol gets none when a rule names
neither ports nor hosts (all of the process's), or when its ports span more than MAX_PORTS. Rules for
any port to some hosts (domain_name, remote_ip) cannot be captured by port either. The "note" says
what of such a game only `exitlag-run` routes; an entry without tcp and udp is for exitlag-run alone.
`VIA n TCP|UDP` (the relay's transport) and DROP are ExitLag's business only.
Counts go to stderr.
"""
import json
import pathlib
import re
import sys
import unicodedata

# never captured by port: other programs of the user's use them all the time
COMMON_PORTS = {
    # DNS, web, mail, ssh, ftp
    "TCP": {21, 22, 25, 53, 80, 110, 143, 443, 465, 587, 853, 993, 995, 8080, 8443, 8888},
    # DNS, DHCP, NTP, NetBIOS, QUIC, IPsec, SSDP, STUN/TURN, mDNS, LLMNR, WireGuard
    "UDP": {53, 67, 68, 123, 137, 138, 443, 500, 853, 1900, 3478, 3479, 4500, 5353, 5355, 8443, 19302, 51820},
}
MAX_PORTS = 2000
SHARED_PROCS = {"steam.exe", "firefox.exe", "chrome.exe", "msedge.exe", "opera.exe", "iexplore.exe",
                "vivaldi.exe", "brave.exe"}


def port_list(values):
    """['53', '1000-2000'] -> [(53, 53), (1000, 2000)], or None if a value is not a port/range."""
    out = []
    for v in values:
        for part in re.split(r"[\s,]+", v.strip()):
            if not part:
                continue
            m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
            if not m:
                return None
            lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
            if not 1 <= lo <= hi <= 65535:
                return None
            out.append((lo, hi))
    return out


def parse_script(script):
    """-> (defines {name: [values]}, rules [{action, proto, label, fields}]) in script order."""
    text = re.sub(r"(?m)^\s*(#|//).*$", "", script)
    defines, rules, label = {}, [], None
    for m in re.finditer(r"(?m)^\s*\[([^\]]*)\]\s*$|([A-Z][A-Z0-9 _]*?)\s*\{([^}]*)\}", text):
        if m.group(1) is not None:  # "[launcher]": the following rules belong to an optional part
            label = m.group(1)
            continue
        head = m.group(2).split()
        fields = {}
        for key, value in re.findall(r"([a-z_]+)\s*:\s*([^;]*);", m.group(3)):
            fields[key] = [x.strip().replace("\\ ", " ") for x in re.split(r"(?<!\\),", value) if x.strip()]
        if head[0] == "DEFINE":
            defines.update(fields)
        elif head[0] != "DEFAULT":
            proto = head[1] if len(head) > 1 and head[1] in ("TCP", "UDP") else None
            rules.append({"action": head[0], "proto": proto, "label": label, "fields": fields})
    return defines, rules


def by_port(rules, proto):
    """What `proto` traffic these rules proxify -> (ports, those only an optional part names, hosts
    reached on any port, whether capture by port is out of the question)."""
    ports, optional, passed, hosts, too_wide = set(), set(), set(), [], False
    for r in rules:
        f = r["fields"]
        if r["proto"] not in (proto, None):  # no protocol: TCP and UDP
            continue
        if r["action"] == "PASS" and set(f) <= {"file", "remote_port"}:
            for lo, hi in port_list(f.get("remote_port", [])) or []:
                passed.update(p for p in range(lo, hi + 1) if p not in ports)
        if r["action"] == "PROXIFY":
            if "remote_port" not in f:
                limited = f.get("domain_name") or f.get("remote_ip") or f.get("remote_dc")
                hosts.extend(limited or [])
                too_wide |= not limited
                continue
            ranges = port_list(f["remote_port"])
            if ranges is None:  # "except" in the list
                too_wide = True
                continue
            for lo, hi in ranges:
                (optional if r["label"] else ports).update(p for p in range(lo, hi + 1) if p not in passed)
    optional -= ports
    common = COMMON_PORTS[proto]
    too_wide |= len((ports | optional) - common) > MAX_PORTS
    return (ports | optional) - common, optional - common, hosts, too_wide


def game_entry(app):
    """-> (entry, None) or (None, reason it is left out)."""
    defines, rules = parse_script(app["script"])
    procs = defines.get("game", [])
    if not procs:
        return None, "without a game process"
    names = {p.lower() for p in procs}

    def for_game(rule):
        files = rule["fields"].get("file")
        return not files or any(f == "$game" or f.lower() in names for f in files)

    rules = list(filter(for_game, rules))
    if not any(r["action"] == "PROXIFY" for r in rules):
        return None, "without a proxify rule"
    # any name in the list gets the same rules; prefer the game's own over shared programs
    exe = min(procs, key=lambda p: ("*" in p, p.lower() in SHARED_PROCS)).replace("*", "")
    entry = {"name": app["name"], "exe": "C:\\Games\\" + exe}
    options, launched, all_hosts = [], [], []
    for proto in ("TCP", "UDP"):
        ports, optional, hosts, too_wide = by_port(rules, proto)
        if too_wide:
            launched.append(f"its {proto}")
            continue
        if ports:
            entry[proto.lower()] = ranges_text(ports)
        if optional:
            options.append(f"{proto} {ranges_text(optional)}")
        all_hosts += hosts
    entry["app"] = app["id"]
    if "tcp" in entry or "udp" in entry:
        notes = []
        if options:
            notes.append(f"{' and '.join(options)} only with an optional part of ExitLag's rules (e.g. its "
                         "login/launcher option)")
        if all_hosts:
            launched.append("any port to " + ", ".join(dict.fromkeys(all_hosts)))
        if launched:
            notes.append("only exitlag-run routes " + " and ".join(launched))
        if notes:
            entry["note"] = "; ".join(notes)
    return entry, None


def ranges_text(ports):
    """{1, 2, 3, 7} -> "1-3, 7" """
    runs = []
    for p in sorted(ports):
        if runs and p == runs[-1][1] + 1:
            runs[-1][1] = p
        else:
            runs.append([p, p])
    return ", ".join(str(lo) if lo == hi else f"{lo}-{hi}" for lo, hi in runs)


def slug(name):
    s = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", s).strip("-") or "game"


def read_catalog(path):
    apps = {}
    with open(path, encoding="utf-8") as f:
        for line in f:
            if line.startswith("app "):
                a = json.loads(line[4:])
                apps[a["id"]] = a
    return [apps[i] for i in sorted(apps)]


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    curated = json.loads(pathlib.Path(__file__).resolve().with_name("games.json").read_text())
    known = {g.get("app") for g in curated.values()}
    out, reasons = {}, {}
    for app in read_catalog(sys.argv[1]):
        if app.get("category") != "Game" or app["id"] in known:
            continue
        entry, why = game_entry(app)
        if not entry:
            reasons[why] = reasons.get(why, 0) + 1
            continue
        gid = slug(app["name"])
        if gid in out or gid in curated:
            gid = f"{gid}-{app['id']}"  # app ids are unique, and no slug ends in one by chance:
        assert gid not in out and gid not in curated, gid  # checked, not assumed
        out[gid] = entry
    with open(sys.argv[2], "w") as f:
        json.dump(dict(sorted(out.items())), f, indent=1, ensure_ascii=False)
        f.write("\n")
    kinds = [("tcp" in g, "udp" in g) for g in out.values()]
    partly = sum("exitlag-run" in g.get("note", "") for g in out.values())
    print(f"{sys.argv[2]}: {len(out)} games; by port: {kinds.count((True, False))} TCP, {kinds.count((False, True))} UDP, "
          f"{kinds.count((True, True))} both ({partly} of them only in part); by process only: {kinds.count((False, False))}; "
          + "left out: " + (", ".join(f"{n} {why}" for why, n in reasons.items()) or "none"), file=sys.stderr)


if __name__ == "__main__":
    main()
