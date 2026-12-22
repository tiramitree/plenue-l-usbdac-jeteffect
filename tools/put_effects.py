# SPDX-License-Identifier: GPL-2.0-only
"""Put six tuned effects into User 1-6 of a settings file. make_package.py --effects calls this.

    python tools/put_effects.py user_setting.cfg NEW_FILE

user_setting.cfg is System/user_setting.cfg from the player's drive. Only user slots that are still flat are
filled; a slot you have changed stays as it is. Nothing else in the file changes but the number of user
effects, if fewer than six are switched on, and the checksum. Needs nothing but Python.

Each effect is as loud as Normal (BS.1770, pink noise), so the player still has room to lift it.
Azure, Scarlet and Groove follow listening impressions of three AK4191 modulator settings; they are
equalizer settings, not AKM's algorithms.
"""
import struct
import sys
from pathlib import Path

SIZE, HEAD = 32000, b"PLENUE L\0" + struct.pack("<I", 0x4214)
# Offsets in the settings block, which starts after the head.
TABLE, EFFECT, COUNT = 0x20C, 39 * 4, 66            # user effects 0-15, then the 50 factory ones, Normal first
BALANCE, CHECKSUM, USERS = 0x2A8C, 0x3F58, 0x3F64
FLAT = [0] * 6 + [12] * 10 + [1] * 20 + [3, 0, 0]
# BBE, Mach3Bass, 3D, MP, unused, reverb; gain + 12, centre, width of ten bands; reverb mode, chorus, chorus mode.
EFFECTS = {
    "Full Body": [0, 0, 0, 0, 0, 0] + [15, 13, 13, 15, 10, 10, 13, 10, 12, 12] + [0, 2, 1, 2, 2, 2, 0, 0, 0, 0] + [2, 1, 1, 2, 2, 2, 2, 2, 0, 2] + [3, 0, 0],
    "Azure": [0, 0, 3, 0, 0, 0] + [11, 11, 11, 10, 12, 10, 12, 11, 12, 13] + [0, 2, 1, 1, 1, 1, 1, 1, 1, 1] + [2, 1, 0, 1, 1, 1, 1, 2, 1, 1] + [3, 0, 0],
    "Scarlet": [0, 0, 0, 0, 0, 0] + [14, 12, 13, 13, 12, 13, 11, 11, 10, 13] + [0, 0, 0, 1, 0, 1, 1, 1, 1, 2] + [2, 0, 2, 2, 0, 1, 2, 1, 0, 1] + [3, 0, 0],
    "Groove": [0, 0, 0, 0, 0, 0] + [14, 13, 11, 11, 10, 11, 10, 13, 13, 14] + [0, 0, 1, 2, 1, 0, 2, 0, 1, 2] + [2, 0, 2, 2, 1, 2, 2, 2, 2, 2] + [3, 0, 0],
    "Night": [0, 0, 0, 0, 0, 0] + [17, 14, 11, 11, 13, 8, 10, 11, 10, 16] + [0, 2, 0, 2, 1, 1, 2, 1, 1, 2] + [2, 1, 2, 2, 2, 1, 2, 0, 0, 1] + [3, 0, 0],
    "Soft BBE": [4, 0, 0, 0, 0, 0] + [12, 12, 12, 12, 12, 12, 12, 12, 12, 12] + [1, 1, 1, 1, 1, 1, 1, 1, 1, 1] + [1, 1, 1, 1, 1, 1, 1, 1, 1, 1] + [3, 0, 0],
}


def word(data, at):
    return struct.unpack_from("<i", data, len(HEAD) + at)[0]


def effect(data, i):
    return list(struct.unpack_from("<39i", data, len(HEAD) + TABLE + EFFECT * i))


def checksum(data):
    """setting_GetCheckSum in EmflashApp: the first band's gain of every effect, and the balance."""
    return sum(effect(data, i)[6] for i in range(COUNT)) + word(data, BALANCE)


def check(data):
    if len(data) != SIZE or data[:len(HEAD)] != HEAD:
        raise SystemExit("this is not a user_setting.cfg of a PLENUE L with firmware 1.40")
    if word(data, CHECKSUM) != checksum(data) or effect(data, 16) != FLAT or not 0 <= word(data, USERS) <= 6:
        raise SystemExit("user_setting.cfg does not add up; let the player save its settings once and copy it again")


def put_effects(data):
    """(new file, names of the six slots on the DAC screen)"""
    check(data)
    out, names = bytearray(data), []
    for i, (name, tuned) in enumerate(EFFECTS.items()):
        if effect(data, i) in (FLAT, tuned):
            struct.pack_into("<39i", out, len(HEAD) + TABLE + EFFECT * i, *tuned)
            names.append(name)
        else:
            names.append(f"User {i + 1}")
    if word(out, USERS) == 0:                       # 4 user effects; 1 means 6, 2 means 8 and so on
        struct.pack_into("<i", out, len(HEAD) + USERS, 1)
    struct.pack_into("<i", out, len(HEAD) + CHECKSUM, checksum(out))
    check(bytes(out))
    return bytes(out), names


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    new, names = put_effects(Path(sys.argv[1]).read_bytes())
    Path(sys.argv[2]).write_bytes(new)
    print("User 1-6:", ", ".join(names))
