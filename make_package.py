# SPDX-License-Identifier: GPL-2.0-only
"""Build the folder that goes on the player, from your own firmware 1.40 package.

    python make_package.py PLENUE_L_1.40.zip               works for one boot, then retires itself
    python make_package.py PLENUE_L_1.40.zip --every-boot  stays on until you delete it

--effects user_setting.cfg  also puts six tuned effects into flat user slots: give it a copy of
                            System/user_setting.cfg from the player's drive, made just before
--without-repairs           leaves out tools/add_repairs.py, for a libpljet.so you built yourself

Needs Python 3.9 or later and nothing else. Writes ./package and never touches a player.
"""
import argparse
import hashlib
import shutil
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tools"))
from add_repairs import add_repairs  # noqa: E402
from patch_dac_popup import SCREENS, STOCK_NAMES, firmware_file, patch  # noqa: E402
from put_effects import put_effects  # noqa: E402

OUT = HERE / "package"
# Files of firmware 1.40 this depends on. The player checks them again at every boot
# and stays stock if any of them differs.
STOCK = {
    "/mnt/SD0p7/EmflashApp": "1fc2638da60ef0da0aef89ee2d9d9acd",
    "/mnt/SD0p7/System/FlashUI/dac_popup.swf": "c4ecfd8ab622cbf058f1018983020b6f",
    "/launcher.sh": "ccfb8aa3926dc4b301016fb068cb4f1f",
    "/usr/sbin/uafsg": "6d762fa4ddecedcc6894326dec61076b",
    "/lib/modules/g_audio.ko": "74306c6d06f26e0193c770b20cda0331",
}
# Checked here only: screens the USB DAC screen borrows from or opens. They come with the same EmflashApp.
ALSO = {
    "System/FlashUI/launcher.swf": "552d5ca619a174e6b7fdfc0db7d13f09",
    "System/FlashUI/music.swf": "f668f8878edaa72566b33be712083a07",
    "System/FlashUI/setting.swf": "c423942191dba57afa54f9d4c8628d19",
}


def md5(data):
    return hashlib.md5(data).hexdigest()


def script(name):
    return (HERE / "device" / name).read_bytes().replace(b"\r\n", b"\n")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("firmware", metavar="PLENUE_L_1.40.zip")
    p.add_argument("--every-boot", action="store_true")
    p.add_argument("--effects", metavar="user_setting.cfg", type=Path)
    p.add_argument("--without-repairs", action="store_true")
    args = p.parse_args()
    stock = {}
    for name, sum_ in {"EmflashApp": STOCK["/mnt/SD0p7/EmflashApp"],
                       "System/FlashUI/dac_popup.swf": STOCK["/mnt/SD0p7/System/FlashUI/dac_popup.swf"], **ALSO}.items():
        try:
            stock[name] = firmware_file(args.firmware, name)
        except OSError as e:
            raise SystemExit(e)
        except (KeyError, StopIteration, zipfile.BadZipFile):
            raise SystemExit(f"{args.firmware} is not a PLENUE L update package")
        if md5(stock[name]) != sum_:
            raise SystemExit(f"{name} is not the one from firmware 1.40; nothing was written")
    try:
        settings, names = put_effects(args.effects.read_bytes()) if args.effects else (None, STOCK_NAMES)
    except OSError as e:
        raise SystemExit(e)
    library = (HERE / "prebuilt/libpljet.so").read_bytes()
    files = {
        "libpljet.so": library if args.without_repairs else add_repairs(library),
        "dac_popup.swf": patch(*(stock["System/FlashUI/" + n] for n in SCREENS), names),
        "pl_jetpipe.ko": (HERE / "prebuilt/pl_jetpipe.ko").read_bytes(),
        "uafsg": script("uafsg"), "look": script("look"), "guard": script("guard"),
    }
    lines = [f"{value}  {name}\n" for name, value in STOCK.items()]
    lines += [f"{md5(data)}  /mnt/SD0p8/pljet/{name}\n" for name, data in files.items()]
    files["files.md5"] = "".join(lines).encode()
    if not args.every_boot:
        files["trial"] = b"one boot only\n"
    shutil.rmtree(OUT, ignore_errors=True)
    (OUT / "pljet").mkdir(parents=True)
    for name, data in files.items():
        (OUT / "pljet" / name).write_bytes(data)
    (OUT / "cowonegg.sh").write_bytes(script("cowonegg.sh"))
    if settings:
        (OUT / "System").mkdir()
        (OUT / "System/user_setting.cfg").write_bytes(settings)
    print(f"{OUT}: {'on at every boot' if args.every_boot else 'one-boot trial'}")
    print("Copy cowonegg.sh and the pljet folder to the top level of the player's drive, eject it,")
    print("switch the player off completely, then on.")
    if settings:
        print("User effects 1-6:", ", ".join(names))
        print("Also copy System/user_setting.cfg over the one on the player. Keep the file you started from:")
        print("copying it back undoes the effects. If the settings changed since you copied it, start again.")


if __name__ == "__main__":
    main()
