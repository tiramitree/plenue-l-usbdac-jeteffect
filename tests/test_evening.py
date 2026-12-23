# SPDX-License-Identifier: GPL-2.0-only
"""Whole evenings with the player as a USB DAC, every link at once: python3 test_evening.py PART [arguments]

The files of package/: switched on in the player's own order, 'USB DAC' touched, music coming in over USB, taken by
the thread of libpljet, through the player's sound code to the DAC, while the screens are used by touch, wheel and
buttons. What is heard is what leaves the DAC buffer times the DAC volume at that moment. The DAC buffer and the
waiting for USB audio follow the kernel's rules, see alsa() and world(). Left out: the kernel driver itself, the
scripts, the ALSA library and the chips. Nothing is played aloud.
"""
import array
import math
import os
import random
import struct
import sys
import tempfile
from pathlib import Path

import player_vm
from player_screen import *
from player_vm import Machine
from elftools.elf.elffile import ELFFile
from unicorn.arm_const import *

MIXER_OPEN = 0xDA3B98 + 0x204
# snd_pcm_ entries of EmflashApp used while its sound part is set up, and system()
ALSA = (0x140DC, 0x1455C, 0x13ECC, 0x14988, 0x13D7C, 0x13F38, 0x14388, 0x145BC, 0x143A0, 0x142EC, 0x13C2C, 0x140E8, 0x13E90, 0x144B4, 0x14244,
        0x14664, 0x13CEC, 0x14280, 0x149C4, 0x14010, 0x14394, 0x14A30, 0x14580, 0x13DC4, 0x14574, 0x14874, 0x13EE4)
SYSTEM = 0x14304
# what libpljet calls in the ALSA library
ALSA_CALLS = ("snd_pcm_open snd_pcm_close snd_pcm_hw_params_malloc snd_pcm_sw_params_malloc snd_pcm_hw_params_free snd_pcm_sw_params_free "
              "snd_pcm_hw_params_any snd_pcm_hw_params_set_access snd_pcm_hw_params_set_format snd_pcm_hw_params_set_channels "
              "snd_pcm_hw_params_set_rate snd_pcm_hw_params_set_period_size snd_pcm_hw_params_set_buffer_size snd_pcm_hw_params "
              "snd_pcm_sw_params_current snd_pcm_sw_params_set_start_threshold snd_pcm_sw_params snd_pcm_prepare snd_pcm_writei "
              "snd_pcm_recover snd_pcm_hwsync snd_pcm_avail_update snd_pcm_drop").split()
WAIT = object()
STEP = 10_000_000           # the sound side is moved on in steps of 10 ms, in the pause tests 5 ms
TICK = 10_000_000           # a jiffy of the player's kernel
BUFFER, PERIOD = 8192, 2048     # frames, see DAC_FRAMES and DAC_PERIOD in pljet.c
# K weighting of BS.1770
K = ((1.53512485958697, -2.69169618940638, 1.19839281085285, -1.69065929318241, 0.73248077421585), (1, -2, 1, -1.99004745483398, 0.99007225036621))
NAMES = {**dict(enumerate(EFFECTS)), 16: "Normal", 17: "BBE"}


class Player(Machine):
    """The player's program with one real second thread, the one libpljet starts."""
    thread = pending = lib_asound = None
    inside = False

    def syscall(self, nr, a):
        if nr == 120 and self.thread is None and not hasattr(self, "stack"):       # before main(): libpljet's own
            keep = self.mu.context_save()
            self.mu.reg_write(UC_ARM_REG_R0, 0)
            self.mu.reg_write(UC_ARM_REG_SP, a[1])
            self.mu.reg_write(UC_ARM_REG_C13_C0_3, a[3])
            self.thread, self.tls_there = self.mu.context_save(), a[3]
            self.pc = self.mu.reg_read(UC_ARM_REG_PC)
            self.mu.context_restore(keep)
            self.mu.mem_write(a[2], struct.pack("<I", 101))
            return 101
        r = super().syscall(nr, a)
        if nr in (5, 322) and self.lib_asound is None:
            self.opened = self.text(a[nr == 322]), r
        if nr == 192 and self.lib_asound is None and not a[3] & 0x20 and self.opened[1] == a[4] and "libasound" in self.opened[0]:
            self.lib_asound = r
        return r

    def on_intr(self, mu, no, _):
        if not self.inside or no != 2:
            return super().on_intr(mu, no, _)
        nr, a = mu.reg_read(UC_ARM_REG_R7), [mu.reg_read(r) for r in player_vm.R]
        r = self.world(nr, a)
        if r is WAIT:
            self.pending, self.pc = (nr, a), mu.reg_read(UC_ARM_REG_PC)
            mu.emu_stop()
        else:
            mu.reg_write(UC_ARM_REG_R0, r & 0xFFFFFFFF)

    def turn(self):
        """Let the sound thread go on until it has to wait again."""
        if self.pending:
            r = self.world(*self.pending)
            if r is WAIT:
                return
        mu, here, tls = self.mu, self.mu.context_save(), bytes(self.mu.mem_read(0xFFFF0FF0, 4))
        mu.context_restore(self.thread)
        mu.mem_write(0xFFFF0FF0, struct.pack("<I", self.tls_there))
        if self.pending:
            mu.reg_write(UC_ARM_REG_R0, r & 0xFFFFFFFF)
            self.pending = None
        self.inside = True
        try:
            self.run(self.pc, player_vm.RETURN)
        finally:
            self.inside = False
        assert self.pending, "the sound thread ended"
        self.thread = mu.context_save()
        mu.context_restore(here)
        mu.mem_write(0xFFFF0FF0, tls)


def noise(n, level=-22, seed=5):
    """Pink from about 30 Hz (Kellet's filter), side 8 dB under mid. Stereo s16 values, peaks cut at full scale."""
    r, out = random.Random(seed), []
    for _ in range(2):
        b, h, low, seq = [0.0] * 6, 0.0, 0.0, []
        for _ in range(n):
            w = r.gauss(0, 1)
            for i, (p, g) in enumerate(((0.99886, 0.0555179), (0.99332, 0.0750759), (0.96900, 0.1538520), (0.86650, 0.3104856), (0.55000, 0.5329522), (-0.7616, -0.0168980))):
                b[i] = p * b[i] + g * w
            v = sum(b) + h + w * 0.5362
            h = w * 0.115926
            low += 0.004 * (v - low)
            seq.append(v - low)
        out.append(seq)
    m, s = out
    k = 0.4 * math.sqrt(sum(v * v for v in m) / sum(v * v for v in s))
    x = [v for a, b in zip(m, s) for v in (a + k * b, a - k * b)]
    k = 32768 * 10 ** (level / 20) / math.sqrt(sum(v * v for v in x) / len(x))
    return [max(-32768, min(32767, round(v * k))) for v in x]


def loud(x):
    total = 0
    for c in (0, 1):
        y = [v / 8388608 for v in x[c::2]]
        for b0, b1, b2, a1, a2 in K:
            x1 = x2 = y1 = y2 = 0.0
            z = []
            for v in y:
                w = b0 * v + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
                x2, x1, y2, y1 = x1, v, y1, w
                z.append(w)
            y = z
        total += sum(v * v for v in y[4096:])
    return 10 * math.log10(total)


def stream(b, rate=48000):
    b.m.poke(0x109D95C, rate)
    b.m.call(0x93510, rate, 1)
    b.m.call(0x92E50, b.m.call(0x872C4), 1, 1, 1)
    b.at = b.m.mmap(8192)


def through(b, pcm, rate=48000):
    out = array.array("i")
    for k in range(0, len(pcm), 2048):
        b.m.mu.mem_write(b.at, struct.pack("<2048i", *pcm[k:k + 2048]))
        assert b.m.call(0x4F318, rate, 24, b.at, 8192) == 1
        out.frombytes(bytes(b.m.mu.mem_read(b.at, 8192)))
    return out


def music(seconds, rate, level=-15, seed=3):
    """Something like a song: pink noise with a beat, loud and quiet bars, nearly in mono. s24 stereo as bytes."""
    r, n = random.Random(seed), int(seconds * rate)
    b0 = b1 = b2 = 0.0
    out = []
    for i in range(n):
        w = r.gauss(0, 1)
        b0, b1, b2 = 0.99765 * b0 + w * 0.0990460, 0.96300 * b1 + w * 0.2965164, 0.57000 * b2 + w * 1.0526913
        v = (b0 + b1 + b2 + w * 0.1848) * (1.2 if i * 4 // rate % 2 else 0.8)
        out += [v + 0.15 * w, v - 0.15 * w]
    k = 10 ** (level / 20) / math.sqrt(sum(v * v for v in out) / len(out))
    top = (1 << 23) - 1
    return array.array("i", [max(-top, min(top, round(v * k * top))) for v in out])


class Evening:
    """The player with its screen, its sound thread, a phone and the DAC."""
    preload = "/pljet/libpljet.so"

    def __init__(self, cfg, cable=True, rate=48000, fmt=6, lib=PACKAGE / "pljet/libpljet.so", swf=SWF):
        self.dir = tempfile.TemporaryDirectory()
        self.cable = Path(self.dir.name) / "cable"
        self.plug(cable)
        jack, none = Path(self.dir.name) / "jack", Path(self.dir.name) / "none"
        jack.write_text("1\n")
        none.write_text("0\n")
        extra = [("/sys/class/switch/earphone/state", jack), ("/sys/class/mmc_host/mmc1/device/sd_attach", none), ("/sys/class/power_supply/ac/online", none),
                 ("/sys/devices/virtual/detect_pin/cw_ioctl/detect", self.cable), ("/sys/devices/virtual/power_supply/charger/usb_status", self.cable),
                 ("/dev/pl_jetpipe", "dev:pl_jetpipe"), ("/pljet/libpljet.so", lib)]
        self.s = s = Screen(swf, cfg, extra=extra, start=False, preload=self.preload, machine=Player)
        self.m = m = s.m
        self.logfile = s.work / "shm/pljet.log"
        self.said, self.touched = [], []
        s.touched = self.touched
        s.words = lambda: s.setting(0, WORDS)
        s.effect = lambda i: s.setting(TABLE * 4 + i * 156, 39)
        (s.work / "nand1/system_setting.cfg.bk").write_bytes(bytes(32000))
        # phone and DAC
        self.rate, self.fmt, self.playing, self.usb, self.gen = rate, fmt, False, False, 0
        self.song, self.pos, self.came, self.now = {}, 0, 0.0, m.clock
        self.xruns, self.dac_rate, self.heard, self.opens = 0, 0, [], 0
        self.stop_dac("closed")
        m.world = self.world
        self.stubs()
        self.log = []
        for a in (*ALSA, SYSTEM):
            m.mu.mem_write(a, struct.pack("<2I", 0xE3A00000 | (a == SYSTEM), 0xE12FFF1E))
        m.mu.hook_add(UC_HOOK_CODE, lambda mu, *a: self.command(m.text(mu.reg_read(UC_ARM_REG_R0))), None, SYSTEM, SYSTEM)
        self.off = []
        off = m.sym["HAL_Set_System_Poweroff"]
        m.mu.hook_add(UC_HOOK_CODE, lambda *a: self.off.append(1), None, off, off)
        for n in ("HAL_Set_System_Poweroff", "set_mixer", "HAL_Set_LCD_Backlight", "setting_SetupFactoryMode", "cw_gapless_snd_drv_clear_and_prepare",
                  "cw_gapless_buf_thread_create", "audio_dec_omx_init", "SCN_LYRICS_init", "HAL_Set_System_WatchDog", "Deinit_CW_Hardware"):
            m.patch_return(n, 0)
        self.rails = True             # both TPS65130 supplies of the output stage, as the 1.40 kernel drives them
        m.on_ioctl = self.powered
        at = m.sym["set_mixer"]
        m.mu.hook_add(UC_HOOK_CODE, lambda mu, *a: self.log.append((m.text(mu.reg_read(UC_ARM_REG_R0)), mu.reg_read(UC_ARM_REG_R1))), None, at, at)
        # With the screen off the player calls SCN_MUSIC_process_KeyAudPlay, which returns at once (test_settings.py keys
        # dark_dac); if it did play, one of the others would show.
        for name in set(HARMFUL + PLAYS) - {"SCN_MUSIC_process_KeyAudPlay"}:
            for n, a in m.sym.items():
                if n.split("@")[0] == name and a not in (SYSTEM, off):
                    m.mu.hook_add(UC_HOOK_CODE, lambda mu, a, size, n: self.touched.append(n), n, a, a)
        m.mu.ctl_flush_tb()

    def plug(self, there):
        self.cable.write_text("1\n" if there else "0\n")

    def powered(self, f, req, arg):
        """cw_ioctl: 0x60 (FPOWEROFF) switches both supplies off; only 0x49 and 0x4f with 1 bring them back."""
        n = req & 0xFFFF
        if n == 0x60:
            self.rails = False
        elif n in (0x49, 0x4F) and self.m.i32(arg) == 1:
            self.rails = True
        return self.switch(f, req, arg)

    def switch(self, f, req, arg):
        if 0x3A <= req & 0xFFFF <= 0x62 and req & 0xFFFF != 0x44:
            self.log.append((hex(req), self.m.i32(arg)))
        return 0

    def look(self, n=1):
        """The player's cable watch, every half second."""
        for _ in range(n):
            self.m.clock += 500_000_000
            self.m.call("storage_dev_handler", 0xDA5390)

    def stubs(self):
        """ALSA entries become calls out of the emulator; r7 is kept."""
        with open(self.m.local("/usr/lib/libasound.so.2") if os.path.exists(self.m.local("/usr/lib/libasound.so.2") or "") else self.m.local("/lib/libasound.so.2"), "rb") as f:
            at = {s.name: s["st_value"] for s in ELFFile(f).get_section_by_name(".dynsym").iter_symbols()}
        room = self.m.mmap(4096)
        for i, n in enumerate(ALSA_CALLS):
            here, there = self.m.lib_asound + at[n], room + 20 * i
            assert abs(there - here) < 1 << 25
            self.m.mu.mem_write(there, struct.pack("<5I", 0xE52D7004, 0xE3007800 | i, 0xEF000000, 0xE49D7004, 0xE12FFF1E))
            self.m.mu.mem_write(here, struct.pack("<I", 0xEA000000 | (there - here - 8) // 4 & 0xFFFFFF))

    # ---- what the sound thread sees
    def world(self, nr, a):
        m = self.m
        if nr == 54:
            if a[1] & 0xFF == 1:
                self.seen = self.gen
                m.mu.mem_write(a[2], struct.pack("<7I", self.gen, self.usb and self.playing, self.rate, self.fmt, 2, 0, 0))
                return 0
            return 0 if self.usb and self.playing and (self.came >= 1 or self.gen != self.seen) else WAIT
        if nr == 3:
            if not (self.usb and self.playing) or self.gen != self.seen:
                self.seen, self.until = self.gen, None
                return -32
            size = 8 if self.fmt == 6 else 4
            if self.came < a[2] // size:    # jp_read() waits for all of it, but not past the second tick
                self.until = self.until or self.now // TICK * TICK + 2 * TICK
                if self.now < self.until:
                    return WAIT
            self.until = None
            n = min(a[2] // size, int(self.came))
            if not n:
                return 0
            self.came -= n
            if self.rate not in self.song:
                self.song[self.rate] = music(2, self.rate)
            song = self.song[self.rate]
            part = array.array("i")
            while len(part) < 2 * n:
                part += song[self.pos:self.pos + 2 * n - len(part)]
                self.pos = (self.pos + 2 * n) % len(song) if self.pos + 2 * n < len(song) else 0
            if self.quiet:
                part = array.array("i", bytes(8 * n))
            m.mu.mem_write(a[1], part.tobytes() if size == 8 else array.array("h", [v >> 8 for v in part]).tobytes())
            return n * size
        if nr >= 0x800 and nr < 0x800 + len(ALSA_CALLS):
            return self.alsa(ALSA_CALLS[nr - 0x800], a)
        if nr in (162, 265):
            if self.waited is None:
                self.waited = self.now
            s, n = struct.unpack("<II", m.mu.mem_read(a[0] if nr == 162 else a[2], 8))
            if self.now - self.waited < s * 10**9 + n:
                return WAIT
            self.waited = None
            return 0
        return Machine.syscall(m, nr, a)

    waited, until, seen, quiet = None, None, 0, False

    def alsa(self, name, a):
        """One call, with the buffer as in Linux 3.4.35 (snd_pcm_lib_write1, snd_pcm_update_hw_ptr0) and the driver
        of firmware 1.40: only hw_params sets the DMA back to the start of the buffer. After drop, prepare or an
        interruption it goes on from where it was, while ALSA counts from 0."""
        m = self.m
        if name == "snd_pcm_open" or name.endswith("_malloc"):
            m.mu.mem_write(a[0], struct.pack("<I", 0x1000))
        elif name == "snd_pcm_hw_params_set_rate":
            self.dac_rate = a[2]
        elif name in ("snd_pcm_hw_params_set_buffer_size", "snd_pcm_hw_params_set_period_size"):
            assert a[2] == (BUFFER if "buffer" in name else PERIOD)
        elif name == "snd_pcm_sw_params_set_start_threshold":
            self.threshold = a[2]
        elif name == "snd_pcm_hw_params":
            self.dma, self.opens = 0, self.opens + 1
        elif name in ("snd_pcm_prepare", "snd_pcm_recover"):
            self.stop_dac("prepared")
            self.put = self.got = self.lap = 0
        elif name in ("snd_pcm_drop", "snd_pcm_close"):
            self.stop_dac("closed")
        elif name in ("snd_pcm_hwsync", "snd_pcm_avail_update", "snd_pcm_writei"):
            assert self.state != "closed"
            if self.state == "running":
                self.look_dma()
            if self.state == "interrupted":
                self.xruns += name == "snd_pcm_writei"
                return -32
            room = self.got + BUFFER - self.put
            if name != "snd_pcm_writei":
                return room if name == "snd_pcm_avail_update" else 0
            n = min(a[2], room)
            if not n:
                return WAIT
            at = 2 * (self.put % BUFFER)
            x = array.array("i", bytes(m.mu.mem_read(a[1], 8 * n)))
            k = len(self.ring) - at
            self.ring[at:at + len(x)] = x[:k]
            self.ring[:len(x[k:])] = x[k:]
            self.put += n
            if self.state == "prepared" and self.put - self.got >= self.threshold:
                self.state = "running"
            return n
        return 0

    def stop_dac(self, state):
        self.state, self.ring = state, array.array("i", bytes(8 * BUFFER))

    def look_dma(self):
        """ALSA reads the place of the DMA and takes a smaller one than before for the next lap."""
        if self.lap + self.dma < self.got:
            self.lap += BUFFER
        self.got = self.lap + self.dma
        if self.got >= self.put:
            self.stop_dac("interrupted")

    dma, threshold, part, tape, least = 0, 0, 0.0, None, BUFFER
    hold = False                # the phone keeps the connection open and sends nothing
    late, burst = 0.0, 10       # the phone's audio arrives in lumps of this many ms

    def sound(self):
        """Bring phone, sound thread and DAC up to the player's clock."""
        m = self.m
        while self.now + STEP <= m.clock:
            self.now += STEP
            if self.playing and self.usb and not self.hold:
                self.late += self.rate * STEP / 1e9
                if self.now % (self.burst * 1_000_000) < STEP:
                    self.came, self.late = self.came + self.late, 0.0
                self.came = min(self.came, self.rate * 0.35)
            m.turn()
            self.part += self.dac_rate * STEP / 1e9
            n = int(self.part)
            self.part -= n
            x = array.array("i")
            if self.state == "running":
                self.least = min(self.least, self.put - self.lap - self.dma)
            while self.state == "running" and len(x) < 2 * n:
                k = min(n - len(x) // 2, PERIOD - self.dma % PERIOD)
                x += self.ring[2 * self.dma:2 * (self.dma + k)]
                self.dma = (self.dma + k) % BUFFER
                if self.dma % PERIOD == 0:      # its interrupt
                    self.look_dma()
            x.extend([0] * (2 * n - len(x)))
            left, right = m.i32(0xDA3DB8, 2)
            p = [math.sqrt(sum(v * v for v in x[c::2]) / max(n, 1)) / (1 << 23) for c in (0, 1)]
            level = [-200.0 if m.call("HAL_Get_Digital_Mute") == 1 or v < 1e-9 else 20 * math.log10(v) + d / 10 for v, d in zip(p, (left, right))]
            self.heard.append((self.now, *level, sum(abs(v) >= 0x7FFF00 for v in x)))
            if self.tape is not None:
                k = 10 ** ((left + right) / 400)
                self.tape += array.array("d", [v * k for v in x])

    # ---- the listener
    def on(self, before=1, looks=3):
        """Power button: the player's own start, whole. The cable is looked at every half second; 'before'
        looks come before the sound part is ready."""
        m, s = self.m, self.s
        m.poke(MIXER_OPEN, 1)
        m.run(m.sym["main"], m.sym["SCN_POWER_init_all_module"])     # notes which screen is the player's own
        m.stack = (m.mu.reg_read(UC_ARM_REG_SP) - 0x1000) & ~7
        m.call("SCN_POWER_init_all_module")
        self.look(before)
        m.call("SCN_POWER_start_all_module")
        self.look(looks)
        s.fb, s.arg = m.maps["dev:fb0"], m.mmap(4096)
        plain = s.tick

        def tick(n=1):
            for _ in range(n):
                plain()
                self.sound()
        s.tick = tick
        s.tick(8)
        self.touched.clear()        # the start itself clears old work files
        s.before = s.words()
        s.codes = []

    def dac(self):
        """'USB DAC' touched."""
        self.log.clear()
        self.s.tap(420, 608)
        self.s.tick(6)
        assert on_dac(self.s), self.lost()
        assert ("Playback Path", 6) in self.log and self.said[-1] == "uafsg on", (self.log[-9:], self.said[-3:])

    def phone(self, play=True, rate=None, fmt=None):
        """The phone starts or stops playing, or opens the stream anew with another format."""
        self.usb = True
        if rate or fmt or not self.gen:
            self.rate, self.fmt, self.gen = rate or self.rate, fmt or self.fmt, self.gen + 1
        self.playing, self.came, self.pos = play, 0.0, 0

    def music(self, seconds, quiet_ok=0.0):
        """Listen. Not one gap, not one overrun, and the balance stays. Gives loudness (dB) and share at full scale."""
        n, x = len(self.heard), self.xruns
        self.tape = array.array("d")
        self.s.run_ms(seconds * 1000)
        part, tape, self.tape = self.heard[n:], self.tape, None
        gap = sum(h[1] < -110 or h[2] < -110 or not self.rails for h in part) * STEP / 1e9
        assert gap <= quiet_ok, (f"{gap} s of silence", self.lost())
        assert self.xruns == x, (self.xruns - x, "interruptions")
        assert not self.touched, self.touched
        return loud(tape) - 10 * math.log10(len(tape)), 100 * sum(h[3] for h in part) / max(len(tape), 1)

    def pause(self, ms):
        """The phone sends nothing for a while, then plays on. Gives the ms until the last gap is over, and the least
        that was in the buffer after that."""
        self.hold = True
        self.s.run_ms(ms)
        self.hold = False
        n = len(self.heard)
        self.s.run_ms(400)
        self.least = BUFFER
        self.s.run_ms(500)
        gaps = [i for i, h in enumerate(self.heard[n:], 1) if h[1] < -110]
        return max(gaps, default=0) * STEP // 10**6, self.least * 1000 // self.rate

    def to(self, effect):
        """The wheel, turned to this effect. The first click opens the list, then two clicks are one line."""
        s = self.s
        users = self.m.call("setting_GetUserPresetNum")
        at = lambda e: e if e < 16 else e - 16 + users
        for _ in range(3):
            n = at(effect) - at(s.words()[EFF])
            if n:
                s.wheel((2 * abs(n) + 1) * (1 if n > 0 else -1))
                s.wheel_stops()
            s.run_ms(2500)
            if s.words()[EFF] == effect:
                break
        assert s.words()[EFF] == effect, (effect, s.words()[EFF], self.lost())
        assert self.m.call(0x872C4) == effect and on_dac(s), self.lost()

    def volume_to(self, n):
        for _ in range(100):
            now = self.m.call("setting_GetEtcHeadsetVolumeLevel")
            if now == n:
                break
            f = "SCN_DEV_function_key_process_VOLUME" + ("UP" if now < n else "DOWN")
            self.m.call(f, 1)
            self.s.tick()
            self.m.call(f, 0)
            self.s.tick()
        assert now == n
        self.s.run_ms(2500)

    def command(self, text):
        self.said.append(text)

    def notes(self):
        return self.logfile.read_text()

    def lost(self):
        self.s.shot(WORK / "lost.png")
        return "screen in lost.png in PL_WORK", self.notes()[-600:]

    def pull(self, how="cable"):
        """Cable out or power button. Gives the settings file that is left behind."""
        cfg = self.s.work / "nand2/System/user_setting.cfg"
        cfg.unlink(missing_ok=True)
        if how == "cable":
            self.usb = self.playing = False
            self.plug(False)
            self.look(4)
            self.s.pump()
        else:
            self.m.call("SCN_DEV_process_keyaction_SHUTDOWN")
            self.s.run_ms(1000)
            if self.m.call("get_state_mode") == 8:      # with the cable in the untouched player stays on as well
                assert not self.off
                self.music(1)
                return self.pull()
        assert self.off, "still on"
        assert cfg.stat().st_size == 32000
        return cfg

    def close(self):
        assert not [n for n in self.touched if n != "unlink"], self.touched
        self.s.close()
        self.dir.cleanup()


class Bare(Evening):
    """The player as it was sold: its own screen file and no library."""
    preload = ""

    def __init__(self, cfg, **kw):
        super().__init__(cfg, swf=STOCK / "dac_popup.swf", **kw)
        self.m.turn = lambda: None

    def stubs(self):
        pass

    def notes(self):
        return ""


def part_evening(before=1, start="cable", how="cable", rate=48000, fmt=6):
    """An evening with the phone, link by link, then switched on again."""
    e = Evening(settings(tuned=True), cable=start == "cable", rate=int(rate), fmt=int(fmt))
    s, m = e.s, e.m
    e.on(int(before))
    first, vol = s.words(), m.call("setting_GetEtcHeadsetVolumeLevel")
    if start == "later":
        assert m.call("get_state_mode") != 8
        s.run_ms(4000)
        e.plug(True)
        e.look(4)
        s.tick(8)
    assert m.call("get_state_mode") == 8, (m.call("get_state_mode"), s.log, e.lost())
    e.dac()
    print("1 on,", start, before, "| DAC screen | volume", vol, "effect", NAMES[first[EFF]], flush=True)
    s.run_ms(3000)
    e.phone()
    s.run_ms(500)
    a = e.music(2)
    assert "effect %d" % first[EFF] in e.notes().splitlines()[-1] and s.words()[EFF] == first[EFF]
    print("2 phone plays: %.1f dB" % a[0], flush=True)
    e.volume_to(65)
    e.to(16)
    base = e.music(2)
    heard = {16: 0.0}
    for x in (0, 1, 2, 0, 5, 16, 1, 0, 3):
        e.to(x)
        a = e.music(2)
        d = a[0] - base[0]
        heard.setdefault(x, d)
        assert abs(d - heard[x]) < 0.3, ("not the same sound as before", x, d, heard[x])
        assert abs(d) < 3 and a[1] < 0.2, (NAMES[x], d, a[1])
    print("3 wheel:", ", ".join(f"{NAMES[k]} {v:+.1f}" for k, v in heard.items()), "dB against Normal", flush=True)
    e.to(0)
    a = e.music(2)
    e.volume_to(75)
    b = e.music(2)
    e.volume_to(65)
    c = e.music(2)
    print("4 volume 65 -> 75: %+.1f dB, back: %+.1f" % (b[0] - a[0], c[0] - a[0]), flush=True)
    assert abs(b[0] - a[0] - 5) < 0.3 and abs(c[0] - a[0]) < 0.2
    enter(s)
    e.music(1)
    top(s, "jet")
    row(s, 2)
    assert s.words()[EFF] == 2
    d = e.music(2)[0] - base[0]
    assert abs(d - heard[2]) < 0.3
    s.tap(436, 166)
    s.tick(14)
    was = s.effect(0)
    quiet = e.music(2)
    for _ in range(4):
        s.tap(75 + 82 * 3, 253)
    assert s.words()[EFF] == 0 and s.effect(0)[6:16] != was[6:16], (s.words()[EFF], s.effect(0))
    more = e.music(2)
    print("5 gear, Scarlet touched in the list, User 1 edited: %+.1f dB" % (more[0] - quiet[0]), was[6:16], "->", s.effect(0)[6:16], flush=True)
    assert more[0] > quiet[0] + 0.2
    home(s)
    assert abs(e.music(2)[0] - more[0]) < 0.3
    lit = m.call("get_state_lcd")
    s.run_ms(1000)
    for i in range(60):
        if m.call("get_state_lcd") != lit:
            break
        e.music(2)
    print("6 screen goes dark by itself after about", 2 * i, "s; music goes on: %.1f dB" % (e.music(2)[0] - more[0]), flush=True)
    assert i < 59 and abs(e.music(2)[0] - more[0]) < 0.3
    s.wheel(3)
    s.wheel_stops()
    s.run_ms(1500)
    dark = s.words()[EFF]
    m.call("SCN_DEV_process_keyaction_TURN_LCD_ON", 0)
    s.run_ms(1500)
    if s.words()[EFF] != 0:
        e.to(0)
    assert m.call("get_state_lcd") == lit and on_dac(s), e.lost()
    print("  wheel in the dark ->", NAMES.get(dark, dark), "| lit again by the button", flush=True)
    assert abs(e.music(2)[0] - more[0]) < 0.3
    e.phone(False)
    s.run_ms(10000)
    e.phone(True)
    s.run_ms(500)
    assert abs(e.music(2)[0] - more[0]) < 0.4
    for r, f in ((44100, 2), (96000, 6), (int(rate), int(fmt))):
        e.phone(False)
        s.run_ms(300)
        e.phone(True, r, f)
        s.run_ms(500)
        v = e.music(2)
        print("7 paused and on again" if r == 44100 else "", r, "Hz", {2: 16, 6: 24}[f], "bit: %+.1f dB" % (v[0] - more[0]), "effect", s.words()[EFF], flush=True)
        assert abs(v[0] - more[0]) < 1.5 and s.words()[EFF] == 0
    e.to(3)
    end = e.music(2)
    last, t0 = s.words(), e.notes()
    data = s.work.parent / (s.work.name + ".cfg")
    data.write_bytes(e.pull(how).read_bytes())
    assert " errors 0 " in t0 or "errors" not in t0
    print("8", how, "out; the program said:", e.said[-3:], "| xruns", e.xruns, flush=True)
    e.close()
    e = Evening(data, rate=int(rate), fmt=int(fmt))
    data.unlink()
    e.on(1)
    s = e.s
    now = s.words()
    lost = [hex(i * 4) for i in range(0x4214 // 4) if now[i] != last[i] and i not in (SUM, IDX) and i not in TAB]
    assert not lost, lost
    e.dac()
    e.phone()
    s.run_ms(500)
    v = e.music(2)
    print("9 on again: %+.1f dB" % (v[0] - end[0]), "effect", NAMES[s.words()[EFF]], "settings kept", flush=True)
    assert abs(v[0] - end[0]) < 0.3 and s.words()[EFF] == 3
    e.close()


def part_long(minutes=8, effect=2, burst=100):
    """Listening on and on with one effect and nobody touching the player: the timers of the player run too."""
    e = Evening(settings(tuned=True))
    s, m = e.s, e.m
    e.on()
    e.dac()
    e.burst = int(burst)
    e.phone()
    s.run_ms(500)
    e.to(int(effect))
    first = e.music(2)[0]
    size = m.live, m.brk
    n, x = len(e.heard), e.xruns
    s.run_ms(float(minutes) * 60000 - 2000)
    gap = sum(h[1] < -110 for h in e.heard[n:]) / 100
    last = e.music(2)[0]
    print(minutes, "min in lumps of", burst, "ms:", f"{gap} s silent, {e.xruns - x} interruptions, {last - first:+.1f} dB, screen", m.call("get_state_lcd"),
          "memory", m.live - size[0], m.brk - size[1], "|", e.notes().splitlines()[-1], flush=True)
    assert not gap and e.xruns == x and abs(last - first) < 0.3 and not e.off and not e.touched
    e.close()


def paused(rate, fmt, burst):
    global STEP
    STEP = 5_000_000
    e = Evening(settings(tuned=True), rate=rate, fmt=fmt)
    e.on()
    e.dac()
    e.burst = burst
    e.phone()
    e.s.run_ms(1500)
    e.volume_to(65)
    return e


def light(e):
    if e.m.call("get_state_lcd") == 3:
        e.m.call("SCN_DEV_process_keyaction_TURN_LCD_ON", 0)
        e.s.run_ms(1500)


def part_pauses(seed=1, times=20, least=200, most=6000):
    """Paused again and again, the wheel turned now and then: the music comes back at once and whole."""
    r = random.Random(int(seed))
    e = paused(r.choice((44100, 48000)), r.choice((2, 6)), r.choice((10, 20, 40, 100)))
    level, late, thin = {}, 0, BUFFER
    for i in range(int(times)):
        light(e)
        if r.random() < 0.4:
            e.hold = r.random() < 0.5
            e.to(r.choice((0, 1, 2, 3, 5, 16)))
            e.hold = False
            e.s.run_ms(800)
        ms = r.randrange(int(least), int(most))
        whole, left = e.pause(ms)
        assert not e.xruns and whole < 250, (i, ms, e.xruns, "interruptions, whole after", whole, "ms")
        late, thin = max(late, whole), min(thin, left)
        effect, v = e.s.words()[EFF], e.music(1)[0]
        assert abs(v - level.setdefault(effect, v)) < 1.5, (i, effect, v, level)
    print("seed", seed, e.rate, "Hz in lumps of", e.burst, "ms:", times, "pauses, no interruption, whole after", late, "ms at most, at least",
          thin, "ms in the buffer | DAC opened", e.opens, "times", flush=True)
    assert e.opens > 1
    e.close()


def part_paused(seconds=75):
    """One long pause, then the wheel, the volume and other formats while it is paused, and the cable out."""
    e = paused(48000, 6, 10)
    e.to(2)
    base = e.music(2)[0]
    print("after", seconds, "s: whole after %d ms" % e.pause(float(seconds) * 1000)[0], flush=True)
    assert e.s.words()[EFF] == 2 and abs(e.music(2)[0] - base) < 0.3
    e.hold = True
    light(e)
    e.to(1)
    e.volume_to(60)
    e.volume_to(65)
    e.to(2)
    e.hold = False
    e.s.run_ms(500)
    assert abs(e.music(2)[0] - base) < 0.3
    for rate, fmt in ((44100, 2), (48000, 2), (96000, 6)):
        e.hold = True
        e.s.run_ms(2500)
        e.phone(False)
        e.s.run_ms(400)
        e.hold = False
        e.phone(True, rate, fmt)
        e.s.run_ms(500)
        v = e.music(2)[0] - base
        print("other format while paused:", rate, "Hz %+.1f dB" % v, flush=True)
        assert abs(v) < 2 and e.s.words()[EFF] == 2
    assert not e.xruns          # a pause at 96 kHz still has some, see README
    e.hold = True
    e.s.run_ms(4000)
    e.pull()
    e.close()


def part_lumps(burst=300, rate=48000, seconds=30):
    """Nobody pauses, but the audio comes in big lumps: that is not taken for a pause."""
    e = paused(int(rate), 6, int(burst))
    n = e.opens
    e.music(float(seconds))
    print("lumps of", burst, "ms: no gap in", seconds, "s, DAC not opened again", flush=True)
    assert e.opens == n
    e.close()


def part_restless(seed=1, steps=40):
    """Music on, and hands all over the player: whatever is done, it stays on, answers, and the music goes on."""
    r = random.Random(int(seed))
    e = Evening(settings(tuned=True), cable=r.random() < 0.7)
    s, m = e.s, e.m
    e.on(r.randrange(4))
    if m.call("get_state_mode") != 8:
        s.run_ms(r.randrange(500, 5000))
        e.plug(True)
        e.look(4)
        s.tick(8)
    e.dac()
    e.burst = r.choice((10, 40, 100))
    e.phone(True, r.choice((44100, 48000, 96000)), r.choice((2, 6)))
    s.run_ms(500)
    did = []
    for i in range(int(steps)):
        do = r.choice("wheel wheel volume volume gear tap tap tap drag dark button pause phone".split())
        did.append(do)
        dark = m.call("get_state_lcd") == 3
        if do == "wheel":
            s.wheel(r.randrange(-9, 10))
            if r.random() < 0.8:
                s.wheel_stops()
        elif do == "volume":
            e.volume_to(min(100, max(40, m.call("setting_GetEtcHeadsetVolumeLevel") + r.randrange(-6, 7))))
        elif do == "gear":
            s.tap(420, 730)
            s.tick(10)
        elif do == "tap":
            s.tap(r.randrange(20, 460), r.randrange(50, 780))
        elif do == "drag":
            s.drag(r.randrange(40, 440), r.randrange(130, 780), r.randrange(40, 440), r.randrange(130, 780))
        elif do == "dark":
            m.call("SCN_DEV_process_keyaction_TURN_LCD_" + ("ON" if dark else "OFF"), 0)
        elif do == "button":
            key(s, r.choice(KEYS), r.random() < 0.3)
        elif do == "pause":
            e.phone(False)
            s.run_ms(r.randrange(200, 4000))
            e.phone(True)
        elif do == "phone":
            e.phone(False)
            s.run_ms(300)
            e.phone(True, r.choice((44100, 48000, 96000)), r.choice((2, 6)))
        s.run_ms(r.choice((400, 700, 1500)))
        n, x = len(e.heard), e.xruns
        s.run_ms(300)
        assert all(h[1] > -120 and h[2] > -120 for h in e.heard[n:]) and e.xruns == x, (i, did[-6:], e.heard[-1], e.lost())
        assert not e.off and m.call("get_state_mode") == 8 and not e.touched, (i, did[-6:], e.touched)
    if m.call("get_state_lcd") == 3:
        m.call("SCN_DEV_process_keyaction_TURN_LCD_ON", 0)
    s.run_ms(3000)
    # Screen off within a second of the last wheel click leaves the list standing, on the untouched player too;
    # the next turn of the wheel clears it.
    s.wheel(3)
    s.wheel_stops()
    s.run_ms(2500)
    home(s)
    a = 16 if s.words()[EFF] != 16 else 17
    e.to(a)
    e.music(1)
    print("seed", seed, len(did), "actions; afterwards the wheel, the screen and the music still answer | xruns", e.xruns, flush=True)
    e.pull()
    e.close()


def part_player():
    """Without a cable it is the music player as ever. Every screen is compared with the player as it was sold."""
    x = [v * 256 for v in noise(24 * 1024)]
    shots, sound = [], []
    for e in (Evening(settings(tuned=True), cable=False), Bare(settings(tuned=True), cable=False)):
        s, m = e.s, e.m
        e.on()
        s.run_ms(2500)
        assert m.call("get_state_mode") == 0 and not on_dac(s)
        seen = [s.pixels()]

        def go(x, y):
            s.tap(x, y)
            s.run_ms(1500)
            seen.append(s.pixels())
        go(440, 80)                 # songs -> player
        go(440, 80)                 # its tools
        go(48, 172)                 # the wrench: settings
        for i in range(6):          # all six menus, each opened and left
            go(200, 162 + 84 * i)
            back(s)
            s.run_ms(1000)
            seen.append(s.pixels())
        stream(e)
        level = {}
        for effect in (16, 0, 1, 2, 3, 5, 17):
            m.call("setting_SetJetEffectIndex", effect, 1)
            through(e, [0] * 2048 * 12)
            y = through(e, x)
            level[effect] = loud(y) + m.i32(0xDA3DBC) / 10
        sound.append({k: round(v - level[16], 1) for k, v in level.items()})
        sound[-1]["Normal"] = round(level[16], 1)
        s.wheel(3)
        s.wheel_stops()
        s.run_ms(2500)
        seen.append(s.pixels())
        m.call("SCN_DEV_process_keyaction_SHUTDOWN")
        s.run_ms(1000)
        assert e.off and not e.touched, (e.off, e.touched)
        shots.append(seen)
        print(type(e).__name__, "effects against Normal:", sound[-1], flush=True)
        s.close()
    same = [a == b for a, b in zip(*shots)]
    print(sum(same), "of", len(same), "screens the same as on the untouched player,", len({hash(p) for p in shots[0]}), "different ones", flush=True)
    assert all(same) and len({hash(p) for p in shots[0]}) >= 10
    assert abs(sound[0]["Normal"] - sound[1]["Normal"]) < 0.1 and all(abs(sound[0][k]) < 1 for k in (0, 1, 2, 3, 5))


def part_computer():
    """'MSC' touched with the cable at a computer: storage comes on, no sound path of ours starts, off by the cable."""
    seen = []
    for e in (Evening(settings(tuned=True)), Bare(settings(tuned=True))):
        s, m = e.s, e.m
        e.on()
        n = len(e.said)
        s.tap(420, 730)
        s.run_ms(3000)
        did = e.said[n:]
        lit = bytes(region(s, 0, 0, 480, 800))
        e.plug(False)
        e.look(4)
        s.pump()
        s.run_ms(500)
        seen.append((did, m.call("get_state_mode"), bool(e.off), hash(lit)))
        print(type(e).__name__, seen[-1][:3], flush=True)
        if type(e) is Evening:
            assert "start" not in e.notes()
        s.close()
    assert seen[0][:3] == seen[1][:3] and seen[0][0]



def part_storage():
    """'MSC' at a computer, cable out, cable in at the phone, 'USB DAC', music: all in one boot.
    The untouched player switches the output stage off for storage mode and never on again."""
    seen = []
    for e in (Evening(settings(tuned=True)), Bare(settings(tuned=True))):
        s, m = e.s, e.m
        e.on()
        e.log.clear()
        s.tap(420, 730)
        s.run_ms(3000)
        storage = [k for k, v in e.log if k.startswith("0x")]
        e.plug(False)
        e.look(4)
        s.pump()
        s.run_ms(2000)
        assert m.call("get_state_mode") != 8 and not e.off
        e.plug(True)
        e.look(4)
        s.tick(8)
        assert m.call("get_state_mode") == 8, e.lost()
        e.dac()
        s.run_ms(3000)
        e.phone()
        s.run_ms(500)
        cleared = sorted(set(e.touched))     # leaving storage mode the player deletes its work files, untouched too
        e.touched.clear()
        n = len(e.heard)
        try:
            heard = "%.1f dB" % e.music(2)[0]
        except AssertionError as why:
            heard = "silent: %s" % str(why)[:40]
        sent = sum(h[1] > -110 and h[2] > -110 for h in e.heard[n:]) * STEP / 1e9      # seconds that reached the DAC
        assert sent > 1.9 or type(e) is Bare, (sent, e.lost())    # the untouched player plays without our thread
        seen.append((type(e).__name__, "0x60" in storage, e.rails, heard, cleared))
        print(*seen[-1], "| storage mode sent", storage, flush=True)
        if type(e) is Evening:
            assert "storage power kept" in e.notes(), e.notes()[:300]
        s.close()
    (_, cut, rails, heard, cleared), bare = seen
    assert not cut and rails and "dB" in heard and cleared == bare[4] and set(cleared) <= {"unlink@@GLIBC_2.4"}, seen
    assert bare[1] and not bare[2] and bare[3].startswith("silent"), seen


if __name__ == "__main__":
    globals()["part_" + sys.argv[1]](*sys.argv[2:])
    print("ok", *sys.argv[1:])
