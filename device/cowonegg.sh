#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# JetEffect in USB DAC mode, PLENUE L firmware 1.40.
# Runs at boot and changes RAM only. To remove it, delete this file and the
# pljet folder. With pljet/trial present it retires itself after one boot.
base=/mnt/SD0p8
src=$base/pljet
ram=/pljet
cover=/dev/shm/pljet_screen.swf
screen=/mnt/SD0p7/System/FlashUI/dac_popup.swf
cw=/sys/devices/virtual/detect_pin/cw_ioctl

say() { echo "$1" >> "$src/boot.txt"; }
errors() { cat /dev/shm/pljet.err >> "$src/boot.txt" 2>/dev/null; : > /dev/shm/pljet.err; }

# PL has no cmp or tail command; its busybox still contains them.
# The player's cp drops the execute bit of the file it replaces.
swap() {
	cp "$1" "$2.pl" && chmod 755 "$2.pl" && busybox cmp -s "$1" "$2.pl" && [ -x "$2.pl" ] && mv "$2.pl" "$2" && [ -x "$2" ]
}

undo() {
	[ -f $ram/launcher.stock ] && ! busybox cmp -s $ram/launcher.stock /launcher.sh && swap $ram/launcher.stock /launcher.sh
	[ -f $ram/uafsg.stock ] && ! busybox cmp -s $ram/uafsg.stock /usr/sbin/uafsg && swap $ram/uafsg.stock /usr/sbin/uafsg
	umount $screen 2>/dev/null
	rmmod pl_jetpipe 2>/dev/null
	errors
	say "OFF, stock player: $1"
	sync
	exit 0
}

# Leave service boots alone: firmware update, recovery, factory test.
[ -d $src ] || exit 0
for f in $base/*_FW $base/*_FW_key /mnt/SD1p1/SDCARD_FW_UPDATE; do
	[ -e "$f" ] && exit 0
done
for f in recovery testmode; do
	v=
	read v < $cw/$f
	[ "$v" = 0 ] || exit 0
done

# Count this start before trying anything; a good start sets it back to 0.
tries=0
[ -f $src/tries ] && read tries < $src/tries
case "$tries" in
0|1|2) ;;
*)
	echo "OFF, stock player: three starts did not finish; delete pljet/tries to try again" > $src/boot.txt
	exit 0
	;;
esac
if [ -f $src/trial ]; then
	mv $base/cowonegg.sh $src/cowonegg.done || exit 0
fi
echo $((tries + 1)) > $src/tries || exit 0
echo "start $((tries + 1))" > $src/boot.txt || exit 0
sync
exec 2>> /dev/shm/pljet.err

[ "$(uname -r)" = 3.4.35-tcc ] || undo "kernel differs"
md5sum -c $src/files.md5 > /dev/shm/pljet.md5 2>&1 || {
	grep -v ': OK' /dev/shm/pljet.md5 >> $src/boot.txt
	undo "a file differs"
}

mkdir -p $ram &&
	cp /launcher.sh $ram/launcher.stock &&
	cp /usr/sbin/uafsg $ram/uafsg.stock &&
	cp $src/uafsg $ram/uafsg.new &&
	cp $src/libpljet.so $src/pl_jetpipe.ko $src/look $src/guard $ram/ &&
	cp $src/dac_popup.swf $cover &&
	chmod 755 $ram/uafsg.stock $ram/uafsg.new $ram/libpljet.so || undo "no room in RAM"
[ -f $src/trial ] && : > $ram/trial

insmod $ram/pl_jetpipe.ko || undo "module refused"
i=0
while [ ! -c /dev/pl_jetpipe ] || [ ! -c /dev/pcmC1D0p ]; do
	[ $i -lt 30 ] || undo "no device nodes"
	sleep 0.1
	i=$((i + 1))
done

# This kernel refuses bind mounts whose source is on the root filesystem
# (graft_tree, MS_NOUSER), so the cover file sits on the tmpfs.
if mount -o bind $cover $screen && busybox cmp -s $cover $screen; then
	say "screen ON"
else
	umount $screen
	errors
	say "screen stock"
fi

sed 's|^\([[:space:]]*\)${LAUNCHER} ${LAUNCHER_UI}[[:space:]]*$|\1LD_PRELOAD=/pljet/libpljet.so ${LAUNCHER} ${LAUNCHER_UI}|' \
	/launcher.sh > $ram/launcher.new
[ "$(grep -c '^[[:space:]]*LD_PRELOAD=/pljet/libpljet.so ${LAUNCHER} ${LAUNCHER_UI}$' $ram/launcher.new)" = 1 ] &&
	sh -n $ram/launcher.new &&
	swap $ram/launcher.new /launcher.sh || undo "launcher differs"
swap $ram/uafsg.new /usr/sbin/uafsg || undo "uafsg not in place"
say "ON"
sync

# Runs from RAM so the user partition stays free for USB storage mode. In that mode the start
# can only be noted once the computer has given the partition back, so keep waiting for it,
# however long the player stays connected: every 30 s after the first two minutes.
cat > $ram/watch << 'END'
i=0
while :; do
	sleep 5
	[ $i -lt 24 ] || sleep 25
	if [ $i -ge 3 ] && [ "$(cat /sys/module/pl_jetpipe/parameters/reader)" = 1 ] &&
		grep -q ' /mnt/SD0p8 ' /proc/mounts; then
		echo 0 > /mnt/SD0p8/pljet/tries
		echo "player running" >> /mnt/SD0p8/pljet/boot.txt
		sync
		break
	fi
	i=$((i + 1))
done
[ -f /pljet/trial ] && sh /pljet/look boot
END
sh $ram/watch < /dev/null > /dev/null 2>&1 &
exit 0
