#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Test ./package, made by make_package.py before.
#
#   tests/run.sh           everything; needs tools/setup.sh and tools/build.sh
#   tests/run.sh screens   without QEMU and compilers: the start script and what runs the player's
#                          program. Needs tools/unpack_firmware.py, busybox, dash and the Python
#                          packages named in tools/setup.sh. About 4 minutes on 16 cores.
cd "$(dirname "$0")" || exit 1
export PL_WORK="${PL_WORK:-$HOME/.cache/plenue-l-jeteffect}" PYTHONDONTWRITEBYTECODE=1
export out="$PL_WORK/results"
rm -rf "$out"; mkdir -p "$out"
rm -f "$PL_WORK"/settings-*.cfg       # made anew by the first test

screens() { cat << END
effects
evening evening 0 cable cable 48000 6
evening evening 1 cable cable 48000 6
evening evening 2 cable button 48000 6
evening evening 3 cable cable 44100 2
evening evening 1 later button 48000 2
evening evening 1 cable cable 96000 6
evening long 4 2 100
evening pauses 1
evening pauses 4
evening pauses 13 24 80 2500
evening paused
evening lumps
evening restless 1 25
evening restless 2 25
evening restless 3 25
evening player
evening computer
evening storage
settings inout
settings eq 0
settings eq 1
settings eq 2
settings eq 3
settings effects
settings choose
settings wheel_after none
settings wheel_after settings
settings wheel_after editor
settings wheel_after editor_wheel
settings wheel_after system
settings wheel_after list
settings screen_off settings
settings screen_off editor
settings screen_off dac
settings screen_off settings 1
settings screen_off editor 1
settings screen_off dac 1
settings values
settings rows audio
settings rows display
settings rows timer
settings rows system 0 4
settings rows system 4 9
settings locked top 0 5
settings locked top 5 10
settings locked top 10 16
settings locked audio 0 5
settings locked audio 5 10
settings locked audio 10 16
settings locked display 0 5
settings locked display 5 10
settings locked display 10 16
settings locked timer 0 5
settings locked timer 5 10
settings locked timer 10 16
settings locked system 0 5
settings locked system 5 10
settings locked system 10 16
settings keys dac
settings keys menu
settings keys list
settings keys editor
settings keys dac 1
settings keys dac 2
settings keys dac 3
settings keys dark_dac
settings keys dark_settings
settings wheel_songs 0 2
settings wheel_songs 2 4
settings wheel_songs 4 6
settings storage
settings replug
settings names 0
settings names 1
settings names 3
settings monkey 1 30
settings monkey 2 30
settings monkey 3 30
settings monkey 4 30 tuned
settings monkey 5 30 tuned
settings monkey 6 30 tuned
END
}
run() { name=$(echo "$*" | tr ' /' '__'); "$@" > "$out/$name.txt" 2>&1; echo $? > "$out/$name.exit"; }

run sh test_start.sh &
if [ "$1" != screens ]; then
	run python3 test_repairs.py &
	run python3 test_boot.py &
	run sh test_jetpipe.sh address,undefined &
	run sh test_jetpipe.sh thread &
	wait
	run python3 test_player.py      # on its own: it keeps 12 processes busy
fi
# The first one writes a settings file the others start from. The long ones come next.
screens | head -n 1 | while read -r part args; do run python3 "test_$part.py" $args; done
screens | tail -n +2 | xargs -P "$(nproc)" -L 1 sh -c '
	part=$1; shift
	name=$(echo "test $part $*" | tr " " _)
	python3 "test_$part.py" "$@" > "$out/$name.txt" 2>&1; echo $? > "$out/$name.exit"' -
wait
bad=0
for f in "$out"/*.exit; do
	name=${f%.exit}
	[ "$(cat "$f")" = 0 ] && echo "ok    ${name##*/}" || { echo "FAIL  ${name##*/}, see $name.txt"; bad=1; }
done
exit $bad
