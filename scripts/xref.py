"""Find code referencing a string: locate the string (ASCII/UTF-16), then scan executable sections for
any RIP-relative memory operand (ModRM mod=00 rm=101, disp32) that points at its first byte. This
catches `lea`/`mov` as well as the `movups xmm, [rip+x]` copies MSVC emits for short literals.
Opcode is not checked, so confirm hits with disasm.py (the RVA printed is the ModRM byte).

usage: python3 -I xref.py <pe> <string> [<string> ...]   -> prints "string -> xref RVAs"
"""
import re, sys, pefile

pe = pefile.PE(sys.argv[1], fast_load=True)
img = pe.get_memory_mapped_image()
code = [(s.VirtualAddress, s.VirtualAddress + s.Misc_VirtualSize) for s in pe.sections if s.Characteristics & 0x20000000]
want = {}
for needle in sys.argv[2:]:
    for enc in (needle.encode() + b'\0', needle.encode('utf-16-le') + b'\0\0'):
        for m in re.finditer(re.escape(enc), img):
            want.setdefault(m.start(), needle)
hits = {n: [] for n in sys.argv[2:]}
modrm = re.compile(rb'[\x05\x0d\x15\x1d\x25\x2d\x35\x3d]')
for lo, hi in code:
    for m in modrm.finditer(img, lo, hi - 4):
        p = m.start()
        disp = int.from_bytes(img[p + 1:p + 5], 'little', signed=True)
        end = p + 5
        for tail in (0, 1, 2, 4):  # trailing immediate bytes, if any
            n = want.get(end + tail + disp)
            if n:
                hits[n].append(p)
                break
for n in sys.argv[2:]:
    print(f"{n!r}: string@{[hex(t) for t, k in sorted(want.items()) if k == n]} xrefs {[hex(h) for h in hits[n]]}")
