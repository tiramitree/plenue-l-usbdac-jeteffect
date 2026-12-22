#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Prepare building and testing on Ubuntu 22.04 or WSL. Only needed to rebuild the two
# binaries in prebuilt/ or to run the tests; make_package.py works without it.
#
#   sudo apt install build-essential bc git curl gcc-arm-linux-gnueabi libasound2-dev \
#        qemu-user-static python3-pyelftools
#   tools/setup.sh PLENUE_L_1.40.zip
#   python3 -m pip install --target "${PL_WORK:-$HOME/.cache/plenue-l-jeteffect}/py" unicorn pyelftools
#
# Everything goes to $PL_WORK (default ~/.cache/plenue-l-jeteffect). To use files you
# already have: PL_DEBS=folder with the four .deb files, PL_KERNEL_GIT=clone or URL.
set -eu
[ $# = 1 ] || { sed -n '3,12p' "$0"; exit 1; }
here=$(cd "$(dirname "$0")" && pwd)
PL_WORK=${PL_WORK:-$HOME/.cache/plenue-l-jeteffect}
debs=${PL_DEBS:-$PL_WORK/debs}
git=${PL_KERNEL_GIT:-https://github.com/cvetaevvitaliy/tcc893x.git}
commit=f0134504ea0b36e5adf0da81b6bd2aefe69a23df
mkdir -p "$PL_WORK/debs"

python3 "$here/unpack_firmware.py" "$1" "$PL_WORK"

# The kernel is from 2013 and needs a compiler of its time: GCC 4.9.3, unpacked, not installed.
rm -rf "$PL_WORK/gcc49"
while read -r sum url; do
	deb=$debs/${url##*/}
	[ -f "$deb" ] || curl -fL -o "$deb" "$url"
	echo "$sum  $deb" | sha256sum -c -
	dpkg-deb -x "$deb" "$PL_WORK/gcc49"
done << END
4e50334f685f28a3a56e01fb2d68239667df496b9eaaeac3e0bcbf1576677f7b https://old-releases.ubuntu.com/ubuntu/pool/universe/g/gcc-4.9-cross/cpp-4.9-arm-linux-gnueabi_4.9.3-13ubuntu2cross1_amd64.deb
9545c1197a8507f45bd8cee8ad33f1574c645c720df506f8e3a62473dcef0118 https://old-releases.ubuntu.com/ubuntu/pool/universe/g/gcc-4.9-cross/gcc-4.9-arm-linux-gnueabi_4.9.3-13ubuntu2cross1_amd64.deb
879afb840e53b6528fad28289890d330fc8cc09f576d804bbc53dd7cad0d1005 https://old-releases.ubuntu.com/ubuntu/pool/universe/g/gcc-4.9-cross/libgcc-4.9-dev-armel-cross_4.9.3-13ubuntu2cross1_all.deb
e7287d310c72b185ee29410a469214459b9c1a8d2ae8dc8aca838ecfae73618c https://old-releases.ubuntu.com/ubuntu/pool/main/m/mpfr4/libmpfr4_3.1.3-1_amd64.deb
END
mkdir -p "$PL_WORK/gcc49/binutils"
for tool in as ld; do
	ln -sf "$(command -v arm-linux-gnueabi-$tool)" "$PL_WORK/gcc49/binutils/$tool"
done
cat > "$PL_WORK/gcc49/usr/bin/arm-linux-gnueabi-gcc" << END
#!/bin/sh
export LD_LIBRARY_PATH="$PL_WORK/gcc49/usr/lib/x86_64-linux-gnu\${LD_LIBRARY_PATH:+:\$LD_LIBRARY_PATH}"
exec "$PL_WORK/gcc49/usr/bin/arm-linux-gnueabi-gcc-4.9" -B"$PL_WORK/gcc49/binutils/" "\$@"
END
chmod +x "$PL_WORK/gcc49/usr/bin/arm-linux-gnueabi-gcc"

# Telechips' TCC893x kernel 3.4.35, the base of the player's kernel, with the player's own configuration.
if [ ! -d "$PL_WORK/tcc893x/.git" ]; then
	git clone --filter=blob:none --no-checkout "$git" "$PL_WORK/tcc893x"
	git -C "$PL_WORK/tcc893x" sparse-checkout set --no-cone /kernel/
fi
git -C "$PL_WORK/tcc893x" checkout -q -f "$commit"
cd "$PL_WORK/tcc893x/kernel"
cp "$PL_WORK/kernel.config" .config
export PATH="$PL_WORK/gcc49/usr/bin:$PATH"
make -s ARCH=arm CROSS_COMPILE=arm-linux-gnueabi- oldnoconfig > /dev/null
make -s ARCH=arm CROSS_COMPILE=arm-linux-gnueabi- prepare modules_prepare
echo "ready: $PL_WORK"
