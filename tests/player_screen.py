# SPDX-License-Identifier: GPL-2.0-only
"""The player's screens off-device: its own Flash engine, fonts, settings code, touch queue and buttons.

The settings file the tests start from is the one the player writes for itself when it has none.
"""
import os
import shutil
import struct
import sys
import tempfile
from pathlib import Path

from paths import PACKAGE, REPO, WORK
from player_vm import Machine, png
from unicorn import UC_HOOK_CODE
from unicorn.arm_const import UC_ARM_REG_R1, UC_ARM_REG_R2

sys.path.insert(0, str(REPO / "tools"))
from put_effects import EFFECTS, put_effects  # noqa: E402

W, H = 480, 800
SETTING = 0x1336230         # the settings block in memory
WORDS = 8000                # all of the file
EFF, IDX, TABLE, LANG, OFF, BRIGHT, PAN, FILTER, SUM, SLOTS, QUICK = [
    x // 4 for x in (0x204, 0x208, 0x20C, 0x2A44, 0x2A58, 0x2A5C, 0x2A8C, 0x3F54, 0x3F58, 0x3F64, 0x3F70)]
LIMITS = [(0, 10), (1, 10), (2, 10), (3, 1), (5, 10), (36, 8), (37, 10), (38, 7)]   # word of an effect, maximum
SWF = PACKAGE / "pljet/dac_popup.swf"
STOCK = WORK / "app/System/FlashUI"
# Must never run from this screen.
HARMFUL = ["setting_SetFormatDevice", "setting_SetSystemLoadDefault", "setting_SetSystemDBUpdate", "HAL_Set_System_Poweroff",
           "SCN_POWER_process_poweroff", "setting_SetSystemFactoryVolumeAdjust", "unlink", "rename", "remove", "system", "popen"]
PLAYS = ["SCN_MUSIC_play", "SCN_MUSIC_play_current_item", "SCN_MUSIC_play_from_beginning", "SCN_MUSIC_play_next_item", "SCN_MUSIC_play_pending_item",
         "SCN_MUSIC_play_previous_item", "SCN_MUSIC_play_with_playlist_index", "SCN_MUSIC_move_to_next_item", "SCN_MUSIC_move_to_previous_item",
         "SCN_MUSIC_move_to_playlist_index_item", "SCN_MUSIC_process_KeyAudPlay", "SCN_MUSIC_process_KeyAudShortFF", "SCN_MUSIC_process_KeyAudShortREW",
         "SCN_MUSIC_process_KeyAudLongFF", "SCN_MUSIC_process_KeyAudLongREW"]
RESTARTS = ["Restart_Emflash_Player", "Restart_Emflash_Player_USB_DAC_UI", "SCN_FLASH_process_launcher_start", "SCN_MODE_stop", "SCN_MODE_start",
            "SCN_MODE_USBDAC_process", "SCN_MODE_UMS_process", "setting_SetSystemUSBMode"]
TOP = {"jet": 162, "audio": 246, "display": 330, "timer": 414, "system": 498}
# line on screen -> the row the player knows it by; the rows between are left off while the player is a USB DAC
SHOWN = {"audio": (4, 5), "display": (1, 2), "timer": (0, 1, 2), "system": (2, 3, 4, 5, 6, 8, 9)}
KEYS = ["PLAYPAUSE", "NEXTSONG", "PREVIOUSSONG"]
# Leaving the editor, music.swf notes which tab of the player was open. The untouched player does the same.
TAB = range(0x2B78 // 4, 0x2BF8 // 4)


class Screen:
    def __init__(self, swf, cfg=None, preload="", extra=(), start=True, machine=Machine, **kw):
        self.work = Path(tempfile.mkdtemp(prefix="plscreen-"))
        for d in ("nand2/System/DB", "nand2/System/FlashUI/SOL", "nand2/Music", "nand1", "shm", "sys"):
            (self.work / d).mkdir(parents=True)
        if cfg:
            shutil.copy(cfg, self.work / "nand2/System/user_setting.cfg")
        files = [*extra, ("/nand1/System/FlashUI/dac_popup.swf", swf), ("/nand1/DB", self.work / "nand1"),
                 ("/nand1/system_setting.cfg", self.work / "nand1/system_setting.cfg"),
                 ("/nand1/system_setting.cfg.bk", self.work / "nand1/system_setting.cfg.bk"),
                 ("/nand1/System/user_setting.cfg.bk", self.work / "nand1/user_setting.cfg.bk"),
                 ("/nand1", WORK / "app"), ("/nand2", self.work / "nand2"), ("/dev/shm", self.work / "shm"),
                 *[(f"/dev/{n}", f"dev:{n}") for n in ("fb0", "cw_ioctl", "null", "overlay1", "tcc-ioctl-ckc", "rtc0", "mem")],
                 ("/lib", WORK / "root/lib"), ("/usr", WORK / "root/usr"), ("/etc", WORK / "root/etc")]
        self.m = m = machine(files, preload=preload, **kw)
        m.missing.clear()
        self.ticks = self.messages = 0
        self.log = []
        if start:
            self.start()

    def start(self):
        m = self.m
        m.call("SCN_Message_Thread_Init")
        for q in ("SCN_Flash_KeyEvent_Queue_Init", "SCN_Flash_MouseEvent_Queue_Init"):
            m.call(q)
        m.call("setting_LoadUserSetting")
        m.call("setting_LoadSystemSetting")
        m.call("init_display")
        m.call("Font_initialize")
        m.call("CHAR_ENCODING_SetCodePage", m.call("setting_GetDisplayLanguage"))
        m.call("Init_Mutex")
        m.call("Init_FSC2_Handlers")
        m.call("init_flash_timer")
        m.call("Initialize_Emflash_Player")
        m.call("setting_SetSystemUSBMode", 1)
        m.poke(0xD00148, 0)
        m.call("SCN_MODE_change", 8)
        m.call("set_state_flash_engine", 0)
        m.call("Restart_Emflash_Player_USB_DAC_UI")
        self.fb = m.maps["dev:fb0"]
        self.arg = m.mmap(4096)

    def pump(self):
        """The player's message thread: run what is waiting in its queue."""
        m = self.m
        q = m.u32(0xD24008 + 0x14)
        while q and m.call("message_queue_get_message_count", q) > 0:
            msg = m.call("message_queue_get_message", q) & 0xFFFFFFFF
            if msg and m.u32(msg + 8):
                self.log.append(m.where(m.u32(msg + 8)))
                m.call(m.u32(msg + 8), m.u32(msg + 4))
            m.call("message_queue_destroy_message", msg)
            self.messages += 1

    def tick(self, n=1):
        m = self.m
        for _ in range(n):
            m.clock += m.itimer or 40_000_000
            m.call("TimerProc")
            self.pump()
            for _ in range(8):
                m.call("SCN_TIMER_process_timers", 5)
                self.pump()
            self.ticks += 1

    def run_ms(self, ms):
        end = self.m.clock + ms * 1_000_000
        while self.m.clock < end:
            self.tick()

    def touch(self, down, x, y):
        """Same entry the touch driver uses."""
        self.m.mu.mem_write(self.arg, struct.pack("<3i", down, int(x), int(y)))
        self.m.call("SCN_DEV_process_touchscreen_input", self.arg)

    def tap(self, x, y, hold=2, after=3):
        self.touch(1, x, y)
        self.tick(hold)
        self.touch(0, x, y)
        self.tick(after)

    def drag(self, x0, y0, x1, y1, steps=6):
        for i in range(steps + 1):
            self.touch(1, x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps)
            self.tick()
        self.touch(0, x1, y1)
        self.tick(3)

    def wheel(self, clicks, after=2):
        """JetEffect wheel; positive is the 'right' direction."""
        f = "SCN_DEV_function_key_process_" + ("RIGHTMETA" if clicks > 0 else "LEFTMETA")
        for _ in range(abs(clicks)):
            self.m.call(f, 1)
            self.tick()
            self.m.call(f, 0)
        self.tick(after)

    def wheel_stops(self):
        self.m.call("SCN_DEV_function_key_process_wheel_input_finished")
        self.tick()

    def volume(self, clicks, after=2):
        f = "SCN_DEV_function_key_process_VOLUME" + ("UP" if clicks > 0 else "DOWN")
        for _ in range(abs(clicks)):
            self.m.call(f, 2)
            self.tick()
            self.m.call(f, 0)
        self.tick(after)

    def pixels(self):
        px = struct.unpack(f"<{W * H}H", self.m.mu.mem_read(self.fb, W * H * 2))
        out = bytearray(W * H * 3)
        out[0::3] = bytes((p >> 11) * 255 // 31 for p in px)
        out[1::3] = bytes((p >> 5 & 63) * 255 // 63 for p in px)
        out[2::3] = bytes((p & 31) * 255 // 31 for p in px)
        return bytes(out)

    def shot(self, path):
        png(path, W, H, self.pixels())

    def setting(self, off, n=None):
        return self.m.i32(SETTING + off, n)

    def close(self):
        shutil.rmtree(self.work, ignore_errors=True)


def factory_settings():
    """What the player saves when it finds no settings file."""
    s = Screen(STOCK / "dac_popup.swf", start=False)
    s.m.patch_return("setting_SetupFactoryMode")
    s.start()
    s.m.poke(0xD26958, 0)       # "no settings file yet", else it does not save
    assert s.m.call("setting_SaveUserSetting") > 0
    data = (s.work / "nand2/System/user_setting.cfg").read_bytes()
    s.close()
    return data


def settings(tuned=False):
    """Settings file to start from: User 1 chosen, all user effects flat or the six tuned ones put in."""
    f = WORK / f"settings-{'tuned' if tuned else 'flat'}.cfg"
    if not f.exists():
        data = bytearray(factory_settings())
        struct.pack_into("<i", data, 13 + EFF * 4, 0)
        part = f.with_suffix(f".{os.getpid()}")         # tests run side by side
        part.write_bytes(put_effects(bytes(data))[0] if tuned else data)
        part.replace(f)
    return f


def region(s, x0, y0, x1, y1):
    px = s.pixels()
    return b"".join(px[(y * 480 + x0) * 3:(y * 480 + x1) * 3] for y in range(y0, y1))


def word(slot, k):
    return TABLE + slot * 39 + k


def buttons(s):
    """Buttons are read by a timer the player starts when it is switched on; without it no button arrives."""
    s.codes = []
    at = s.m.sym["s3wi_handlePlayerEvent"]
    s.m.mu.hook_add(UC_HOOK_CODE, lambda mu, *a: s.codes.append(mu.reg_read(UC_ARM_REG_R2) >> 8) if mu.reg_read(UC_ARM_REG_R1) == 12 else None, None, at, at)
    s.m.mu.ctl_flush_tb()
    s.m.call("SCN_DEV_reset_function_key_process_timer")


def new(swf=SWF, cfg=None, slots=None, allow=(), connect=True):
    """The player on its USB DAC screen; every call that must not happen there is noted in s.touched."""
    s = Screen(swf, cfg or settings(), start=False)
    for name in ("HAL_Set_HP_Volume", "HAL_Set_LCD_Backlight", "setting_SetupFactoryMode"):
        s.m.patch_return(name)
    if slots is not None:
        s.m.call("setting_LoadUserSetting")
        s.m.poke(SETTING + SLOTS * 4, slots)
        assert s.m.call("setting_SaveUserSetting") != -1
    s.start()
    s.touched = []
    for name in HARMFUL + PLAYS + RESTARTS:
        for n, at in s.m.sym.items():
            if n.split("@")[0] == name and name not in allow:
                s.m.mu.hook_add(UC_HOOK_CODE, lambda mu, a, size, n: s.touched.append(n), n, at, at)
    # as on a running player: screen lit, headphones in, USB DAC mode
    s.m.call("set_state_lcd", 0)
    s.m.call("set_state_headphone_connection", 1)
    s.tick(6)
    s.words = lambda: s.setting(0, WORDS)
    s.effect = lambda i: s.setting(TABLE * 4 + i * 156, 39)
    s.m.call("set_state_mode", 8)
    buttons(s)
    if connect:
        s.tap(420, 608)
        s.tick(6)
        s.touched = [n for n in s.touched if n != "SCN_MODE_USBDAC_process"]      # the DAC button itself
    s.before = s.words()
    return s


def done(s):
    assert not s.touched, s.touched
    s.close()


def changed(s, *allowed):
    """Settings that differ since the last check. Only those allowed may, and IDX, the slot being edited."""
    now = s.words()
    diff = {i for i in range(WORDS) if now[i] != s.before[i]} - {IDX} - set(TAB)
    s.before = now
    assert not s.touched, s.touched
    assert not diff - set(allowed), f"unexpected settings changed: {[hex(i * 4) for i in diff - set(allowed)]}"
    return diff


def enter(s):
    s.tap(420, 730)
    s.tick(10)


def top(s, name):
    s.tap(200, TOP[name])
    s.tick(10)


def back(s):
    s.tap(40, 80)
    s.tick(10)


def leave(s):
    s.tap(438, 80)
    s.tick(8)


def home(s):
    """From anywhere back to the DAC screen with the stock buttons only."""
    for i in range(8):
        if on_dac(s):
            return
        back(s) if i % 2 else leave(s)
    s.shot(WORK / "lost.png")
    raise AssertionError("no way back, see lost.png in PL_WORK")


def row(s, i):
    s.tap(200, 162 + 84 * i)
    s.tick(10)


def key(s, name, long=False):
    f = "SCN_DEV_function_key_process_" + name
    s.m.call(f, 1)
    s.run_ms(1500 if long else 80)
    s.m.call(f, 0)
    s.tick(4)


def on_dac(s):
    """The connected screen: black top left, 'USB DAC' lettering present."""
    px = s.pixels()
    return not any(px[(y * 480 + x) * 3] for y in range(20, 120, 9) for x in range(10, 470, 7)) and max(region(s, 80, 520, 230, 545)) > 200


def text_area(s):
    return region(s, 0, 500, 330, 780)
