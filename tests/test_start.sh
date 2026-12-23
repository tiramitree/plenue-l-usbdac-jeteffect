#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# cowonegg.sh of ./package in a scratch folder, without QEMU: does it switch itself on, off and back?
# Run by dash with a busybox link for exactly the commands of the player's RAM disk. insmod, mount and
# the like are stand-ins. test_boot.py does the same with the player's own busybox.
# Needs dash, busybox and tools/unpack_firmware.py.
repo=$(cd "$(dirname "$0")/.." && pwd)
work=${PL_WORK:-$HOME/.cache/plenue-l-jeteffect}
command -v busybox > /dev/null && command -v dash > /dev/null || { echo "needs busybox and dash"; exit 1; }
w=$(mktemp -d); b=$w/base; p=$b/pljet
mkdir -p $w/bin $w/ram $w/shm $w/cw $w/par $w/root $b
find "$work/root" -type l -lname '*busybox*' | while read -r f; do ln -sf "$(command -v busybox)" "$w/bin/${f##*/}"; done
ln -sf "$(command -v busybox)" $w/bin/busybox
# not the whole computer's sync, which can take minutes
rm -f $w/bin/sync; printf '#!%s\n' "$(command -v dash)" > $w/bin/sync; chmod 755 $w/bin/sync
[ -e $w/bin/md5sum ] && [ ! -e $w/bin/cmp ] || { echo "RAM disk not unpacked"; exit 1; }
sh="env -i PATH=$w/bin $(command -v dash)"
new=$(md5sum < "$repo/package/pljet/dac_popup.swf")

fresh() {               # the player as after copying the package; $1: trial or every-boot
	rm -rf $b/* $w/ram/*
	cp -r "$repo/package/cowonegg.sh" "$repo/package/pljet" $b/
	rm -f $p/trial; [ "$1" != trial ] || echo x > $p/trial
	{
		cat << 'END'
insmod() { [ ! -f $FAIL ]; }
rmmod() { :; }
umount() { :; }
sync() { :; }
uname() { echo 3.4.35-tcc; }
mount() { cp "$3" "$4"; }
END
		sed -e "s|/mnt/SD0p8|$b|g; s|^ram=/pljet|ram=$w/ram|; s|/dev/shm|$w/shm|g; s|^screen=.*|screen=$w/screen|; s|^cw=.*|cw=$w/cw|" \
			-e "s|/launcher.sh|$w/root/launcher.sh|g; s|/usr/sbin/uafsg|$w/root/uafsg|g; s|/dev/pl_jetpipe|/dev/null|; s|/dev/pcmC1D0p|/dev/null|" \
			-e '/^sh $ram\/watch/d' $b/cowonegg.sh
	} | sed "s|\$FAIL|$w/fail|" > $w/start
	sed -n "s|/mnt/SD0p8|$b|p" $p/files.md5 > $w/sums && mv $w/sums $p/files.md5       # the system files are not here
}
boot() {                # $1: what this start is about, $2: on, stock or nothing
	printf 'LAUNCHER=x\n\t${LAUNCHER} ${LAUNCHER_UI}\n' > $w/root/launcher.sh
	cp $w/root/launcher.sh $w/launcher; echo stock > $w/root/uafsg; echo stock > $w/screen; rm -rf $w/ram/*
	[ ! -f $b/cowonegg.sh ] || $sh $w/start 2> $w/said
	got=stock
	if [ "$(md5sum < $w/screen)" = "$new" ] && grep -q '^ON' $p/boot.txt && grep -q 'LD_PRELOAD=/pljet/libpljet.so' $w/root/launcher.sh &&
		cmp -s $w/root/uafsg $p/uafsg; then got=on
	elif ! cmp -s $w/launcher $w/root/launcher.sh || [ "$(cat $w/root/uafsg)" != stock ]; then got="half changed"; fi
	echo "$1: $got"
	[ "$got" = "$2" ] && ! grep -s "not found" $w/said $w/shm/* $p/boot.txt || { echo "WRONG, expected $2"; cat $w/said $p/boot.txt; exit 1; }
}
echo 0 > $w/cw/recovery; echo 0 > $w/cw/testmode
fresh every-boot
boot "every boot, first" on
echo 0 > $p/tries; boot "every boot, second" on
boot "a start that did not finish before" on
boot "two that did not finish" on
boot "three that did not finish" stock
rm $p/tries; boot "tries deleted" on
echo 0 > $p/tries; : > $w/fail; boot "driver refused" stock; rm $w/fail
for f in dac_popup.swf libpljet.so pl_jetpipe.ko uafsg guard; do
	fresh every-boot; echo x >> $p/$f; boot "$f damaged" stock
done
fresh every-boot; rm $p/dac_popup.swf; boot "a file missing" stock
fresh every-boot; : > $b/PLENUE_L_FW; boot "firmware update waiting" stock
fresh every-boot; echo 1 > $w/cw/recovery; boot "recovery" stock; echo 0 > $w/cw/recovery
fresh trial; boot "one-boot trial, first start" on
[ ! -f $b/cowonegg.sh ] || { echo "WRONG, the trial did not retire"; exit 1; }
boot "one-boot trial, second start" stock

# The part that notes a good start, with time sped up. USB storage mode takes the drive away meanwhile.
fresh every-boot
# The stand-in sleep adds up the time asked for; with $w/later it gives the drive back once that much has passed.
rm $w/bin/sleep
cat > $w/bin/sleep << END
#!$(command -v dash)
read t < $w/slept; t=\$((t + \${1%.*})); echo \$t > $w/slept
if [ -f $w/later ]; then read l < $w/later; [ \$t -lt \$l ] || echo "/dev/mmcblk0p8 /mnt/SD0p8 vfat rw 0 0" > $w/mounts; fi
$(command -v sleep) 0.01
END
chmod 755 $w/bin/sleep; echo 0 > $w/slept
sed -n '/^cat > \$ram\/watch/,/^END$/p' $b/cowonegg.sh | sed '1d;$d' |
	sed "s|/proc/mounts|$w/mounts|; s|/sys/module/pl_jetpipe/parameters|$w/par|; s|\([ >]\)/mnt/SD0p8/pljet|\1$p|g; s|/pljet/trial|$w/trial|" > $w/watch
grep -q "$w/par/reader" $w/watch && grep -q "> $p/tries" $w/watch || { echo "watch script not recognised"; exit 1; }
there() { echo "/dev/mmcblk0p8 /mnt/SD0p8 vfat rw 0 0" > $w/mounts; }
good() { echo 1 > $p/tries; echo 0 > $w/slept; timeout 120 $sh $w/watch; echo "$1: tries $(cat $p/tries)"; [ "$(cat $p/tries)" = "$2" ] || { echo WRONG; exit 1; }; }
echo 1 > $w/par/reader; there; good "player running" 0
: > $w/mounts; echo 1 > $p/tries; $sh $w/watch & sleep 1
[ "$(cat $p/tries)" = 1 ] || { echo "WRONG, wrote while the computer had the drive"; exit 1; }
there; wait; echo "storage mode first, drive given back later: tries $(cat $p/tries)"; [ "$(cat $p/tries)" = 0 ] || exit 1
: > $w/mounts; echo 32400 > $w/later; good "storage mode for 9 hours, drive given back then" 0; rm $w/later
# It never gives up, so stop it after a while.
echo 0 > $w/par/reader; there; echo 1 > $p/tries; timeout 3 $sh $w/watch
echo "player never came up: tries $(cat $p/tries)"; [ "$(cat $p/tries)" = 1 ] || exit 1
rm -r $w
echo "all as expected"
