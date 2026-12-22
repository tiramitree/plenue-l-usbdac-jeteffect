# SPDX-License-Identifier: GPL-2.0-only
"""Compile a small Python-looking script to the ActionScript bytecode the player's Flash engine runs.

Names assigned in a function are local unless declared global. Functions do not capture the
variables of an enclosing function; keep per-clip data on the clip and read it through 'this'.
fs("Name", a, b) calls the player, new("Array", ...) creates an object, int()/num()/text() convert.
"""
import ast
import struct

BIN = {ast.Add: 0x47, ast.Sub: 0x0B, ast.Mult: 0x0C, ast.Div: 0x0D, ast.Mod: 0x3F, ast.BitAnd: 0x60, ast.BitOr: 0x61}
MAX_JUMP = 32000


def rec(code, body=b""):
    return bytes([code]) + struct.pack("<H", len(body)) + body


def push(*values):
    b = b""
    for v in values:
        if v is None:
            b += b"\x03"
        elif isinstance(v, bool):
            b += b"\x05" + bytes([v])
        elif isinstance(v, int):
            b += b"\x07" + struct.pack("<i", v)
        elif isinstance(v, float):
            d = struct.pack("<d", v)
            b += b"\x06" + d[4:] + d[:4]
        else:
            b += b"\x00" + v.encode() + b"\0"
    return rec(0x96, b)


def jump(code, skip):
    assert abs(skip) < MAX_JUMP, "jump too long"
    return rec(code, struct.pack("<h", skip))


def function(name, args, code):
    head = name.encode() + b"\0" + struct.pack("<H", len(args)) + b"".join(a.encode() + b"\0" for a in args)
    assert len(code) < 65536, f"function {name} too long"
    return rec(0x9B, head + struct.pack("<H", len(code))) + code


class Compiler:
    def __init__(self, names):
        self.globals, self.inside, self.loops = set(), False, []
        self.known = names

    def fail(self, node, why):
        raise SyntaxError(f"line {node.lineno}: {why}")

    def block(self, body):
        return b"".join(self.stmt(s) for s in body)

    def stmt(self, s):
        if isinstance(s, ast.Expr):
            if isinstance(s.value, ast.Constant):
                return b""
            return self.expr(s.value) + b"\x17"
        if isinstance(s, ast.Assign):
            if len(s.targets) != 1:
                self.fail(s, "one target only")
            return self.store(s.targets[0], self.expr(s.value))
        if isinstance(s, ast.AugAssign):
            return self.store(s.target, self.expr(s.target) + self.expr(s.value) + bytes([BIN[type(s.op)]]))
        if isinstance(s, ast.If):
            yes, no = self.block(s.body), self.block(s.orelse)
            if no:
                yes += jump(0x99, len(no))
            return self.expr(s.test) + b"\x12" + jump(0x9D, len(yes)) + yes + no
        if isinstance(s, ast.While):
            return self.loop(self.expr(s.test), s.body, b"")
        if isinstance(s, ast.For):
            c = s.iter
            if not (isinstance(c, ast.Call) and getattr(c.func, "id", "") == "range" and len(c.args) in (1, 2)):
                self.fail(s, "for needs range()")
            lo = self.expr(c.args[0]) if len(c.args) == 2 else push(0)
            var = self.expr(s.target)
            step = self.store(s.target, var + b"\x50")
            return self.store(s.target, lo) + self.loop(var + self.expr(c.args[-1]) + b"\x48", s.body, step)
        if isinstance(s, ast.Return):
            if not self.inside:
                self.fail(s, "return outside a function")
            return (self.expr(s.value) if s.value else push(None)) + b"\x3E"
        if isinstance(s, (ast.Break, ast.Continue)):
            if not self.loops:
                self.fail(s, "not in a loop")
            mark = b"\x99\x02\x00" + (b"\xff\x7f" if isinstance(s, ast.Break) else b"\xfe\x7f")
            return mark
        if isinstance(s, ast.FunctionDef):
            return self.store(ast.Name(s.name), self.function(s), define=s)
        if isinstance(s, ast.Global):
            self.globals.update(s.names)
            return b""
        if isinstance(s, ast.Pass):
            return b""
        self.fail(s, type(s).__name__ + " not supported")

    def function(self, f):
        if self.inside:
            self.fail(f, "nested functions are not used here")
        keep = self.globals, self.inside, self.loops
        self.globals, self.inside, self.loops = set(), True, []
        body = f.body if isinstance(f, ast.FunctionDef) else [ast.Return(f.body)]
        code = self.block(body)
        self.globals, self.inside, self.loops = keep
        return function("", [a.arg for a in f.args.args], code)

    def loop(self, test, body, step):
        self.loops.append(1)
        code = self.block(body)
        self.loops.pop()
        head = test + b"\x12"
        # break/continue were left as marked jumps; walk the records so data is never mistaken for one
        out, p, spans = bytearray(code), 0, []
        while p < len(code):
            n = 3 + struct.unpack_from("<H", code, p + 1)[0] if code[p] >= 0x80 else 1
            if code[p] == 0x9B:
                n += struct.unpack_from("<H", code, p + n - 2)[0]
            if code[p] == 0x99:
                skip, = struct.unpack_from("<h", code, p + 3)
                if skip == 0x7FFF:
                    struct.pack_into("<h", out, p + 3, len(code) + len(step) + 5 - (p + 5))
                elif skip == 0x7FFE:
                    struct.pack_into("<h", out, p + 3, len(code) - (p + 5))
            p += n
        body = bytes(out) + step
        head += jump(0x9D, len(body) + 5)
        return head + body + jump(0x99, -(len(head) + len(body) + 5))

    def store(self, t, value, define=None):
        if isinstance(t, ast.Name):
            if self.inside and t.id not in self.globals:
                return push(t.id) + value + b"\x3C"
            return push(t.id) + value + b"\x1D"
        if isinstance(t, ast.Attribute):
            return self.expr(t.value) + push(t.attr) + value + b"\x4F"
        if isinstance(t, ast.Subscript):
            return self.expr(t.value) + self.expr(t.slice) + value + b"\x4F"
        self.fail(t, "cannot assign")

    def expr(self, e):
        if isinstance(e, ast.Constant):
            return push(e.value)
        if isinstance(e, ast.Name):
            return push(e.id) + b"\x1C"
        if isinstance(e, ast.Attribute):
            return self.expr(e.value) + push(e.attr) + b"\x4E"
        if isinstance(e, ast.Subscript):
            return self.expr(e.value) + self.expr(e.slice) + b"\x4E"
        if isinstance(e, ast.BinOp):
            if isinstance(e.op, ast.FloorDiv):
                return self.expr(e.left) + self.expr(e.right) + b"\x0D\x18"
            return self.expr(e.left) + self.expr(e.right) + bytes([BIN[type(e.op)]])
        if isinstance(e, ast.UnaryOp):
            if isinstance(e.op, ast.Not):
                return self.expr(e.operand) + b"\x12"
            if isinstance(e.op, ast.USub):
                if isinstance(e.operand, ast.Constant):
                    return push(-e.operand.value)
                return push(0) + self.expr(e.operand) + b"\x0B"
        if isinstance(e, ast.Compare):
            if len(e.ops) != 1:
                self.fail(e, "compare two values only")
            a, b, o = self.expr(e.left), self.expr(e.comparators[0]), type(e.ops[0])
            tail = {ast.Eq: b"\x49", ast.NotEq: b"\x49\x12", ast.Lt: b"\x48", ast.GtE: b"\x48\x12",
                    ast.Gt: b"\x67", ast.LtE: b"\x67\x12"}[o]
            return a + b + tail
        if isinstance(e, ast.BoolOp):
            code = self.expr(e.values[0])
            for v in e.values[1:]:
                more = b"\x17" + self.expr(v)
                code += b"\x4C" + (b"\x12" if isinstance(e.op, ast.And) else b"") + jump(0x9D, len(more)) + more
            return code
        if isinstance(e, ast.IfExp):
            no = self.expr(e.orelse)
            yes = self.expr(e.body) + jump(0x99, len(no))
            return self.expr(e.test) + b"\x12" + jump(0x9D, len(yes)) + yes + no
        if isinstance(e, ast.List):
            return b"".join(self.expr(x) for x in reversed(e.elts)) + push(len(e.elts)) + b"\x42"
        if isinstance(e, ast.Lambda):
            return self.function(e)
        if isinstance(e, ast.Call):
            args = b"".join(self.expr(a) for a in reversed(e.args)) + push(len(e.args))
            f = e.func
            if isinstance(f, ast.Attribute):
                return args + self.expr(f.value) + push(f.attr) + b"\x52"
            if f.id in ("int", "num", "text"):
                return self.expr(e.args[0]) + {"int": b"\x18", "num": b"\x4A", "text": b"\x4B"}[f.id]
            if f.id == "new":
                rest = b"".join(self.expr(a) for a in reversed(e.args[1:]))
                return rest + push(len(e.args) - 1) + self.expr(e.args[0]) + b"\x40"
            if f.id == "fs":
                return args + push("ext_fscommand2") + b"\x3D"
            if f.id not in self.known:
                self.fail(e, f"unknown function {f.id}")
            return args + push(f.id) + b"\x3D"
        self.fail(e, type(e).__name__ + " not supported")


def compile_script(source, extern=()):
    tree = ast.parse(source)
    names = {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)} | set(extern)
    return Compiler(names).block(tree.body)
