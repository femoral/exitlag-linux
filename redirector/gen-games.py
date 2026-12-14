"""gen-games.py: turn ExitLag's app catalog into redirector game entries (games-catalog.json).

  python3 -I scripts/shimctl.py catalog > state/catalog.txt      (ExitLag running, signed in)
  python3 -I redirector/gen-games.py state/catalog.txt redirector/games-catalog.json

Input: the shim's `catalog` reply, one `app {json}` line per app (id, category, name, rule script).
Output: one entry per game the redirector can capture by port, keyed by an id made from its name.
Entries already in games.json (hand-checked, matched by their "app" number) are left out.

From a game's rule script (language in docs/internals.md, "App rule scripts"):
  exe  a process name from `DEFINE { game: … }`: the first that is no wildcard and not Steam or a
       browser if there is one (a wildcard `*` is dropped: it matches empty). ExitLag applies the
       same rules to every name in the list.
  tcp  the remote ports of every PROXIFY rule for TCP or any protocol that applies to $game, minus
       ports an earlier unconditional PASS already let through, minus COMMON_PORTS. Ports that
       only rules under a "[label]" (an optional part, e.g. the login/launcher option) proxify are
       named in the entry's "note".
A game is left out when a TCP rule names no ports and no hosts (all of the process's TCP: the
redirector selects connections by port for the whole user, so it would capture everything), when its
ports span more than MAX_PORTS, or when it plays over UDP only. Rules for any port to some hosts
(domain_name, remote_ip) cannot be captured by port: the entry keeps the rest and names them in
its "note". Counts per reason left out go to stderr.
"""
import json
import pathlib
import re
import sys
import unicodedata

# never captured: other programs of the user's use them all the time (DNS, web, mail, ssh, ftp)
COMMON_PORTS = {21, 22, 25, 53, 80, 110, 143, 443, 465, 587, 853, 993, 995, 8080, 8443, 8888}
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


def game_entry(app):
    """-> (entry, None) or (None, reason it is left out)."""
    defines, rules = parse_script(app["script"])
    procs = defines.get("game", [])
    if not procs:
        return None, "no game process"
    names = {p.lower() for p in procs}

    def for_game(rule):
        files = rule["fields"].get("file")
        return not files or any(f == "$game" or f.lower() in names for f in files)

    tcp, passed, all_ports, udp, missed, optional = set(), set(), False, False, [], set()
    for r in filter(for_game, rules):
        f, tcp_rule = r["fields"], r["proto"] in ("TCP", None)
        if r["action"] == "PROXIFY" and r["proto"] in ("UDP", None):  # no protocol: TCP and UDP
            udp = True
        if r["action"] == "PASS" and tcp_rule and set(f) <= {"file", "remote_port"}:
            for lo, hi in port_list(f.get("remote_port", [])) or []:
                passed.update(p for p in range(lo, hi + 1) if p not in tcp)
        if r["action"] == "PROXIFY" and tcp_rule:
            if "remote_port" not in f:
                limited = f.get("domain_name") or f.get("remote_ip") or f.get("remote_dc")
                if limited:  # any port, but only to these hosts: not capturable by port
                    missed.extend(limited)
                else:
                    all_ports = True
                continue
            ranges = port_list(f["remote_port"])
            if ranges is None:
                return None, "unreadable ports"
            for lo, hi in ranges:
                new = {p for p in range(lo, hi + 1) if p not in passed}
                (optional if r["label"] else tcp).update(new)
    if all_ports:
        return None, "all TCP ports of the process"
    optional -= tcp  # ports only a "[launcher]"-style part proxifies
    tcp |= optional
    tcp -= COMMON_PORTS
    optional -= COMMON_PORTS
    if not tcp:
        return None, "only host-limited TCP rules" if missed else ("UDP only" if udp else "no TCP rule")
    if len(tcp) > MAX_PORTS:
        return None, f"more than {MAX_PORTS} ports"
    # any name in the list gets the same rules; prefer the game's own over shared programs
    exe = min(procs, key=lambda p: ("*" in p, p.lower() in SHARED_PROCS)).replace("*", "")
    entry = {"name": app["name"], "exe": "C:\\Games\\" + exe, "tcp": ranges_text(tcp), "app": app["id"]}
    notes = []  # not "udp": that key will hold UDP ports like "tcp" once UDP is routed
    if optional:
        notes.append(f"ports {ranges_text(optional)} only with an optional part of ExitLag's rules "
                     "(e.g. its login/launcher option)")
    if udp:
        notes.append("its UDP is not routed yet")
    if missed:
        notes.append("not routed: any port to " + ", ".join(dict.fromkeys(missed)))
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
    print(f"{sys.argv[2]}: {len(out)} games; left out: "
          + ", ".join(f"{n} {why}" for why, n in sorted(reasons.items(), key=lambda x: -x[1])), file=sys.stderr)


if __name__ == "__main__":
    main()
