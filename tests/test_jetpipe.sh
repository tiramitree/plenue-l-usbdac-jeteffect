#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Build and run test_jetpipe.c with functions cut from the PL kernel source.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
PL_WORK=${PL_WORK:-$HOME/.cache/plenue-l-jeteffect}
src=$PL_WORK/tcc893x/kernel
mode=${1:-address,undefined}
work=$PL_WORK/test-jetpipe-${mode%%,*}
rm -rf "$work"; mkdir -p "$work/linux" "$work/sound"
for h in fs miscdevice module mutex sched uaccess wait workqueue ioctl types; do : > "$work/linux/$h.h"; done
for h in core initval pcm pcm_params; do : > "$work/sound/$h.h"; done
cut_fn() { awk -v s="$1" 'index($0,s)==1{p=1} p{print} p&&/^}/{exit}' "$2"; }
{
  cut_fn 'static inline snd_pcm_uframes_t snd_pcm_playback_avail' "$src/include/sound/pcm.h" | sed 's/^static inline/static/'
  cut_fn 'static inline snd_pcm_sframes_t snd_pcm_playback_hw_avail' "$src/include/sound/pcm.h"
  for f in 'int snd_pcm_update_state' 'static int snd_pcm_update_hw_ptr0' 'int snd_pcm_update_hw_ptr(' \
           'void snd_pcm_period_elapsed' 'static int pcm_sanity_check' 'static int snd_pcm_lib_write_transfer' \
           'static snd_pcm_sframes_t snd_pcm_lib_write1' 'snd_pcm_sframes_t snd_pcm_lib_write('; do
    cut_fn "$f" "$src/sound/core/pcm_lib.c"; done
} > "$work/pcm_functions.inc"
sed -i '/^#include <linux\/\|^#include <sound\//d' "$work/pcm_functions.inc"
cp "$here/../src/pl_jetpipe.c" "$here/../src/pl_jetpipe.h" "$here/test_jetpipe.c" "$work/"
gcc -O1 -g -pthread -fsanitize="$mode" -Wno-format -I"$work" "$work/test_jetpipe.c" -o "$work/run"
export ASAN_OPTIONS=detect_leaks=0
n=1
while [ $n -le 12 ]; do
    ( timeout 30 setarch -R "$work/run" > "$work/out$n" 2>&1 || echo "FAILED $?" >> "$work/out$n" ) &
    n=$((n + 1))
done
wait
cat "$work/out1"
echo "clean runs: $(grep -L FAILED "$work"/out* | wc -l) of 12"
! grep -l FAILED "$work"/out*
