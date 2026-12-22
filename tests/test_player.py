# SPDX-License-Identifier: GPL-2.0-only
"""Run libpljet.so inside the real EmflashApp (QEMU user mode) and check the audio."""

import os
import random
import struct
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from math import log10, pi, cos, sin
from pathlib import Path

from paths import APP, PACKAGE, QEMU, ROOT, WORK as BUILD

WORK = BUILD / "test-player"
# Offsets in user_setting: the effect table, and the number of user slots in use.
EFFECTS_AT, SLOTS_AT = 0x20C, 0x3F64
S16, S24 = 2, 6


def run(data, rate, fmt, output, effect, plan="", direct=False, trim=None, feed=None, no_dac=False, enter=None, setting=None, slots=False, volume=None):
    work = WORK / str(threading.get_ident())
    work.mkdir(parents=True, exist_ok=True)
    (work / "in").write_bytes(data)
    env = {"TEST_IN": str(work / "in"), "TEST_OUT": str(work / "out"),
           "TEST_PLAN": f"{rate} {fmt} {output} {effect}{plan}",
           "LD_PRELOAD": f"{BUILD / 'build/player_stage.so'}:{PACKAGE / 'pljet/libpljet.so'}"}
    if direct:
        env["TEST_DIRECT"] = "1"
    if feed:
        env["TEST_FEED"] = feed
    if enter:
        env["TEST_ENTER"] = str(enter)
    if volume is not None:
        env["TEST_VOLUME"] = str(volume)
    if setting:
        env["TEST_SET"] = " ".join(f"{at}:{value}" for at, value in setting.items())
    if slots:
        env["TEST_SLOTS"] = str(work / "slots")
    if no_dac:
        env["TEST_NODAC"] = "1"
    if trim is not None:
        env["TEST_TRIM"] = str(trim)
    log = work / "log"
    log.unlink(missing_ok=True)
    env["TEST_LOG"] = str(log)
    cmd = [QEMU, "-L", str(ROOT)] + [x for k, v in env.items() for x in ("-E", f"{k}={v}")] + [str(APP)]
    done = subprocess.run(cmd, capture_output=True, text=True, timeout=60, env={"PATH": "/usr/bin"})
    if done.returncode:
        raise SystemExit(f"exit {done.returncode}\n{done.stdout[-800:]}\n{done.stderr[-800:]}\n{log.read_text() if log.exists() else ''}")
    if slots:
        words = struct.unpack("<703i", (work / "slots").read_bytes())
        return [words[i * 39:i * 39 + 39] for i in range(18)], words[702]
    return (work / "out").read_bytes(), done.stderr, log.read_text() if log.exists() else ""


def noise(frames, fmt, seed=1, level=0.1):
    rnd = random.Random(seed)
    peak = (1 << (15 if fmt == S16 else 23)) * level
    values = [int(rnd.uniform(-peak, peak)) for _ in range(frames * 2)]
    # g_audio leaves the top byte of 24-bit samples at zero.
    return struct.pack(f"<{frames*2}h", *values) if fmt == S16 else struct.pack(f"<{frames*2}I", *(v & 0xFFFFFF for v in values))


def tone(frames, rate, left_hz, right_hz, level=0.1):
    peak = level * 32767
    return struct.pack(f"<{frames*2}h", *(int(peak * sin(2 * pi * f * i / rate)) for i in range(frames) for f in (left_hz, right_hz)))


def level(samples, rate, hz):
    re = sum(x * cos(2 * pi * hz * i / rate) for i, x in enumerate(samples))
    im = sum(x * sin(2 * pi * hz * i / rate) for i, x in enumerate(samples))
    return 2 * (re * re + im * im) ** 0.5 / len(samples)


def sides(out):
    values = struct.unpack(f"<{len(out)//4}i", out)
    return values[0::2], values[1::2]


BLOCK = 1024


def bit_exact():
    want = struct.unpack(f"<{BLOCK*16}h", noise(BLOCK * 8, S16))
    out, err, log = run(noise(BLOCK * 8, S16), 44100, S16, 1, 16)
    assert struct.unpack(f"<{BLOCK*16}i", out) == tuple(v * 256 for v in want)
    want = struct.unpack(f"<{BLOCK*16}I", noise(BLOCK * 8, S24))
    out, _, _ = run(noise(BLOCK * 8, S24), 48000, S24, 2, 16)
    assert struct.unpack(f"<{BLOCK*16}I", out) == tuple(v | 0xFF000000 if v & 0x800000 else v for v in want)
    assert "cleared" in err
    return "Normal: 16 and 24-bit output is the input, bit for bit\n  " + log.strip().replace("\n", "\n  ")


def same_as_player(rate):
    for fmt in (S16, S24):
        data = noise(BLOCK * 12, fmt, rate)
        for output in (1, 2, 4):
            a = run(data, rate, fmt, output, 27, f"+{BLOCK*6}:33")[0]
            b = run(data, rate, fmt, output, 27, f"+{BLOCK*6}:33", direct=True)[0]
            assert len(a) == BLOCK * 12 * 8 and a == b, (rate, fmt, output)
            assert max(map(abs, sides(a[BLOCK*8*3:])[0])) > 1 << 18, "silent"
    return f"{rate} Hz: Classic, switched mid-stream, equals the player's own processing (16/24-bit, 3.5 mm, optical, balanced)"


def response(item):
    name, effect = item
    gains = []
    for hz in (100, 1000, 10000):
        out, _, _ = run(tone(BLOCK * 24, 44100, hz, hz), 44100, S16, 1, effect)
        gains.append(20 * log10(level(sides(out)[0][BLOCK * 14:], 44100, hz) / (0.1 * 32767 * 256)))
    return name, tuple(round(g, 1) for g in gains)


def sides_kept():
    trims = []
    for output in (1, 2, 4):
        out, _, _ = run(tone(BLOCK * 24, 44100, 1000, 3000), 44100, S16, output, 27)
        first, second = (s[BLOCK * 14:] for s in sides(out))
        assert level(first, 44100, 1000) > 20 * level(first, 44100, 3000)
        assert level(second, 44100, 3000) > 20 * level(second, 44100, 1000)
    # The factory trim turns down one side; it must be the side the player itself turns down.
    data = tone(BLOCK * 24, 44100, 1000, 1000)
    for trim in (-20, 20):
        gains = []
        for direct in (False, True):
            out, _, _ = run(data, 44100, S16, 1, 16, direct=direct, trim=trim)
            gains.append([round(20 * log10(level(s[BLOCK * 14:], 44100, 1000) / (0.1 * 32767 * 256)), 2) for s in sides(out)])
        assert gains[0] == gains[1] and abs(gains[0][0] - gains[0][1]) > 0.5, gains
        trims.append(f"{trim}: {gains[0][0]:+.1f}/{gains[0][1]:+.1f} dB")
    return "Left and right stay on their own sides on every output; factory trim (left/right) " + ", ".join(trims)


def frames_of(data):
    return [data[i:i + 8] for i in range(0, len(data), 8) if any(data[i:i + 8])]


def saved_effect_kept():
    """Entering DAC mode after the stream has begun must leave the saved effect on."""
    data = noise(BLOCK * 30, S16, 11)
    for effect in (17, 27, 39, 49):
        plain = run(data, 44100, S16, 1, effect)[0]
        entered = run(data, 44100, S16, 1, effect, enter=BLOCK * 8)[0]
        # The player clears its filters on every change, so compare the sound, not the samples.
        a, b, dry = ([sum(x * x for x in sides(d[BLOCK * 8 * k:BLOCK * 8 * (k + 1)])[0]) ** 0.5 for k in range(16, 28)]
                     for d in (plain, entered, run(data, 44100, S16, 1, 16)[0]))
        off = max(abs(20 * log10(x / y)) for x, y in zip(a, b))
        effect_size = min(abs(20 * log10(x / y)) for x, y in zip(a, dry))
        assert off < 0.35 or effect == 49 and off < 1.5, f"effect {effect}: {off:.1f} dB off after DAC mode is entered"
        assert effect in (49,) or effect_size > 1, (effect, effect_size)
    return "Entering DAC mode keeps the saved effect (BBE, Classic, X-Bass, Reverb Hall)"


def headroom():
    """What the player takes off the signal is what it adds to the DAC volume."""
    lines = []
    data = tone(BLOCK * 24, 44100, 1000, 1000, 0.02)
    for name, effect in (("Normal", 16), ("BBE ViVA", 18), ("BBE Headphone", 22), ("Classic", 27), ("X-Bass", 39), ("Full Body", 0)):
        plain = run(data, 44100, S16, 1, effect)[0]
        cut, err, _ = run(data, 44100, S16, 1, effect, volume=65)
        a, b = (level(sides(o)[0][BLOCK * 14:], 44100, 1000) for o in (plain, cut))
        up = float(err.split("raised ")[1].split()[0])
        assert abs(20 * log10(a / b) - up) < 0.1, (name, 20 * log10(a / b), up)
        lines.append(f"{name} {up:.0f}")
    return "Headroom taken off the signal = DAC volume added (dB): " + ", ".join(lines)


def user_slots():
    empty, count = run(noise(BLOCK * 4, S16), 44100, S16, 1, 16, direct=True, slots=True)
    assert count == 4 and len(set(empty[:16])) == 1, "test settings are not the ones expected"
    filled, count = run(noise(BLOCK * 4, S16), 44100, S16, 1, 16, slots=True)
    assert count == 6 and len(set(filled[:6])) == 6 and empty[0] not in filled[:6] and filled[6:] == empty[6:], count
    own = {EFFECTS_AT + 156 + 24: 15, SLOTS_AT: 2}
    kept, count = run(noise(BLOCK * 4, S16), 44100, S16, 1, 16, setting=own, slots=True)
    assert kept[1][6] == 15 and kept[1][:6] == empty[1][:6] and kept[0] == filled[0] and count == 8, (kept[1], count)
    # A tuned effect saved as the current one sounds from the first block.
    data = noise(BLOCK * 12, S16, 2)
    first = run(data, 44100, S16, 1, 0)[0]
    own = {EFFECTS_AT + 4 * i: v for i, v in enumerate(filled[0])}
    assert first == run(data, 44100, S16, 1, 0, direct=True, setting=own)[0] != run(data, 44100, S16, 1, 16)[0]
    return "Six tuned effects go into empty user slots, a slot the user has set stays, slot count 4 -> 6"


def pauses():
    data = noise(BLOCK * 60, S24, 3)
    want = [bytes(8) if not any(f) else f for f in (data[i:i + 8] for i in range(0, len(data), 8))]
    want = [struct.pack("<2I", *(v | 0xFF000000 if v & 0x800000 else v for v in struct.unpack("<2I", f))) for f in want if any(f)]
    out, err, log = run(data, 44100, S24, 1, 16, feed=f"0 {BLOCK*20+300} 400 {BLOCK*40+77} 4000 0 0 0")
    got = frames_of(out)
    # Only the unfinished block at the very end of the USB stream may be missing.
    assert got == want[:len(got)] and len(want) - len(got) < BLOCK, (len(got), len(want), err, log)
    assert "ran empty 0" in err and "errors 0" in log and "dac opens 2" in err, (err, log)
    out, err, _ = run(data, 44100, S24, 1, 49, feed=f"0 {BLOCK*20} 4000 0 0 0 0 0")
    tail = sides(out[BLOCK * 20 * 8:BLOCK * 60 * 8])[0]
    loud = [max(map(abs, tail[i:i + BLOCK])) for i in range(0, BLOCK * 30, BLOCK)]
    assert loud[0] > 1000, loud
    return f"Pause 0.4 s and 4 s, then resume: every sample arrives once and in order; {err.strip().splitlines()[-1]}"


def format_change():
    first, second = noise(BLOCK * 20, S16, 5), noise(BLOCK * 20, S16, 6)
    out, err, log = run(first + second, 44100, S16, 1, 16, feed=f"0 0 0 0 0 {BLOCK*20} 96000 {S16}")
    want = struct.unpack(f"<{BLOCK*80}h", first + second)
    want = frames_of(struct.pack(f"<{BLOCK*80}i", *(v * 256 for v in want)))
    assert frames_of(out) == want and "start 96000" in log and "ran empty 0" in err, (err, log)
    return "44.1 kHz -> 96 kHz: DAC reopens at the new rate, nothing lost"


def steady():
    """At USB DAC mode's own buffer limits and g_audio's block size, nothing is added, lost or late."""
    lines = []
    for rate, fmt, blocks in ((44100, S16, 240), (48000, S24, 240), (96000, S24, 320), (192000, S16, 480)):
        data = noise(BLOCK * 24, fmt, rate) * (blocks // 24)
        out, err, log = run(data, rate, fmt, 1, 16, feed="0 0 0 0 0 0 0 0")
        width = 2 if fmt == S16 else 4
        values = struct.unpack(f"<{len(data)//width}{'h' if fmt == S16 else 'I'}", data)
        want = struct.pack(f"<{len(values)}i", *((v * 256 if fmt == S16 else v - ((v & 0x800000) << 1)) for v in values))
        lead = (len(out) - len(want)) // 8
        assert not any(out[:lead * 8]) and out[lead * 8:] == want, (rate, fmt, len(out), len(want), log)
        assert "ran empty 0" in err and "padded 0 skipped 0" in log and lead <= 6144, (rate, err, log)
        lines.append(f"  {rate} Hz {16 if fmt == S16 else 24}-bit, {blocks * BLOCK / rate:.1f} s: {1000 * lead / rate:.0f} ms of silence first, then unbroken; {err.strip().splitlines()[-1].split(', ', 2)[2]}")
    return "Steady playback:\n" + "\n".join(lines)


def dac_busy():
    data = noise(BLOCK * 24, S24, 8) * 10
    out, err, log = run(data, 48000, S24, 1, 16, feed="0 0 0 0 0 0 0 0", no_dac=True)
    assert not out and "audio dropped" in log and log.count("\n") < 8, log
    return "DAC cannot be opened: all USB audio is still taken from the pipe, one line logged"


def clocks():
    lines = []
    for ppm, rate in ((-10000, 44100), (10000, 44100), (-10000, 192000)):
        song = noise(BLOCK * 160, S16, 7)
        gap = bytes(BLOCK * 4 * 60)
        fixed = run((song + gap) * 5, rate, S16, 1, 16, feed=f"{ppm} 0 0 0 0 0 0 0")
        assert "ran empty 0" in fixed[1], fixed[1]
        lines.append(f"  host {ppm/1e4:+.0f} %, {rate} Hz: {fixed[1].strip().splitlines()[-1]}")
    plain = run(noise(BLOCK * 1100, S16, 7), 44100, S16, 1, 16, feed="-10000 0 0 0 0 0 0 0")
    assert "ran empty 0" in plain[1] and "padded 0" not in plain[2].strip().splitlines()[-1], plain[1] + plain[2]
    return "Clock error 200x worse than real, silence between songs takes it up:\n" + "\n".join(lines) + \
        f"\n  without any silence, short gaps are inserted instead: {plain[2].strip().splitlines()[-1].split(' ', 1)[1]}"


EFFECTS = (("Normal", 16), ("BBE", 17), ("Classic", 27), ("Metal", 35), ("X-Bass", 39), ("Reverb Hall", 49), ("Chorus 1", 60))


def main():
    with ThreadPoolExecutor(12) as pool:
        jobs = [pool.submit(f, *a) for f, a in [(bit_exact, ())] + [(same_as_player, (r,)) for r in (44100, 48000, 96000, 192000)]
                + [(steady, ()), (dac_busy, ()), (sides_kept, ()), (saved_effect_kept, ()), (user_slots, ()), (headroom, ()), (pauses, ()), (format_change, ()), (clocks, ())]]
        curves = list(pool.map(response, EFFECTS))
        failed = 0
        for job in jobs:
            try:
                print(job.result())
            except AssertionError as e:
                failed += 1
                print("FAILED", str(e)[:900])
    for name, g in curves:
        print(f"{name:12s} 100 Hz {g[0]:+5.1f} dB  1 kHz {g[1]:+5.1f} dB  10 kHz {g[2]:+5.1f} dB")
    assert len({g for _, g in curves}) == len(curves)
    return failed


if __name__ == "__main__":
    raise SystemExit(main())
