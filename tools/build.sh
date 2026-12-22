#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Rebuild prebuilt/libpljet.so and prebuilt/pl_jetpipe.ko. Run tools/setup.sh first.
set -eu
repo=$(cd "$(dirname "$0")/.." && pwd)
PL_WORK=${PL_WORK:-$HOME/.cache/plenue-l-jeteffect}
build=$PL_WORK/build
rm -rf "$build"
mkdir -p "$build/alsa" "$build/module"
cp -r "${PL_ALSA_HEADERS:-/usr/include/alsa}" "$build/alsa/alsa"

# The library runs inside the player's own program, so it links to the player's glibc 2.11.1.
lib=$PL_WORK/root/lib
flags="-march=armv7-a -marm -mfloat-abi=softfp -O2 -fPIC -fno-stack-protector -U_FORTIFY_SOURCE
 -Wall -Wextra -Wno-unused-parameter -I$build/alsa -I$repo/src ${PL_CFLAGS:-}"
link="-shared -nostartfiles -nodefaultlibs -Wl,-rpath-link,$lib -Wl,-z,noexecstack -Wl,--hash-style=both"
libs="$lib/libasound.so.2 $lib/libpthread.so.0 $lib/librt.so.1 $lib/libc.so.6 $lib/libgcc_s.so.1"
arm-linux-gnueabi-gcc $flags -Werror $link "$repo/src/pljet.c" $libs -Wl,-soname,libpljet.so -o "$build/libpljet.so"
arm-linux-gnueabi-strip --strip-unneeded "$build/libpljet.so"
arm-linux-gnueabi-gcc $flags $link "$repo/tests/test_player.c" $libs -o "$build/player_stage.so"

cp "$repo/src/pl_jetpipe.c" "$repo/src/pl_jetpipe.h" "$build/module/"
echo 'obj-m := pl_jetpipe.o' > "$build/module/Makefile"
PATH="$PL_WORK/gcc49/usr/bin:$PATH" make -s -C "$PL_WORK/tcc893x/kernel" ARCH=arm CROSS_COMPILE=arm-linux-gnueabi- M="$build/module" modules
arm-linux-gnueabi-strip --strip-debug -o "$build/pl_jetpipe.ko" "$build/module/pl_jetpipe.ko"
python3 "$repo/tools/check_symbols.py" "$PL_WORK/kernel.img" "$build/pl_jetpipe.ko" > "$build/symbols.txt" ||
	{ cat "$build/symbols.txt"; exit 1; }

for f in libpljet.so pl_jetpipe.ko; do
	cmp -s "$build/$f" "$repo/prebuilt/$f" && echo "$f: same as prebuilt" || echo "$f: differs from prebuilt, replaced"
	cp "$build/$f" "$repo/prebuilt/$f"
done
