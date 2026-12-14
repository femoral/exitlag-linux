"""Generate or check nfapi.def, the export list of the nfapi.dll shim.

Every nfapi.dll function ExitLag.exe imports is exported under its exact MSVC-mangled name and
mapped to the C function shim_<plain name> (e.g. ?nf_init@nfapi@@YA...Z -> shim_nf_init).

  gen-def.py <ExitLag.exe> <nfapi.c> <out.def>   regenerate from ExitLag.exe's import table
                                                 (needs pefile; after an ExitLag upgrade)
  gen-def.py --check <nfapi.def> <nfapi.c>       check the committed list against nfapi.c
                                                 (standard library only; every build)

Generating refuses a packed ExitLag.exe (5.25 on: Themida), whose import table does not list its
imports. Both fail if nfapi.c does not define one of the functions, so an ExitLag update that imports
something new is caught at build time instead of as a Wine "unimplemented function" crash.
"""
import re
import sys


def defined(src):
    return set(re.findall(r"\bshim_(nf_\w+)\s*\(", open(src).read()))


def plain(name):
    m = re.match(r"\?(nf_\w+)@nfapi@@", name)
    if not m:
        sys.exit(f"unexpected import name: {name}")
    return m.group(1)


def require(names, src):
    missing = sorted({plain(n) for n in names} - defined(src))
    if missing:
        sys.exit("nfapi.c lacks: " + ", ".join(missing))


def check(def_file, src):
    names = re.findall(r'^\s+"([^"]+)"=shim_', open(def_file).read(), re.M)
    if not names:
        sys.exit(f"{def_file}: no exports")
    require(names, src)
    print(f"{def_file}: {len(names)} exports, all implemented")


def generate(exe, src, out):
    import pefile

    pe = pefile.PE(exe, fast_load=True)
    packed = [s.Name.rstrip(b"\0").decode() for s in pe.sections if s.Name.rstrip(b"\0") in (b".themida", b".winlice")]
    if packed:
        # The import table is the packer's stub (one function per DLL); the real imports are resolved
        # at start. A function the shim lacks then shows as "An Error has ocurred while loading
        # imports. Wrong DLL present." (docs/upgrading.md, step 3).
        sys.exit(f"{exe}: packed ({packed[0]} section), its import table hides what it uses from "
                 f"nfapi.dll; {out} is left as it is")
    pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"]])
    names = []
    for d in pe.DIRECTORY_ENTRY_IMPORT:
        if d.dll.decode().lower() == "nfapi.dll":
            names = [i.name.decode() for i in d.imports if i.name]
    if not names:
        sys.exit("ExitLag.exe imports nothing from nfapi.dll?")
    require(names, src)
    lines = ["LIBRARY nfapi.dll", "EXPORTS"] + [f'    "{n}"=shim_{plain(n)}' for n in sorted(names)]
    open(out, "w").write("\n".join(lines) + "\n")
    print(f"{out}: {len(names)} exports")


if len(sys.argv) == 4 and sys.argv[1] == "--check":
    check(sys.argv[2], sys.argv[3])
elif len(sys.argv) == 4:
    generate(*sys.argv[1:4])
else:
    sys.exit(__doc__)
