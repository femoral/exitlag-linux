"""PE summary: identity (version resource, TimeDateStamp, SizeOfImage), sections with entropy,
imports (detailed for the networking DLLs), exports.

usage: scripts/repy scripts/peinfo.py <pe>...
"""
import sys, math, pefile
def ent(b):
    if not b: return 0
    c=[0]*256
    for x in b: c[x]+=1
    return -sum(n/len(b)*math.log2(n/len(b)) for n in c if n)
for p in sys.argv[1:]:
    pe=pefile.PE(p, fast_load=False)
    print("=====", p.split('/')[-1], "machine=%x"%pe.FILE_HEADER.Machine)
    ver = "none"
    for fi in getattr(pe, 'VS_FIXEDFILEINFO', None) or []:
        ver = "%d.%d.%d.%d" % (fi.FileVersionMS >> 16, fi.FileVersionMS & 0xffff, fi.FileVersionLS >> 16, fi.FileVersionLS & 0xffff)
    print(" identity: version=%s TimeDateStamp=0x%x SizeOfImage=0x%x ImageBase=0x%x" % (
        ver, pe.FILE_HEADER.TimeDateStamp, pe.OPTIONAL_HEADER.SizeOfImage, pe.OPTIONAL_HEADER.ImageBase))
    print(" sections:", ", ".join("%s(%dk,H=%.2f)"%(s.Name.rstrip(b'\0').decode(errors='replace'), s.SizeOfRawData//1024, ent(s.get_data())) for s in pe.sections))
    if hasattr(pe,'DIRECTORY_ENTRY_IMPORT'):
        for d in pe.DIRECTORY_ENTRY_IMPORT:
            dll=d.dll.decode()
            names=[i.name.decode() if i.name else "#%d"%i.ordinal for i in d.imports]
            if dll.lower() in ('nfapi.dll','ndisapi.dll','libexitlag.dll','ws2_32.dll','iphlpapi.dll','fwpuclnt.dll','advapi32.dll'):
                print(" import", dll, len(names), ":", " ".join(names[:80]))
            else:
                print(" import", dll, len(names))
    if hasattr(pe,'DIRECTORY_ENTRY_EXPORT'):
        ex=[e.name.decode() if e.name else "#%d"%e.ordinal for e in pe.DIRECTORY_ENTRY_EXPORT.symbols]
        print(" exports", len(ex), ":", " ".join(ex[:120]))
