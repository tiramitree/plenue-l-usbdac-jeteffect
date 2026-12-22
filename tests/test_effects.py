# SPDX-License-Identifier: GPL-2.0-only
"""tools/put_effects.py: only the six effects change, and the player itself reads and keeps them."""
import os
import struct

from player_screen import *

import put_effects as E

flat = settings().read_bytes()
new, names = E.put_effects(flat)
at = lambda i: (E.TABLE + 156 * i) // 4
words = lambda b: struct.unpack_from("<7996i", b, 13)
allowed = {i for n in range(6) for i in range(at(n), at(n) + 39)} | {SUM, SLOTS}
moved = {i for i, (a, b) in enumerate(zip(words(flat), words(new))) if a != b}
assert moved <= allowed and new[:13] == flat[:13] and len(new) == len(flat) and names == list(E.EFFECTS)
assert E.put_effects(new)[0] == new
print(len(moved), "numbers changed, all of them in User 1-6, their count and the checksum; a second run changes nothing")

own = bytearray(flat)
struct.pack_into("<i", own, 13 + 4 * (at(2) + 9), 20)
kept, names = E.put_effects(bytes(own))
assert E.effect(kept, 2) == E.effect(own, 2) and names[2:4] == ["User 3", "Groove"]
print("a slot its owner has changed stays")

wrong_sum = bytearray(flat)
struct.pack_into("<i", wrong_sum, 13 + 4 * (at(0) + 6), 17)
for bad in (flat[:-1], b"X" + flat[1:], bytes(wrong_sum), bytes(32000)):
    try:
        E.put_effects(bad)
    except SystemExit:
        continue
    raise SystemExit("a damaged file was accepted")
print("damaged files are refused")

f = WORK / f"effects-{os.getpid()}.cfg"
f.write_bytes(new)
s = Screen(STOCK / "dac_popup.swf", f, start=False)
f.unlink()
s.m.patch_return("setting_SetupFactoryMode")
s.start()
assert [s.setting(4 * at(i), 39) for i in range(66)] == [E.effect(new, i) for i in range(66)]
assert s.m.call("setting_GetUserPresetNum") == 6 and s.m.call("setting_GetCheckSum") == E.word(new, E.CHECKSUM)
saved = s.work / "nand2/System/user_setting.cfg"
saved.unlink()
assert s.m.call("setting_SaveUserSetting") > 0
diff = {i for i, (a, b) in enumerate(zip(words(new), words(saved.read_bytes()))) if a != b}
assert not diff, [hex(4 * i) for i in diff]
s.close()
print("the player reads the file, gets the same checksum and saves the same file")
