# SPDX-License-Identifier: GPL-2.0-only
"""Unpack PLENUE_L_1.40.zip for building and testing. Never writes to a player.

    python3 tools/unpack_firmware.py PLENUE_L_1.40.zip OUTPUT_FOLDER

OUTPUT_FOLDER/app           what the update package puts on the system partition
OUTPUT_FOLDER/root          the RAM disk the player boots from (device nodes left out)
OUTPUT_FOLDER/kernel.img    decompressed kernel
OUTPUT_FOLDER/kernel.config configuration stored in that kernel

Run it on Linux or WSL: the RAM disk contains symbolic links.
"""
import io
import re
import shutil
import struct
import sys
import tarfile
import zipfile
import zlib
from pathlib import Path


def lz4_legacy(data):
    if data[:4] != b"\x02\x21\x4c\x18":
        raise SystemExit("the kernel is not packed the way 1.40 packs it")
    out, at = bytearray(), 4
    while at + 4 <= len(data):
        size, = struct.unpack_from("<I", data, at)
        if not 0 < size <= len(data) - at - 4:
            break
        out += lz4_block(data[at + 4:at + 4 + size])
        at += 4 + size
    return bytes(out)


def lz4_block(src):
    out, i, end = bytearray(), 0, len(src)

    def length(n, i):
        if n == 15:
            while True:
                n += src[i]
                i += 1
                if src[i - 1] != 255:
                    break
        return n, i

    while i < end:
        token = src[i]
        literals, i = length(token >> 4, i + 1)
        out += src[i:i + literals]
        i += literals
        if i >= end:
            break
        back = src[i] | src[i + 1] << 8
        match, i = length(token & 15, i + 2)
        match += 4
        start = len(out) - back
        if back >= match:
            out += out[start:start + match]
        else:
            out += (out[start:] * (match // back + 1))[:match]
    return out


def gunzip_at(data, at):
    return zlib.decompressobj(31).decompress(data[at:])


def ram_disk(kernel):
    for m in re.finditer(b"\x1f\x8b\x08", kernel):
        try:
            data = gunzip_at(kernel, m.start())
        except zlib.error:
            continue
        if data[:6] == b"070701":
            return data
    raise SystemExit("no RAM disk found in the kernel")


def unpack_cpio(data, target):
    at = 0
    while data[at:at + 6] == b"070701":
        field = [int(data[at + 6 + 8 * i:at + 14 + 8 * i], 16) for i in range(13)]
        mode, size, name_size = field[1], field[6], field[11]
        name = data[at + 110:at + 109 + name_size].decode("latin1")
        start = (at + 110 + name_size + 3) & ~3
        body = data[start:start + size]
        at = (start + size + 3) & ~3
        if name == "TRAILER!!!":
            return
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if ".." in parts:
            raise SystemExit(f"unexpected path in the RAM disk: {name}")
        path = target.joinpath(*parts)
        kind = mode >> 12
        path.parent.mkdir(parents=True, exist_ok=True)
        if kind == 4:
            path.mkdir(exist_ok=True)
        elif kind == 10:
            path.symlink_to(body.decode("latin1"))
        elif kind == 8:
            path.write_bytes(body)
            path.chmod(mode & 0o777 | 0o600)


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    out = Path(sys.argv[2])
    for part in ("app", "root"):
        shutil.rmtree(out / part, ignore_errors=True)
        (out / part).mkdir(parents=True)
    with zipfile.ZipFile(sys.argv[1]) as outer, \
            tarfile.open(fileobj=io.BytesIO(outer.read("PLENUE_L_FW"))) as inner:
        for member in inner.getmembers():
            path = out / "app" / member.name
            if not path.resolve().is_relative_to((out / "app").resolve()):
                raise SystemExit(f"unexpected path in the package: {member.name}")
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(inner.extractfile(member).read())
    (out / "app/EmflashApp").chmod(0o755)
    boot = (out / "app/PLENUE_L_M").read_bytes()
    if boot[:8] != b"ANDROID!":
        raise SystemExit("PLENUE_L_M is not a boot image")
    size, page = struct.unpack_from("<I", boot, 8)[0], struct.unpack_from("<I", boot, 36)[0]
    kernel = lz4_legacy(boot[page:page + size])
    (out / "kernel.img").write_bytes(kernel)
    (out / "kernel.config").write_bytes(gunzip_at(kernel, kernel.index(b"IKCFG_ST") + 8))
    unpack_cpio(ram_disk(kernel), out / "root")
    print("unpacked to", out)


if __name__ == "__main__":
    main()
