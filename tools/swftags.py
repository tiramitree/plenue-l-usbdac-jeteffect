# SPDX-License-Identifier: GPL-2.0-only
"""Just enough SWF reading and writing to add a clip to an existing file. Units are pixels."""
import struct


class Bits:
    def __init__(self):
        self.v, self.n = 0, 0

    def u(self, value, n):
        assert 0 <= value < 1 << n, (value, n)
        self.v, self.n = self.v << n | value, self.n + n

    def s(self, value, n):
        self.u(value & (1 << n) - 1, n)

    def bytes(self):
        pad = -self.n % 8
        return (self.v << pad).to_bytes((self.n + pad) // 8, "big")


def width(*values):
    return max((v if v >= 0 else ~v).bit_length() for v in values) + 1


def twips(*px):
    return [round(p * 20) for p in px]


def tag(code, body, long=False):
    if len(body) < 63 and not long:
        return struct.pack("<H", code << 6 | len(body)) + body
    return struct.pack("<HI", code << 6 | 63, len(body)) + body


def place(cid, depth, x=0, y=0, name=None, sx=None, sy=None):
    b = Bits()
    b.u(sx is not None, 1)
    if sx is not None:
        v = [round(sx * 65536), round((sy if sy is not None else sx) * 65536)]
        n = width(*v)
        b.u(n, 5), b.s(v[0], n), b.s(v[1], n)
    b.u(0, 1)
    v = twips(x, y)
    n = width(*v) if any(v) else 0
    b.u(n, 5)
    if n:
        b.s(v[0], n), b.s(v[1], n)
    return tag(26, bytes([0x06 | 0x20 * bool(name)]) + struct.pack("<HH", depth, cid) + b.bytes()
               + (name.encode() + b"\0" if name else b""))


def sprite(cid, *frames):
    body = b"".join(b"".join(f) + tag(1, b"") for f in frames)
    return tag(39, struct.pack("<HH", cid, len(frames)) + body + tag(0, b""), long=True)


def walk(data, start, end):
    """(code, tag offset, body offset, body size)"""
    p = start
    while p < end:
        head, = struct.unpack_from("<H", data, p)
        size, body = head & 63, p + 2
        if size == 63:
            size, body = struct.unpack_from("<I", data, body)[0], body + 4
        yield head >> 6, p, body, size
        p = body + size
