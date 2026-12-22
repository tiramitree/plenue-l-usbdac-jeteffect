# SPDX-License-Identifier: GPL-2.0-only
"""Give the USB DAC screen the effect wheel and a way into the player's own settings.

Input: dac_popup.swf, launcher.swf and music.swf from System/FlashUI in your own copy of PLENUE_L_1.40.zip.

The round icon on the DAC screen gets the gear of the player's playing screen (music.swf) and opens
setting.swf (settings) and music.swf (user JetEffect editor), which are loaded from the player as they are.
dac_popup.swf gets the shared functions those two need, copied from the stock launcher.swf, and a short
script for the way in and out.

The DAC screen stays loaded underneath. Replacing it from a script leaves slot 0 of the engine's movie
table empty, and then every gotoAndStop on every screen is skipped (check at 0x1bb098 in EmflashApp).
"""
import struct
import tarfile
import zipfile
import zlib
from io import BytesIO

import as2
from swftags import place, sprite, tag, walk

SCREENS = ("dac_popup.swf", "launcher.swf", "music.swf")
STOCK_NAMES = tuple(f"User {i}" for i in range(1, 7))


def firmware_file(firmware, name):
    """A file from the update package, e.g. System/FlashUI/dac_popup.swf."""
    with zipfile.ZipFile(firmware) as outer:
        with tarfile.open(fileobj=BytesIO(outer.read("PLENUE_L_FW"))) as inner:
            member = next(m for m in inner.getmembers() if m.name.lstrip("./") == name)
            return inner.extractfile(member).read()


def unpack(swf):
    return swf[:8] + (zlib.decompress(swf[8:]) if swf[:3] == b"CWS" else swf[8:])


def first_tag(data):
    return 8 + (5 + 4 * (data[8] >> 3) + 7) // 8 + 4


def script_of(data):
    """(start of tag, actions, end of tag) of the main script."""
    for code, at, body, size in walk(data, first_tag(data), len(data)):
        if code == 12:
            return at, data[body:body + size], body + size
    raise SystemExit("no script")


def without_call(actions, name):
    """Cut the one top-level call name() out of a main script; returns (before, after)."""
    pool = actions[5:3 + struct.unpack_from("<H", actions, 1)[0]].split(b"\0")
    i = pool.index(name.encode())
    ref = b"\x08" + bytes([i]) if i < 256 else b"\x09" + struct.pack("<H", i)
    call = b"\x96" + struct.pack("<H", 9 + len(ref)) + b"\x06" + bytes(8) + ref + b"\x3d\x17"
    if actions.count(call) != 1:
        raise SystemExit(f"{name}() is not called exactly once")
    return actions.split(call)


SCRIPT = '''
# Names for the first six user effects, see put_effects.py; the rest keep the stock names.
def dacset_name(index):
    if num(index) < NAMED and num(index) < num(fs("GetJetUserPresetNum")):
        return _global.dacset_names[num(index)]
    return _global.dacset_name_stock(index)


def dacset_label():
    if not _global.dacset_open:
        MCPopupDAC.MCInfo.TXHz.text = "JetEffect  " + _global.get_jet_str_name(num(fs("GetJetEffectIndexEx")))


def dacset_indicator():
    _global.dacset_indicator_stock()
    dacset_label()


def dacset_status():
    dacset_status_stock()
    dacset_label()


# The play, next and previous keys would start a song from the player's own memory.
def dacset_key(key):
    if key == _global.KEY_PLAY_SHORT or key == _global.KEY_PLAY_LONG:
        return 0
    if key == _global.KEY_FF_SHORT or key == _global.KEY_FF_LONG:
        return 0
    if key == _global.KEY_REW_SHORT or key == _global.KEY_REW_LONG:
        return 0
    _global.dacset_key_target(key)


def dacset_keys(target):
    if _global.dacset_open:
        _global.dacset_key_target = target
        _global.dacset_keys_stock(dacset_key)
    else:
        _global.dacset_keys_stock(target)


# The wheel's previous / next and rewind / forward lists work on that same song list.
def dacset_wheel_show():
    mode = num(fs("GetEtcMultiWheelMode"))
    if mode != _global.MULTI_WHEEL_MODE_PREV_NEXT and mode != _global.MULTI_WHEEL_MODE_REW_FF:
        dacset_wheel_show_stock()


# Rows that do nothing, or harm, while the player is a USB DAC are left off the lists: what only concerns
# songs in the player, the whole AI menu, hearing protection and the multifunction button, language (would
# restart the interface), USB mode (leaves a dead screen), and database update, load default, format and
# information at the end of System. dacset_rows says which of the player's own rows stands on each line.
def dacset_hidden(menu, row):
    if menu == 0:
        return num(fs("GetEtcSettingMenuId", row)) == _global.SETTING_MENU_ID_AI_AUDIO
    if menu == _global.SETTING_MENU_ID_MUSIC:
        return row < 4
    if menu == _global.SETTING_MENU_ID_DISPLAY:
        return row == 0 or row == 3
    if menu == _global.SETTING_MENU_ID_SYSTEM:
        return row < 2 or row == 7 or row > 9
    return False


def dacset_fill():
    rows = new("Array")
    menu = _level1.dacset_menu
    step = num(_level1.gCurrentStep)
    if step == 0 or (step == 1 and (menu == _global.SETTING_MENU_ID_MUSIC or menu == _global.SETTING_MENU_ID_DISPLAY or menu == _global.SETTING_MENU_ID_SYSTEM)):
        for i in range(num(_level1.m_list_cnt)):
            if not dacset_hidden(menu, i):
                rows.push(i)
        _level1.m_list_cnt = rows.length
        _level1.dacset_rows = rows
    else:
        _level1.dacset_rows = None


# The stock function hides a line when its row is not below the count, so the count is lifted meanwhile.
def dacset_line(stock, line, index):
    count = num(_level1.m_list_cnt)
    if _level1.dacset_rows == None:
        stock.call(_level1, line, index)
    elif num(index) < count:
        _level1.m_list_cnt = 1000
        stock.call(_level1, line, _level1.dacset_rows[num(index)])
        _level1.m_list_cnt = count
    else:
        stock.call(_level1, line, 1000)


def dacset_line0(line, index):
    dacset_line(_level1.dacset_line0_stock, line, index)


def dacset_line1(line, index):
    dacset_line(_level1.dacset_line1_stock, line, index)


# Called with the row the player names as the current one.
def dacset_current(row):
    index = num(row)
    if _level1.dacset_rows != None:
        index = 0
        for i in range(num(_level1.dacset_rows.length)):
            if _level1.dacset_rows[i] == num(row):
                index = i
    _level1.dacset_current_stock(index)


def dacset_next(index):
    row = num(index)
    if _level1.dacset_rows != None:
        if row < 0 or row >= num(_level1.dacset_rows.length):
            return _level1.m_list_cnt
        row = _level1.dacset_rows[row]
    if num(_level1.gCurrentStep) == 0:
        _level1.dacset_menu = num(fs("GetEtcSettingMenuId", row))
    _level1.dacset_next_stock(row)
    dacset_fill()
    return _level1.m_list_cnt


def dacset_prev():
    _level1.dacset_prev_stock()
    if num(_level1.gCurrentStep) == 0:
        _level1.dacset_menu = 0
    dacset_fill()
    return _level1.m_list_cnt


def dacset_yes():
    if _level1.gCurrentStep == 1:
        _level1.MCPopupOX._visible = False
    else:
        this.dacset_yes_stock()


# setting.swf calls wheel_init once its own functions exist.
def dacset_wheel_init(vol, multi):
    if _global.dacset_open and _global.GetCurrentLauncherMode() == _global.MODE_SETTING and not _level1.dacset_ready:
        _level1.dacset_ready = True
        _level1.dacset_next_stock = _level1.go_next_step
        _level1.dacset_prev_stock = _level1.go_prev_step
        _level1.go_next_step = dacset_next
        _level1.go_prev_step = dacset_prev
        _level1.dacset_line0_stock = _level1.GetSettingName
        _level1.dacset_line1_stock = _level1.GetSettingStep1Name
        _level1.dacset_current_stock = _level1.SetCurrentIndex
        _level1.GetSettingName = dacset_line0
        _level1.GetSettingStep1Name = dacset_line1
        _level1.SetCurrentIndex = dacset_current
        # The first list is drawn already. Coming back from the editor it is the JetEffect list, which stays whole.
        _level1.dacset_menu = 0
        if num(_level1.gCurrentStep) == 0:
            dacset_fill()
            _level1.SetBrowserListMC()
            _level1.SetCurrentIndex(_level1.m_list_cur_index)
            _level1.DisplayCurrentList()
            _level1.InitializeScrollBar()
            _level1.DrawScrollBar()
        else:
            _level1.dacset_rows = None
        _level1.MCPopupOX.MCBtnYes.dacset_yes_stock = _level1.MCPopupOX.MCBtnYes.onRelease
        _level1.MCPopupOX.MCBtnYes.onRelease = dacset_yes
    return _global.dacset_wheel_stock(vol, multi)


def dacset_start():
    main()
    _global.wheel_init(MCCon.wheel_popup_vol, MCCon.wheel_popup_multi)
    MCCon.wheel_popup_vol.jet_vol.preset_name._visible = True


def dacset_enter():
    if not _global.dacset_open:
        _global.dacset_open = True
        MCCon._visible = False
        UISTR_Load()
        LoadConfiguration()
        RegisterSystemTickTimer()
        _global.user_eq_setting_view_set_caller_mode(_global.MODE_NONE)
        _global.dacset_load_stock(_global.MODE_SETTING)


# Back to the connected screen, without touching the USB connection.
def dacset_leave():
    global m_usb_mode, m_USBDACCURLIMIT_Setting_Val
    _global.RemovePopupMC()
    _global.RemoveKeyListener()
    _global.RemoveTouchListener()
    _level1.onUnload()
    _level1.onUnload = None         # else it runs again when the level really goes, and takes the new key listener away
    dacset_unload()
    # The editor locks the effect wheel while it is open, the other two belong to the closed screens.
    _global.wheel_set_callback_func(_global.FUNCID_MULPOPUP_CHECKKEYLOCK, None)
    _global.wheel_set_callback_func(_global.FUNCID_MULPOPUP_ONHIDE, None)
    _global.wheel_set_callback_func(_global.FUNCID_VOLPOPUP_ONHIDE, None)
    MCEmpty.onEnterFrame = None
    _global.dacset_open = False
    MCCon._visible = True
    dacset_start()
    m_usb_mode = USB_DAC
    MCPopupSelect._visible = False
    MCPopupDAC._visible = True
    MCAniDAC.gotoAndPlay(1)
    m_USBDACCURLIMIT_Setting_Val = fs("GetEtcUsbDacPower", "m_USBDACCURLIMIT_Setting_Name", "m_USBDACCURLIMIT_Setting_Val_Str")
    dac_update_status()


# Settings and the JetEffect editor opened from them load as usual; any other screen (the round
# "now playing" button, the quick button, the menu key) means back to the DAC screen.
def dacset_load(mode, name):
    if not _global.dacset_open:
        return 0
    if mode == _global.MODE_SETTING:
        _global.dacset_load_stock(mode)
    elif mode == _global.MODE_MUSIC and _global.user_eq_setting_view_get_caller_mode() == _global.MODE_SETTING:
        _global.dacset_load_stock(mode)
    else:
        dacset_leave()


_global.dacset_open = False
_global.dacset_names = NAMES
_global.dacset_name_stock = _global.get_jet_str_name
_global.get_jet_str_name = dacset_name
get_jet_str_name = dacset_name
_global.dacset_load_stock = _global.LoadSWF
_global.LoadSWF = dacset_load
_global.dacset_wheel_stock = _global.wheel_init
_global.wheel_init = dacset_wheel_init
dacset_wheel_show_stock = wheel_multi_popup_show
wheel_multi_popup_show = dacset_wheel_show
_global.dacset_keys_stock = _global.RegisterKeyListener
_global.RegisterKeyListener = dacset_keys
_global.gfn_Key_CreateKeyListner = dacset_keys
_global.dacset_indicator_stock = _global.indicator_update_jet_preset_name
_global.indicator_update_jet_preset_name = dacset_indicator
indicator_update_jet_preset_name = dacset_indicator
dacset_status_stock = dac_update_status
dac_update_status = dacset_status
MCAniDAC.onRelease = dacset_enter
dacset_start()
'''
KNOWN = ("main", "UISTR_Load", "LoadConfiguration", "RegisterSystemTickTimer", "dac_update_status", "dacset_status_stock", "dacset_unload", "wheel_multi_popup_show", "dacset_wheel_show_stock")


def bitmap(data, cid):
    """(width, height, ARGB bytes, start of the packed pixels, start of tag, end of tag) of a 32-bit picture."""
    for code, at, body, size in walk(data, first_tag(data), len(data)):
        if code == 36 and struct.unpack_from("<HB", data, body) == (cid, 5):
            w, h = struct.unpack_from("<HH", data, body + 3)
            return w, h, zlib.decompress(data[body + 7:body + size]), at, body + size
    raise SystemExit(f"no picture {cid}")


def with_gear(data, music):
    """Picture 36 is the little black box inside the round DAC icon. Same picture, same size, but the gear."""
    w, h, box, at, end = bitmap(data, BOX)
    gw, gh, gear, _, _ = bitmap(music, GEAR)
    used = lambda px, w, h: [(i % w, i // w) for i in range(w * h) if px[4 * i] > 8]
    middle = lambda xy: [(min(v) + max(v) + 1) / 2 for v in zip(*xy)]
    (bx, by), dots = middle(used(box, w, h)), used(gear, gw, gh)
    gx, gy = middle(dots)
    dx, dy = round(bx - gx), round(by - gy)
    strongest = max(gear[4 * (y * gw + x)] for x, y in dots)
    new = bytearray(4 * w * h)
    for x, y in dots:       # black; the gear itself is slightly see-through in music.swf
        new[4 * ((y + dy) * w + x + dx)] = min(255, gear[4 * (y * gw + x)] * 255 // strongest)
    return data[:at] + tag(36, struct.pack("<HBHH", BOX, 5, w, h) + zlib.compress(bytes(new), 9), long=True) + data[end:]


BOX, GEAR = 36, 1950


def patch(dac, launcher, music, names=STOCK_NAMES):
    """names: what the first six user effects are called on this screen."""
    script = SCRIPT.replace("NAMES", repr(list(names))).replace("NAMED", str(len(names)))
    data = with_gear(unpack(dac), unpack(music))
    at, own, end = script_of(data)
    own, rest = without_call(own, "main")
    if rest != b"\0":
        raise SystemExit("stock dac_popup.swf ends differently")
    shared = b"".join(without_call(script_of(unpack(launcher))[1], "InitializeLauncher"))
    unload = as2.push("dacset_unload") + as2.function("", [], as2.rec(0x83, b"\0_level1\0")) + b"\x1d"
    ids = [struct.unpack_from("<H", data, b)[0] for c, _, b, _ in walk(data, first_tag(data), len(data)) if c in (2, 22, 32, 37, 39, 48, 75, 10, 11, 33)]
    empty = max(ids) + 1
    new = (sprite(empty, []) + place(empty, 900, name="MCEmpty") + tag(12, own + b"\0", long=True) + tag(12, shared, long=True)
           + tag(12, unload + as2.compile_script(script, KNOWN) + b"\0", long=True))
    out = data[:at] + new + data[end:]
    return b"CWS" + out[3:4] + struct.pack("<I", len(out)) + zlib.compress(out[8:], 9)
