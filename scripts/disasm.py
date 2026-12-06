"""Disassemble a PE around an RVA and annotate RIP-relative references (strings, imports, exports).

usage: python3 -I disasm.py <pe> <rva-hex> [before-bytes] [after-bytes]
Starts `before` bytes ahead of the RVA (default 0x200) — the first few lines may be misaligned.
"""
import sys, bisect, pefile, capstone

pe_path, rva = sys.argv[1], int(sys.argv[2], 16)
before = int(sys.argv[3], 16) if len(sys.argv) > 3 else 0x200
after = int(sys.argv[4], 16) if len(sys.argv) > 4 else 0x80
pe = pefile.PE(pe_path)
base = pe.OPTIONAL_HEADER.ImageBase
imports = {}
for d in getattr(pe, 'DIRECTORY_ENTRY_IMPORT', []):
    for i in d.imports:
        imports[i.address - base] = f"{d.dll.decode()}!{i.name.decode() if i.name else i.ordinal}"
exports = sorted((e.address, e.name.decode()) for e in pe.DIRECTORY_ENTRY_EXPORT.symbols if e.name) if hasattr(pe, 'DIRECTORY_ENTRY_EXPORT') else []
ex_addr = [a for a, _ in exports]

def describe(target):
    if target in imports:
        return "IMPORT " + imports[target]
    try:
        data = pe.get_data(target, 160)
    except Exception:
        return None
    s = data.split(b'\0')[0]
    if len(s) >= 4 and all(32 <= c < 127 or c in (9, 10) for c in s):
        return 'str "' + s.decode()[:100] + '"'
    if len(data) > 8 and data[1] == 0 and data[3] == 0:
        w = data.decode('utf-16-le', errors='ignore').split('\0')[0]
        if len(w) >= 4 and w.isprintable():
            return 'wstr L"' + w[:100] + '"'
    i = bisect.bisect_right(ex_addr, target) - 1
    if i >= 0 and target - ex_addr[i] < 0x40:
        return f"EXPORT {exports[i][1][:90]}+0x{target - ex_addr[i]:x}"
    return None

md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_64)
md.detail = True
md.skipdata = True  # resync after landing mid-instruction or on data
start = rva - before
code = pe.get_data(start, before + after)
for ins in md.disasm(code, base + start):
    note = ""
    if ins.id == 0:  # skipdata pseudo-instruction
        print(f"{ins.address - base:08x}: (data)")
        continue
    for op in ins.operands:
        if op.type == capstone.x86.X86_OP_MEM and op.mem.base == capstone.x86.X86_REG_RIP:
            d = describe(ins.address + ins.size + op.mem.disp - base)
            if d: note = "   ; " + d
    if ins.mnemonic == 'call' and ins.operands and ins.operands[0].type == capstone.x86.X86_OP_IMM:
        d = describe(ins.operands[0].imm - base)
        if d: note = "   ; " + d
    mark = "  <== return address" if ins.address - base == rva else ""
    print(f"{ins.address - base:08x}: {ins.mnemonic:6} {ins.op_str}{note}{mark}")
