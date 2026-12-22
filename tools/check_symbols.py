# SPDX-License-Identifier: GPL-2.0-only
"""Check that every symbol a module needs is exported by the PL's own kernel image.

    python3 tools/check_symbols.py kernel.img pl_jetpipe.ko      (needs pyelftools)
"""

from pathlib import Path
import struct
import sys

BASE = 0xC0008000


def undefined(module):
    from elftools.elf.elffile import ELFFile
    with open(module, "rb") as f:
        table = ELFFile(f).get_section_by_name(".symtab")
        return sorted(s.name for s in table.iter_symbols() if s.name and s["st_shndx"] == "SHN_UNDEF")


def exported(image, name):
    """An export is a (value, name pointer) pair in __ksymtab."""
    at, found = -1, []
    needle = b"\0" + name.encode() + b"\0"
    while (at := image.find(needle, at + 1)) >= 0:
        pointer = struct.pack("<I", BASE + at + 1)
        ref = -1
        while (ref := image.find(pointer, ref + 1)) >= 0:
            value = struct.unpack_from("<I", image, ref - 4)[0]
            if ref % 4 == 0 and BASE <= value < BASE + 0x2000000:
                found.append(value)
    return found


if __name__ == "__main__":
    image = Path(sys.argv[1]).read_bytes()
    bad = []
    for name in undefined(sys.argv[2]):
        hit = exported(image, name)
        print(f"{name:40s} {' '.join(hex(v) for v in hit) or 'MISSING'}")
        bad += [] if hit else [name]
    sys.exit(f"missing: {bad}" if bad else 0)
