# SPDX-License-Identifier: GPL-2.0-only
"""Use the settings screens in USB DAC mode the way a finger does, on the player's own program.

    python3 test_settings.py PART [arguments]     parts are the part_ functions below; run.sh runs them all

Everything the player saves is compared after every step: only what was touched may change.
"""
import random
import sys

from player_screen import *
from unicorn.arm_const import UC_ARM_REG_R0

import patch_dac_popup as P


def part_inout():
    s = new()
    first, heap = text_area(s), []
    for i in range(12):
        enter(s)
        assert not on_dac(s)
        if i % 3 == 1:
            top(s, "jet")
            s.tap(436, 166)
            s.tick(14)
            back(s)
        if i % 3 == 2:
            top(s, "system")
        leave(s)
        assert on_dac(s) and text_area(s) == first, i
        heap.append((s.m.live, s.m.brk))
    a = region(s, 370, 670, 480, 790)
    moves = False
    for _ in range(12):
        s.tick(2)
        moves |= region(s, 370, 670, 480, 790) != a
    assert moves, "the player symbol no longer moves"
    assert not changed(s)
    assert len(set(heap)) == 1, ("memory differs between visits", heap)
    done(s)


def part_eq(slot=0):
    slot = int(slot)
    s = new()
    enter(s)
    top(s, "jet")
    s.tap(436, 166 + 84 * slot)
    s.tick(14)
    s.before = s.words()
    for page in (0, 1):
        s.tap(118 + 242 * page, 757)
        s.tick(6)
        for i in range(5):
            x, k = 75 + 82 * i, 5 * page + i
            was = region(s, x - 12, 280, x + 12, 565)
            s.tap(x, 253)
            s.tick(2)
            assert changed(s, word(slot, 6 + k)), ("plus", k)
            assert s.effect(slot)[6 + k] == 13 and region(s, x - 12, 280, x + 12, 565) != was
            s.tap(x, 593)
            s.tick(2)
            s.tap(x + 1, 593)
            s.tick(2)
            assert changed(s, word(slot, 6 + k)) and s.effect(slot)[6 + k] == 11
            s.drag(x, 440, x, 300)
            changed(s, word(slot, 6 + k))
            assert 12 < s.effect(slot)[6 + k] <= 24, s.effect(slot)[6 + k]
            f, w = s.effect(slot)[16 + k], s.effect(slot)[26 + k]
            s.tap(x, 640)
            s.tick(3)
            assert changed(s, word(slot, 16 + k)) and s.effect(slot)[16 + k] in (0, 1, 2) and s.effect(slot)[16 + k] != f
            s.tap(x, 690)
            s.tick(3)
            assert changed(s, word(slot, 26 + k)) and s.effect(slot)[26 + k] in (0, 1, 2) and s.effect(slot)[26 + k] != w
    keep = s.effect(slot)
    back(s)
    leave(s)
    assert on_dac(s) and s.effect(slot) == keep
    s.m.call("setting_SaveUserSetting")
    t = new(cfg=s.work / "nand2/System/user_setting.cfg")
    assert t.effect(slot) == keep
    done(t)
    done(s)


def part_effects():
    s = new()
    enter(s)
    top(s, "jet")
    s.tap(436, 166)
    s.tick(14)
    s.before = s.words()
    s.tap(241, 172)
    s.tick(6)
    for y, k in ((302, 0), (448, 1), (594, 2)):
        s.drag(70, y, 300, y)
        s.tick(2)
        assert changed(s, word(0, k)) and 1 <= s.effect(0)[k] <= 10, k
    s.tap(140, 736)
    s.tick(3)
    assert changed(s, word(0, 3)) and s.effect(0)[3] == 1
    s.tap(60, 736)
    s.tick(3)
    assert changed(s, word(0, 3)) and s.effect(0)[3] == 0
    s.tap(400, 172)
    s.tick(6)
    for y, k in ((302, 37), (594, 5)):
        s.drag(70, y, 300, y)
        s.tick(2)
        assert changed(s, word(0, k)) and 1 <= s.effect(0)[k] <= 10, k
    for y, k, n in ((437, 38, 8), (729, 36, 9)):
        s.tap(240, y)
        s.tick(6)
        for j in list(range(1, n)) + [0]:
            s.tap(60 + 240 * (j % 2), 177 + 110 * (j // 2))
            s.tick(3)
            assert changed(s, word(0, k)) and s.effect(0)[k] == j, (k, j, s.effect(0)[k])
        s.tap(438, 80)
        s.tick(6)
    leave(s)      # this page has no round button: nothing may happen
    back(s)
    leave(s)
    assert on_dac(s)
    done(s)


def part_choose():
    s = new()
    names = set()
    for i in (4, 6, 1, 7, 2):       # four user effects, then the factory ones, which start at 16
        enter(s)
        top(s, "jet")
        row(s, i)
        assert changed(s, EFF) and s.words()[EFF] == (i if i < 4 else i + 12), (i, s.words()[EFF])
        leave(s)
        assert on_dac(s)
        names.add(text_area(s))
    assert len(names) == 5, "the DAC screen must name the chosen effect"
    # wheel: on the settings menu, in the editor, and again on the DAC screen
    enter(s)
    top(s, "jet")
    s.drag(200, 200, 200, 750)
    s.drag(200, 200, 200, 750)
    s.tick(20)
    row(s, 0)
    leave(s)
    assert changed(s, EFF) and s.words()[EFF] == 0
    for where in ("editor", "settings", "dac"):
        if where != "dac":
            enter(s)
        if where == "editor":
            top(s, "jet")
            s.tap(436, 166)
            s.tick(14)
            assert not changed(s)
        was = s.words()[EFF]
        s.wheel(3)
        s.wheel_stops()
        s.run_ms(2500)
        if where == "editor":       # music.swf keeps the effect fixed while its editor is open
            assert not changed(s) and s.words()[EFF] == was
        else:
            assert changed(s, EFF) and s.words()[EFF] != was, where
        v = s.m.call("setting_GetEtcHeadsetVolumeLevel")
        s.volume(2)
        s.run_ms(2500)
        changed(s, *[i for i in range(WORDS) if s.words()[i] != s.before[i] and not TABLE <= i < TABLE + 39 * 66 and i != EFF])
        if where == "editor":
            back(s)
        if where != "dac":
            leave(s)
        assert on_dac(s), where
    done(s)


def part_wheel_after(route="settings"):
    """The wheel and the volume must work on the DAC screen after every kind of visit, each in a fresh start."""
    s = new()
    if route != "none":
        enter(s)
    if route in ("editor", "editor_wheel"):
        top(s, "jet")
        s.tap(436, 166)
        s.tick(14)
        if route == "editor_wheel":
            s.wheel(3)
            s.wheel_stops()
            s.run_ms(2500)
        back(s)
    if route in ("system", "list"):
        top(s, "system")
        if route == "list":
            row(s, 3)
    home(s)
    for i in range(3):
        was, shown = s.words()[EFF], text_area(s)
        s.wheel(3)
        s.wheel_stops()
        s.run_ms(2500)
        assert s.words()[EFF] == was + 1, (route, i, was, s.words()[EFF])
        assert on_dac(s) and text_area(s) != shown, "the name on the DAC screen did not follow"
        shown = text_area(s)
        s.volume(1)
        s.run_ms(2500)
        assert on_dac(s) and text_area(s) != shown, "the volume on the DAC screen did not follow"
        if route != "none":
            enter(s)
            leave(s)
    done(s)


def part_screen_off(where="settings", lock=0):
    """Screen off and on again, with the stock 'lock screen' option off or on."""
    s = new()
    enter(s)
    if int(lock):
        top(s, "system")
        row(s, 1)
        s.before = s.words()
        s.tap(200, 246)
        s.tick(8)
        assert s.words() != s.before, "lock screen was not switched on"
        home(s)
        enter(s)
    if where == "dac":
        leave(s)
    if where == "editor":
        top(s, "jet")
        s.tap(436, 166)
        s.tick(14)
    for i in range(2):
        s.m.call("SCN_DISP_turn_LCD_OFF")
        s.run_ms(1500)
        s.m.call("SCN_DISP_turn_LCD_ON")
        s.run_ms(1500)
        s.tick(6)
    # Called this way only changed parts are painted again, on the untouched screens too. This touch
    # answers the hearing notice (stock, shown on both) or opens the settings from the DAC screen.
    if where != "editor":
        s.tap(420, 730)
        s.tick(10)
    home(s)
    s.wheel(3)
    s.wheel_stops()
    s.run_ms(2500)
    assert s.words()[EFF] == 1 and on_dac(s)
    done(s)


def part_values():
    """Settings that matter for the sound and the screen, each through its own stock list."""
    s = new()
    enter(s)
    for menu, line, scroll, w, picks in (("audio", 1, 0, FILTER, (0, 3, 6)), ("display", 0, 0, BRIGHT, (1, 5)), ("system", 3, 0, PAN, (2, 6))):
        for p in picks:
            top(s, menu)
            row(s, line)
            s.before = s.words()
            row(s, p)
            got = changed(s, w, IDX)
            print(menu, line, "row", p, "->", s.words()[w], [hex(i * 4) for i in got])
            back(s)
            back(s)
    leave(s)
    assert on_dac(s)
    done(s)


def text_on(s, line):
    """The bright pixels of one line of a list; the leather behind differs from line to line."""
    px = region(s, 14, 124 + 84 * line, 470, 124 + 84 * line + 82)[::3]
    return {i for i, v in enumerate(px) if v > 150}


def unlike(a, b):
    """How much two lines differ, 0 to 1. Letter edges come out a little different on another piece of leather."""
    return len(a ^ b) / max(len(a | b), 1)


def part_rows(menu="audio", first=0, last=9):
    """Every line shown is a row of the full list: same words, same value, and it opens the same choices."""
    whole = WORK / f"whole-{menu}{first}.swf"
    P.SCRIPT = P.SCRIPT.replace("def dacset_hidden(menu, row):", "def dacset_hidden(menu, row):\n    return False\n\n\ndef dacset_unused(menu, row):")
    whole.write_bytes(P.patch(*((STOCK / n).read_bytes() for n in P.SCREENS)))
    full, s = new(swf=whole), new()
    whole.unlink()
    y = {**TOP, "system": 582}
    enter(full)
    enter(s)
    lines = [text_on(full, i) for i in range(6)]
    same = [unlike(text_on(s, i), lines[r]) for i, r in enumerate((0, 1, 2, 3, 5))]
    other = min(unlike(a, b) for a in lines for b in lines if a is not b)
    print("first menu: lines differ by %.2f at most, two different lines by %.2f at least" % (max(same), other))
    assert max(same) < 0.12 < 0.3 < other and not text_on(s, 5)
    full.tap(200, y[menu])
    full.tick(10)
    top(s, menu)
    rows, shift = SHOWN[menu], 0
    assert region(s, 0, 40, 480, 120) == region(full, 0, 40, 480, 120), "another menu"
    if menu == "timer":
        assert region(s, 0, 40, 480, 800) == region(full, 0, 40, 480, 800)
        shift = 2           # two page names stand above the rows
    for i, r in list(enumerate(rows))[int(first):int(last)]:
        if r > 7:       # the full list has to be scrolled to its end, where 14 rows leave 6 to 13 in view
            for _ in range(2):
                full.drag(200, 700, 200, 150)
                full.tick(30)
        at = 162 + 84 * (r + shift) if r < 8 else 750 - 84 * (13 - r)
        if r < 8 and menu != "timer":
            d = unlike(text_on(s, i), text_on(full, r))
            assert d < 0.12, (menu, r, d)
        before = region(s, 0, 40, 480, 800)
        full.tap(200, at)
        full.tick(10)
        s.tap(200, 162 + 84 * (i + shift))
        s.tick(10)
        a, b = region(s, 0, 40, 480, 800), region(full, 0, 40, 480, 800)
        assert a != before and not on_dac(s), (menu, "line", i, "opened nothing")
        assert a == b, (menu, "line", i, "opens another list than row", r)
        print(menu, "line", i, "= row", r, flush=True)
        for q in (s, full):
            leave(q)        # a list of choices closes with the cross on the right
            q.tick(20)
    if menu == "timer":     # its other page, 24 hours, 12 hours and back
        for x, y0 in ((360, 200), (360, 758), (120, 758), (120, 200)):
            before = region(s, 0, 40, 480, 800)
            for q in (s, full):
                q.tap(x, y0)
                q.tick(12)
            a = region(s, 0, 40, 480, 800)
            assert a != before and not on_dac(s) and a == region(full, 0, 40, 480, 800), ("Time page", x, y0)
        for q in (s, full):
            q.before = q.words()    # the 12 or 24 hours choice may be noted
    else:
        for i in range(len(rows), 8):
            assert not text_on(s, i), "something stands below the last line"
    leave(s)
    assert on_dac(s) and not changed(s)
    done(s)
    done(full)


def part_locked(menu="system", first=0, last=16):
    """Nothing but the lines shown answers, however the list is pulled and however long the touch."""
    s = new()
    opened = []
    at = s.m.sym["setting_control_GotoNextStep"]
    s.m.mu.hook_add(UC_HOOK_CODE, lambda mu, *a: opened.append(mu.reg_read(UC_ARM_REG_R0)), None, at, at)
    s.m.mu.ctl_flush_tb()
    allowed = set(SHOWN[menu]) if menu != "top" else {0, 1, 2, 3, 5}
    seen = set()
    for y in list(range(140, 800, 42))[int(first):int(last)]:
        for hold in (2, 60):          # format wants a long press
            if on_dac(s):
                enter(s)
                if menu != "top":
                    top(s, menu)
            for a, b in ((150, 700), (700, 150)):
                s.drag(200, a, 200, b)
                s.tick(12)
            opened.clear()
            s.tap(200, y, hold=hold)
            s.tick(4)
            s.tap(420, 746)           # where a confirm button would be
            s.tick(3)
            assert set(opened) <= allowed, (menu, y, hold, opened)
            if opened:
                seen |= set(opened)
                home(s)
    print(menu, "rows that opened:", sorted(seen))
    done(s)


def part_keys(place="dac", quick=0):
    """The buttons on the case, short and long. quick is the use chosen for the multifunction button."""
    quick = int(quick)
    s = new()
    if quick:
        s.m.poke(SETTING + 4 * QUICK, quick)        # chosen in the player before; the row is not shown here
        assert changed(s, QUICK) and s.words()[QUICK] == quick
    for where in [place] if not place.startswith("dark") else []:
        for k in KEYS + ["MENU"]:
            for long in (False, True):
                if where != "dac" and on_dac(s):
                    enter(s)
                    if where == "list":
                        top(s, "audio")
                        row(s, 1)
                    if where == "editor":
                        top(s, "jet")
                        s.tap(436, 166)
                        s.tick(14)
                s.codes.clear()
                key(s, k, long)
                sent = {"PLAYPAUSE": 32, "NEXTSONG": 37, "PREVIOUSSONG": 39, "MENU": 114 if quick == 3 else 45}[k]
                assert sent in s.codes, ("the button never arrived", k, s.codes)
                s.run_ms(2500 if k == "MENU" else 200)
                assert not s.touched, (where, k, s.touched)
                assert not changed(s), where
                if where == "dac" or k == "MENU" and quick in (0, 1):
                    assert on_dac(s), (where, k)
        home(s)
    if place.startswith("dark"):        # dark_dac, dark_settings: buttons with the screen off
        if place == "dark_settings":
            enter(s)
        s.m.call("SCN_DISP_turn_LCD_OFF")
        s.tick(4)
        assert s.m.call("get_state_lcd") in (2, 3), s.m.call("get_state_lcd")
        for k in KEYS + ["MENU"]:
            for long in (False, True):
                s.codes.clear()
                key(s, k, long)
                s.run_ms(300)
                print(k, "long" if long else "short", s.codes, sorted(set(s.touched)), "screen", s.m.call("get_state_lcd"), flush=True)
        # called, but it returns at once: background mode is not 0 while the player is a USB DAC
        assert set(s.touched) <= {"SCN_MUSIC_process_KeyAudPlay"}, s.touched
        s.touched.clear()
        s.m.call("SCN_DISP_turn_LCD_ON")
        s.run_ms(1500)
        s.tap(420, 730)         # see part_screen_off
        s.tick(10)
        home(s)
    done(s)


def part_wheel_songs(first=0, last=6):
    """The upper wheel can be set to other jobs, previous / next song among them: none may start a song here."""
    s = new()
    for choice in range(int(first), int(last)):
        enter(s)
        top(s, "system")
        row(s, 2)
        s.tap(200, 162 + 84 * choice)
        s.tick(6)
        for where in ("list", "menu", "dac"):
            for d in (4, -4):
                s.wheel(d)
                s.wheel_stops()
                s.run_ms(1500)
            assert not s.touched, (choice, where, s.touched)
            if where == "list":
                leave(s)
            if where == "menu":
                leave(s)
        if not on_dac(s):
            leave(s)
        assert on_dac(s), choice
    done(s)


def part_storage():
    """The storage button of the first screen sits where the gear is later. It is the way to take all this
    off again, so it must do exactly what it does in the stock file."""
    seen = []
    for swf in (STOCK / "dac_popup.swf", SWF):
        s = new(swf=swf, connect=False)
        s.tap(420, 730)
        s.tick(10)
        seen.append((list(s.touched), s.pixels()))
        s.close()
    assert "SCN_MODE_UMS_process" in seen[0][0] and "SCN_MODE_USBDAC_process" not in seen[0][0], seen[0][0]
    assert seen[0] == seen[1], [x[0] for x in seen]


def part_replug():
    """The player restarts its DAC screen by itself, for instance after waking up."""
    for where in ("settings", "editor", "system"):
        s = new(allow=RESTARTS)
        enter(s)
        if where != "settings":
            top(s, "jet" if where == "editor" else "system")
        if where == "editor":
            s.tap(436, 166)
            s.tick(14)
        s.m.call("SCN_FLASH_process_launcher_start")
        s.tick(6)
        s.tap(420, 608)
        s.tick(6)
        assert on_dac(s), where
        enter(s)
        assert not on_dac(s)
        leave(s)
        assert on_dac(s), where
        assert not changed(s)
        done(s)


def part_monkey(seed=1, steps=100, tuned=""):
    r = random.Random(int(seed))
    s = new(cfg=settings(bool(tuned)))
    enter(s)
    visits = 0
    for i in range(int(steps)):
        a = r.random()
        x, y = r.randrange(480), r.randrange(800)
        if r.random() < 0.2:
            x, y = 438, 80
        if a < 0.62:
            s.tap(x, y, hold=r.choice((1, 2, 2, 3, 40)))
        elif a < 0.76:
            s.drag(x, y, r.randrange(480), r.randrange(800), steps=r.randrange(2, 8))
        elif a < 0.84:
            s.wheel(r.choice((-3, -1, 1, 2)))
            if r.random() < 0.6:
                s.wheel_stops()
        elif a < 0.89:
            s.volume(r.choice((-2, 1, 2)))
        elif a < 0.95:
            key(s, r.choice(KEYS + ["MENU"]), r.random() < 0.3)
        else:
            s.run_ms(1300)
        s.tick(r.randrange(0, 6))
        assert not s.touched, (i, s.touched)
        if on_dac(s):
            visits += 1
            s.tick(2)
            enter(s)
        w = s.words()
        for k in range(16):
            e = s.effect(k)
            assert all(0 <= g <= 24 for g in e[6:16]) and all(0 <= g <= 2 for g in e[16:36]), (i, k, e)
            assert all(0 <= e[j] <= m for j, m in LIMITS), (i, k, e)
        assert 0 <= w[PAN] <= 20 and 0 <= w[FILTER] <= 6 and 0 <= w[BRIGHT] <= 9 and 0 <= w[EFF] < 66, i
    s.run_ms(2500)
    home(s)
    same = [i for i in range(TABLE + 39 * 16, TABLE + 39 * 66) if w[i] != s.before[i]]
    assert not same, "factory effects changed"
    assert s.m.call("setting_SaveUserSetting") != -1
    print("seed", seed, "visits to the DAC screen", visits)
    done(s)


def part_names(slots=1):
    """The wheel goes through every effect in order and the screen names each one, whatever the number of user effects."""
    s = new(slots=int(slots))
    users = s.m.call("setting_GetUserPresetNum")
    order = list(range(users)) + list(range(16, 66))
    s.m.call("setting_SetJetEffectIndex", 0, 1)
    seen = []
    enter(s)
    leave(s)
    for i, effect in enumerate(order[:users + 6]):
        if i:
            s.wheel(3)
            s.wheel_stops()
            s.run_ms(2500)
        assert s.words()[EFF] == effect, (i, effect, s.words()[EFF])
        seen.append(text_area(s))
    assert len(set(seen)) == len(seen), "two effects look the same"
    print(slots, "->", users, "user effects, each named, then the factory ones")
    done(s)


if __name__ == "__main__":
    globals()["part_" + sys.argv[1]](*sys.argv[2:])
    print("ok", *sys.argv[1:])
