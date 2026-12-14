"""unpacked-exe.py: save the running ExitLag.exe's in-memory image as a PE that xref.py and disasm.py
can read. ExitLag 5.25 on is packed (Themida): the file on disk holds no readable code, the unpacked
code only exists in the running process.

usage: scripts/repy scripts/unpacked-exe.py <out.exe>    (ExitLag running and signed in: it uses the
                                                          shim's memdump command)

Reads the image page by page from its base (0x140000000) to SizeOfImage; pages the process cannot
read stay zero. The sections' raw data is then their virtual layout (file offset = RVA), and every
section is marked executable, since the packer's names and flags say nothing about what is code.
"""
import os
import socket
import struct
import sys

import pefile

BASE = 0x140000000
PAGE = 0x1000


class Shim:
    def __init__(self):
        port = int(os.environ.get("EXITLAG_SHIM_PORT", "47800"))
        self.f = socket.create_connection(("127.0.0.1", port), timeout=30).makefile("rwb")

    def read(self, addr, n):
        """bytes at addr (fewer at a region end), or None if unreadable"""
        self.f.write(b"memdump %x %d\n" % (addr, n))
        self.f.flush()
        line = self.f.readline()
        if not line.startswith(b"data "):
            return None
        data = self.f.read(int(line.split()[1]))
        self.f.readline()  # "ok"
        return data


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    shim = Shim()
    head = shim.read(BASE, PAGE)
    if not head or head[:2] != b"MZ":
        sys.exit("no image header at 0x%x" % BASE)
    nt = struct.unpack_from("<I", head, 0x3C)[0]
    size = struct.unpack_from("<I", head, nt + 24 + 56)[0]  # OptionalHeader.SizeOfImage
    img = bytearray(size)
    missing = 0
    for off in range(0, size, PAGE):
        data = shim.read(BASE + off, PAGE)
        if data:
            img[off:off + len(data)] = data
        else:
            missing += 1
    pe = pefile.PE(data=bytes(img), fast_load=True)
    for s in pe.sections:
        s.PointerToRawData, s.SizeOfRawData = s.VirtualAddress, s.Misc_VirtualSize
        s.Characteristics |= 0x20000000 | 0x40000000  # IMAGE_SCN_MEM_EXECUTE | IMAGE_SCN_MEM_READ
    header = pe.write()[:PAGE]
    with open(sys.argv[1], "wb") as f:
        f.write(header + bytes(img[PAGE:]))
    print(f"{sys.argv[1]}: 0x{size:x} bytes, {missing} unreadable pages; TimeDateStamp "
          f"0x{pe.FILE_HEADER.TimeDateStamp:x} SizeOfImage 0x{size:x}")


if __name__ == "__main__":
    main()
