# SPDX-License-Identifier: GPL-2.0-only
"""tools/add_repairs.py: the instructions it expects are in EmflashApp 1.40, and it makes the library that ran on a player.

    python test_repairs.py [PLENUE_L_1.40.zip]     without a file it takes EmflashApp from tools/setup.sh
"""
import hashlib
import struct
import sys

from paths import APP, PACKAGE, REPO

sys.path.insert(0, str(REPO / "tools"))
import add_repairs as R
from patch_dac_popup import firmware_file

ON_THE_PLAYER = "c6e2c64ca3cff59e3dc5ca965b3504b5"


def word(app, at):
    phoff, = struct.unpack_from("<I", app, 28)
    size, count = struct.unpack_from("<2H", app, 42)
    for i in range(count):
        kind, offset, start, _, length = struct.unpack_from("<5I", app, phoff + i * size)
        if kind == 1 and start <= at < start + length:
            return struct.unpack_from("<I", app, at - start + offset)[0]
    raise SystemExit(f"{at:#x} is not in EmflashApp")


app = firmware_file(sys.argv[1], "EmflashApp") if len(sys.argv) > 1 else APP.read_bytes()
for page, words, done, left in R.REPAIRS:
    assert max(len(done), len(left)) < R.TEXT
    for at, (was, new) in words.items():
        assert at & ~0xFFF == page and word(app, at) == was, hex(at)
    print(f"{done}: {len(words)} instructions as expected")

compiled = (REPO / "prebuilt/libpljet.so").read_bytes()
library = R.add_repairs(compiled)
assert hashlib.md5(library).hexdigest() == ON_THE_PLAYER
changed = [i for i in range(len(compiled)) if library[i] != compiled[i]]
end = R.CODE + len(R.code())
assert len(library) == len(compiled) and all(0x44 <= i < 0x4C or R.HOOK <= i < R.HOOK + 4 or i & ~3 in R.PAUSE or R.CODE <= i < end for i in changed)
print(f"library: {len(changed)} bytes differ from the compiled one, all in the header, the hook, the pause and the free space")
try:
    R.add_repairs(compiled[:-1] + b"x")
except SystemExit:
    print("another build is refused")
else:
    raise SystemExit("another build was accepted")
packed = (PACKAGE / "pljet/libpljet.so").read_bytes()
assert packed == library, "package/ was made without the repairs or by an older make_package.py"
listed = {line.split()[1].rsplit("/", 1)[1]: line.split()[0] for line in (PACKAGE / "pljet/files.md5").read_text().splitlines() if "/pljet/" in line}
assert listed["libpljet.so"] == ON_THE_PLAYER
print("package: has the repaired library, and files.md5 says so")
