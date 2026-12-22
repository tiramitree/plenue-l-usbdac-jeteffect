# SPDX-License-Identifier: GPL-2.0-only
"""Run the PLENUE L 1.40 player (EmflashApp) off-device: a small ARM Linux user-mode layer on unicorn.

ld.so and the player's own libraries are loaded for real and run up to main(); after that single
functions of the player are called one by one. No threads, no hardware: ioctl returns 0.
"""
import os
import struct
import sys
import zlib
from pathlib import Path

import paths  # noqa: F401  finds unicorn and elftools
from elftools.elf.elffile import ELFFile
from unicorn import *
from unicorn.arm_const import *

R = [UC_ARM_REG_R0, UC_ARM_REG_R1, UC_ARM_REG_R2, UC_ARM_REG_R3, UC_ARM_REG_R4, UC_ARM_REG_R5, UC_ARM_REG_R6]
PAGE = 4096
RETURN = 0xFFFE0000
up = lambda n: (n + PAGE - 1) & ~(PAGE - 1)


class Crash(Exception):
    pass


class Machine:
    def __init__(self, files, preload="", verbose=False, exe="/nand1/EmflashApp", args=("/nand1/System/FlashUI/launcher.swf",)):
        """files: list of (path prefix on the player, local path); first match wins."""
        self.files, self.verbose = files, verbose
        self.mu = mu = Uc(UC_ARCH_ARM, UC_MODE_ARM)
        mu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_A9)
        mu.reg_write(UC_ARM_REG_C1_C0_2, 0xF << 20)
        mu.reg_write(UC_ARM_REG_FPEXC, 1 << 30)
        self.tls, self.clock, self.itimer, self.fds, self.next_fd = 0, 1_000_000_000, 0, {}, 3
        self.missing, self.unknown, self.ioctls, self.out, self.slept, self.threads = [], set(), {}, bytearray(), 0, 0
        self.sys_log = []
        elf = ELFFile(open(self.local(exe), "rb"))
        self.sym = {s.name: s["st_value"] for s in elf.get_section_by_name(".symtab").iter_symbols() if s["st_value"]}
        top = self.load(elf, 0)
        self.brk0 = self.brk = up(top)
        mu.mem_map(self.brk0, 0x8000000)
        self.mmap_next = 0x40000000
        ld = ELFFile(open(self.local("/lib/ld-linux.so.3"), "rb"))
        base = self.mmap_next
        self.mmap_next = up(self.load(ld, base)) + PAGE
        mu.mem_map(0xFFFF0000, PAGE)
        # kernel helpers: barrier, compare-and-swap, thread pointer
        mu.mem_write(0xFFFF0FA0, struct.pack("<I", 0xE12FFF1E))
        mu.mem_write(0xFFFF0FC0, struct.pack("<5I", 0xE5923000, 0xE0533000, 0x05821000, 0xE2730000, 0xE12FFF1E))
        mu.mem_write(0xFFFF0FE0, struct.pack("<2I", 0xE59F0008, 0xE12FFF1E))
        mu.mem_write(0xFFFF0FFC, struct.pack("<I", 3))
        mu.mem_map(RETURN, PAGE)
        self.stack_top = 0xBF000000
        mu.mem_map(self.stack_top - 0x1000000, 0x1000000)
        mu.hook_add(UC_HOOK_INTR, self.on_intr)
        mu.hook_add(UC_HOOK_MEM_INVALID, self.on_bad)
        self.bad = None
        self.exe = exe
        self.boot(elf, base + ld.header["e_entry"], base, [exe, *args], ["PATH=/bin", "LD_LIBRARY_PATH=/lib:/usr/lib"] +
                  ([f"LD_PRELOAD={preload}"] if preload else []))

    def load(self, elf, base):
        spans = [(s["p_vaddr"] + base, s["p_memsz"], s.data()) for s in elf.iter_segments() if s["p_type"] == "PT_LOAD"]
        lo, hi = min(a for a, _, _ in spans) & ~(PAGE - 1), up(max(a + n for a, n, _ in spans))
        self.mu.mem_map(lo, hi - lo)
        for a, _, data in spans:
            self.mu.mem_write(a, data)
        return hi

    def local(self, path):
        for prefix, target in self.files:
            if path == prefix:
                return str(target)
            if path.startswith(prefix.rstrip("/") + "/"):
                full = Path(target) / path[len(prefix.rstrip("/")) + 1:]
                if not full.exists() and full.parent.is_dir():      # the player's own volumes are FAT: case does not matter
                    full = next((f for f in full.parent.iterdir() if f.name.lower() == full.name.lower()), full)
                return str(full)
        return None

    def boot(self, elf, entry, base, argv, env):
        mu, sp = self.mu, self.stack_top - 0x100
        put = []
        for s in argv + env + ["armv7l"]:
            b = s.encode() + b"\0"
            sp -= len(b)
            mu.mem_write(sp, b)
            put.append(sp)
        sp = (sp & ~15) - 16
        rnd = sp
        phdr = next((s["p_vaddr"] for s in elf.iter_segments() if s["p_type"] == "PT_PHDR"),
                    elf.get_segment(0)["p_vaddr"] + elf.header["e_phoff"])
        aux = [(3, phdr), (4, 32), (5, elf.num_segments()), (6, PAGE), (7, base), (9, elf.header["e_entry"]),
               (11, 0), (12, 0), (13, 0), (14, 0), (15, put[-1]), (16, 0x1B8D7), (17, 100), (23, 0), (25, rnd), (0, 0)]
        n = len(argv)
        words = [n, *put[:n], 0, *put[n:-1], 0, *[x for pair in aux for x in pair]]
        sp = (sp - 4 * len(words)) & ~7
        mu.mem_write(sp, struct.pack(f"<{len(words)}I", *words))
        mu.reg_write(UC_ARM_REG_SP, sp)
        self.run(entry, self.sym["main"])
        self.stack = (mu.reg_read(UC_ARM_REG_SP) - 0x1000) & ~7

    def on_bad(self, mu, kind, addr, size, value, _):
        self.bad = f"bad access {addr:#x} size {size}"
        return False

    def where(self, a):
        best = max(((v, k) for k, v in self.sym.items() if v <= a), default=(0, "?"))
        return f"{a:#x} {best[1]}+{a - best[0]:#x}"

    def run(self, start, until, count=0):
        try:
            self.mu.emu_start(start, until, count=count)
        except UcError as e:
            pc, lr = self.mu.reg_read(UC_ARM_REG_PC), self.mu.reg_read(UC_ARM_REG_LR)
            raise Crash(f"{e}; {self.bad}; pc {self.where(pc)}; lr {self.where(lr)}") from None
        if self.stop:
            why, self.stop = self.stop, None
            raise Crash(why)

    stop = None

    def call(self, f, *args):
        mu = self.mu
        keep = mu.reg_read(UC_ARM_REG_SP)
        sp = self.stack - 4 * max(0, len(args) - 4)
        sp &= ~7
        for i, a in enumerate(args):
            if i < 4:
                mu.reg_write(R[i], a & 0xFFFFFFFF)
            else:
                mu.mem_write(sp + 4 * (i - 4), struct.pack("<I", a & 0xFFFFFFFF))
        mu.reg_write(UC_ARM_REG_SP, sp)
        mu.reg_write(UC_ARM_REG_LR, RETURN)
        self.run(self.sym[f] if isinstance(f, str) else f, RETURN)
        mu.reg_write(UC_ARM_REG_SP, keep)
        r = mu.reg_read(UC_ARM_REG_R0)
        return r - (1 << 32) if r >> 31 else r

    def u32(self, a):
        return struct.unpack("<I", self.mu.mem_read(a, 4))[0]

    def i32(self, a, n=None):
        v = struct.unpack(f"<{n or 1}i", self.mu.mem_read(a, 4 * (n or 1)))
        return list(v) if n else v[0]

    def poke(self, a, *v):
        self.mu.mem_write(a, struct.pack(f"<{len(v)}i", *v))

    def text(self, a):
        out = b""
        while b"\0" not in out:
            out += bytes(self.mu.mem_read(a + len(out), 64)) if (a + len(out)) % PAGE <= PAGE - 64 else bytes(self.mu.mem_read(a + len(out), 1))
        return out.split(b"\0")[0].decode("utf-8", "replace")

    def patch_return(self, name, value=0):
        """Replace a hardware function by 'return value'."""
        assert 0 <= value < 256
        self.mu.mem_write(self.sym[name], struct.pack("<2I", 0xE3A00000 | value, 0xE12FFF1E))

    def mmap(self, size):
        a = self.mmap_next
        self.live = getattr(self, "live", 0) + up(size)      # bytes held, for spotting leaks
        self.mmap_next += up(size)
        self.mu.mem_map(a, up(size))
        return a

    def on_intr(self, mu, no, _):
        if no != 2:
            self.stop = f"cpu exception {no} at {self.where(mu.reg_read(UC_ARM_REG_PC))}"
            mu.emu_stop()
            return
        nr = mu.reg_read(UC_ARM_REG_R7)
        a = [mu.reg_read(r) for r in R]
        mu.reg_write(UC_ARM_REG_R0, self.syscall(nr, a) & 0xFFFFFFFF)

    def stat(self, addr, path=None, fd=None):
        if fd is not None and not hasattr(fd, "fileno"):
            mode, size, ino = 0o20666, 0, 7
        else:
            try:
                s = os.fstat(fd.fileno()) if fd is not None else os.stat(path)
            except OSError:
                return -2
            mode, size, ino = s.st_mode, s.st_size, s.st_ino & 0xFFFFFFFF
        self.mu.mem_write(addr, b"\0" * 104)
        # struct stat64, ARM EABI
        self.mu.mem_write(addr, struct.pack("<Q", 1))
        self.mu.mem_write(addr + 12, struct.pack("<IIIII", ino, mode, 1, 0, 0))
        self.mu.mem_write(addr + 48, struct.pack("<q", size))
        self.mu.mem_write(addr + 56, struct.pack("<I", PAGE))
        self.mu.mem_write(addr + 64, struct.pack("<Q", (size + 511) // 512))
        self.mu.mem_write(addr + 96, struct.pack("<Q", ino))
        return 0

    def syscall(self, nr, a):
        mu = self.mu
        if nr == 0xF0005:
            mu.mem_write(0xFFFF0FF0, struct.pack("<I", a[0]))
            mu.reg_write(UC_ARM_REG_C13_C0_3, a[0])
            return 0
        if nr in (0xF0002, 0xF0001):
            mu.ctl_remove_cache(a[0] & ~3, (a[1] + 3) & ~3) if a[1] > a[0] else None
            return 0
        if nr == 45:
            if a[0] >= self.brk0:
                self.brk = a[0]
            return self.brk
        if nr in (5, 322):
            path = self.text(a[0] if nr == 5 else a[1])
            flags = a[1] if nr == 5 else a[2]
            local = self.local(path)
            if local and local.startswith("dev:"):
                f = local
            else:
                if not local:
                    self.missing.append(path)
                    return -2
                try:
                    acc = flags & 3
                    of = {0: os.O_RDONLY, 1: os.O_WRONLY, 2: os.O_RDWR}[acc] | (os.O_CREAT if flags & 0o100 else 0) | \
                        (os.O_TRUNC if flags & 0o1000 else 0) | (os.O_APPEND if flags & 0o2000 else 0)
                    f = os.fdopen(os.open(local, of, 0o644), "rb" if acc == 0 else "r+b" if acc == 2 else "wb" if not flags & 0o2000 else "ab", buffering=0)
                except OSError as e:
                    self.missing.append(path)
                    return -e.errno
            self.next_fd += 1
            self.fds[self.next_fd] = f
            return self.next_fd
        if nr == 6:
            f = self.fds.pop(a[0], None)
            if hasattr(f, "close"):
                f.close()
            return 0 if f else -9
        if nr == 3:
            f = self.fds.get(a[0])
            if f is None or isinstance(f, str):
                return 0 if f else -9
            b = f.read(a[2])
            mu.mem_write(a[1], b)
            return len(b)
        if nr in (4, 146):
            if nr == 4:
                b = bytes(mu.mem_read(a[1], a[2]))
            else:
                b = b"".join(bytes(mu.mem_read(*struct.unpack("<II", mu.mem_read(a[1] + 8 * i, 8)))) for i in range(a[2]))
            if a[0] in (1, 2):
                self.out += b
                if self.verbose:
                    sys.stderr.write(b.decode("utf-8", "replace"))
                return len(b)
            f = self.fds.get(a[0])
            if f is None:
                return -9
            if not isinstance(f, str):
                f.write(b)
            return len(b)
        if nr in (19, 140):
            f = self.fds.get(a[0])
            if f is None or isinstance(f, str):
                return 0
            if nr == 19:
                return f.seek(a[1] if a[1] < 1 << 31 else a[1] - (1 << 32), a[2])
            off = (a[1] << 32 | a[2])
            off = off - (1 << 64) if off >> 63 else off
            mu.mem_write(a[3], struct.pack("<Q", f.seek(off, a[4])))
            return 0
        if nr in (195, 196):
            local = self.local(self.text(a[0]))
            return self.stat(a[1], path=local) if local and not local.startswith("dev:") else -2
        if nr == 197:
            f = self.fds.get(a[0])
            return self.stat(a[1], fd=f if f is not None else "tty") if f is not None or a[0] < 3 else -9
        if nr == 33:
            local = self.local(self.text(a[0]))
            return 0 if local and (local.startswith("dev:") or os.path.exists(local)) else -2
        if nr == 192:
            addr, size, flags, fd, off = a[0], a[1], a[3], a[4], a[5] * PAGE
            if flags & 0x10:
                if not self.mapped(addr, up(size)):
                    self.mu.mem_map(addr, up(size))
                mu.mem_write(addr, bytes(up(size)))
            else:
                addr = self.mmap(size)
            f = self.fds.get(fd) if not flags & 0x20 else None
            if f is not None and not isinstance(f, str):
                f.seek(off)
                mu.mem_write(addr, f.read(size))
            if isinstance(f, str):
                self.maps = getattr(self, "maps", {})
                self.maps[f] = addr
                if f == "dev:mem" and off == 0x76067000:
                    mu.mem_write(addr + 12, struct.pack("<I", 8))      # what this register reads on the player; the EQ checks it
            return addr
        if nr == 91:
            self.live -= up(a[1])
            return 0
        if nr in (125, 163):
            return 0 if nr == 125 else -12
        if nr == 54:
            f = self.fds.get(a[0])
            self.ioctls[(f if isinstance(f, str) else a[0], a[1])] = self.ioctls.get((f if isinstance(f, str) else a[0], a[1]), 0) + 1
            return self.on_ioctl(f, a[1], a[2])
        if nr == 122:
            mu.mem_write(a[0], b"".join(s.encode().ljust(65, b"\0") for s in ("Linux", "pl", "3.4.35-tcc", "#1", "armv7l", "")))
            return 0
        if nr == 78:
            mu.mem_write(a[0], struct.pack("<II", self.clock // 10**9, self.clock % 10**9 // 1000)) if a[0] else None
            return 0
        if nr == 13:
            return self.clock // 10**9
        if nr in (263, 264):
            mu.mem_write(a[1], struct.pack("<II", self.clock // 10**9, self.clock % 10**9))
            return 0
        if nr in (162, 265):
            s, n = struct.unpack("<II", mu.mem_read(a[0] if nr == 162 else a[2], 8))
            self.slept += s * 10**9 + n
            self.clock += s * 10**9 + n
            return 0
        if nr == 104:
            iv = struct.unpack("<4I", mu.mem_read(a[1], 16))
            self.itimer = (iv[2] * 10**6 + iv[3]) * 1000
            return 0
        if nr == 120:
            self.threads += 1
            return -11
        if nr == 191 or nr == 76:
            mu.mem_write(a[1], struct.pack("<II", 8 << 20, 8 << 20))
            return 0
        if nr == 85:
            if self.text(a[0]) == "/proc/self/exe":
                b = self.exe.encode()[:a[2]]
                mu.mem_write(a[1], b)
                return len(b)
            return -22
        if nr in (20, 224):
            return 100
        if nr == 240:
            if a[1] & 0x7F in (0, 9):
                if a[1] & 0x7F == 0 and self.u32(a[0]) == a[2]:
                    self.stop = f"waits forever on a lock; lr {self.where(mu.reg_read(UC_ARM_REG_LR))}"
                    mu.emu_stop()
                return -11
            return 0
        if nr in (174, 175, 338, 256, 126, 172, 55, 221, 118, 156, 154, 155, 157, 159, 160, 39, 10, 15, 38, 268, 36, 2 + 1000):
            return 0
        if nr in (199, 200, 201, 202):
            return 0
        if nr in (1, 248):
            self.stop = f"program called exit({a[0]}); output: {self.out[-400:].decode('utf-8', 'replace')}"
            mu.emu_stop()
            return 0
        self.unknown.add(nr)
        return -38

    def on_ioctl(self, f, req, arg):
        return 0

    def mapped(self, a, n):
        return any(lo <= a and a + n - 1 <= hi for lo, hi, _ in self.mu.mem_regions())


def png(path, w, h, rgb):
    rows = b"".join(b"\0" + rgb[y * w * 3:(y + 1) * w * 3] for y in range(h))
    chunk = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d))
    Path(path).write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) +
                           chunk(b"IDAT", zlib.compress(rows, 6)) + chunk(b"IEND", b""))
