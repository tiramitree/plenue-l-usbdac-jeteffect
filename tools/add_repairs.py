# SPDX-License-Identifier: GPL-2.0-only
"""Add three repairs of the player's own program and one of this library to libpljet.so. make_package.py calls this.

mute mark: the player mutes itself when it notices the USB cable and again when it sets up its sound part.
Only the mute that finds the sound still on leaves a mark (0x109d97c), and only with that mark does
touching USB DAC take the mute off. Setting up the sound part clears the mark. When the cable is noticed
first the mark is gone, and USB DAC mode stays silent until the player is switched off. The repair takes
out the one branch that skips the mark.

headroom step: for effects that lift something the player lowers the signal and raises the DAC volume by
as much. With the USB cable in it skips this: such effects clip, and a step taken while switching on is
never given back, so every effect but Normal plays 6 or 12 dB too quietly. The repair answers the four
questions "is the cable out?" in the volume code with yes. The function that answers is left alone,
because charging and storage mode use it too.

storage power: going into USB storage mode the player calls CW_GAPLESS_SET_HW_MUTE_ALL. Besides muting both outputs
it sends ioctl 0x60 (CW_IOCTL_SET_FPOWEROFF), and the kernel switches off the amplifiers and both supplies of the
output stage. Nothing in the player switches those supplies on again, so USB DAC chosen later in the same boot
stays silent until the player is switched off. The repair leaves out that call in storage_dev_connect_ums and in
HAL_Set_UMS_Mount_State. In storage mode nothing plays, so the output stage stays as it is while the player sits
with the cable in; USB DAC unmutes it on entry as before. Shutting down still powers it off.

pause: the library used to stop the DAC with snd_pcm_drop + snd_pcm_prepare once the phone had sent nothing
for 1.5 s. The driver of firmware 1.40 leaves its DMA where it was (only hw_params sets it back) while ALSA
counts from 0. When the music came back, the first 0.2 to 0.5 s were often lost in a row of interruptions.
Now stream() ends 0.1 s after the buffer has run low, as it does when the phone closes the connection, and
worker() opens the DAC again at once. In src/pljet.c it would read, in stream():

    if (quiet > 100)        /* instead of: if (quiet > 1500) { drop; prepare; playing = 0; quiet = 0; continue; } */
            break;

It is two changed instructions here and not a change of src/pljet.c, so that prebuilt/libpljet.so stays the
build of src/pljet.c that every address in this file belongs to.

The three repairs change the running program in memory only, and only where every instruction reads as expected.
Their code is added here, after the compiled library, and not in src/pljet.c, because it was written and
tested without a compiler. It runs in pljet_init() right after keep_effect_on_entry():

    for each repair:
        check every word; if one differs, note "... not ..." and go on
        mprotect(page, 4096, READ | WRITE | EXEC); store the words; mprotect(page, 4096, READ | EXEC)
        cacheflush(page, page + 4096); note "..."
"""
import hashlib
import struct

COMPILED = "f6429b78c42f54c06dfb14eff4f8ee33"       # prebuilt/libpljet.so, the build the addresses below belong to
PAUSE = {0x1970: (0xE30035DC, 0xE3003064),          # movw r3, #1500 -> #100
         0x1978: (0x8A00018D, 0x8AFFFFA3)}          # bhi drop and prepare -> bhi the end of stream()
HOOK, CODE = 0x10A4, 0x2540                         # after keep_effect_on_entry(); the free space after the program
CALLS = {"mprotect": 0xE70, "syscall": 0xF54, "note": 0x128C}
TEXT = 24                                           # bytes for each note


def branch(at, to, op=0xEB000000):
    return op | (to - at - 8) // 4 & 0xFFFFFF


CABLE_OUT = 0x272FC                                 # get_state_ums_cable()
# page, {address: (instruction in the player, new instruction)}, note when done, note when left alone
REPAIRS = (
    (0x4C000, {0x4C230: (0xE3500001, 0xE3500001),   # cmp r0, #1 is only checked
               0x4C234: (0x0A000006, 0xE320F000)},  # beq -> nop
     "mute mark repaired", "mute mark not repaired"),
    (0x18000, {at: (branch(at, CABLE_OUT), 0xE3A00001) for at in (0x18C60, 0x18C78, 0x18E7C, 0x18E94)},     # -> mov r0, #1
     "headroom step on", "headroom step not on"),
    (0x22000, {at: (branch(at, 0x4B2E4), 0xE320F000) for at in (0x22288, 0x22C98)},             # bl CW_GAPLESS_SET_HW_MUTE_ALL -> nop
     "storage power kept", "storage power not kept"),
)

PROGRAM = """
        E92D41F0  push {r4, r5, r6, r7, r8, lr}
        table     r4
next:   E4945004  ldr r5, [r4], #4              page, 0 ends the table
        E3550000  cmp r5, #0
        beq end
        E4946004  ldr r6, [r4], #4              number of words
        E1A07004  mov r7, r4
        E1A08006  mov r8, r6
check:  E8B70007  ldm r7!, {r0, r1, r2}         offset, expected, new
        E7950000  ldr r0, [r5, r0]
        E1500001  cmp r0, r1
        bne left
        E2588001  subs r8, r8, #1
        bne check
        E1A00005  mov r0, r5
        E3A01A01  mov r1, #0x1000
        E3A02007  mov r2, #7
        bl mprotect
        E3500000  cmp r0, #0
        bne left
        E1A07004  mov r7, r4
        E1A08006  mov r8, r6
put:    E8B70007  ldm r7!, {r0, r1, r2}
        E7852000  str r2, [r5, r0]
        E2588001  subs r8, r8, #1
        bne put
        E1A00005  mov r0, r5
        E3A01A01  mov r1, #0x1000
        E3A02005  mov r2, #5
        bl mprotect
        E3000002  movw r0, #2                   0xf0002, cacheflush
        E340000F  movt r0, #0xf
        E1A01005  mov r1, r5
        E2852A01  add r2, r5, #0x1000
        E3A03000  mov r3, #0
        bl syscall
        E3A07000  mov r7, #0
        b tell
left:   E3A07018  mov r7, #0x18
tell:   E0866086  add r6, r6, r6, lsl #1
        E0844106  add r4, r4, r6, lsl #2
        E0840007  add r0, r4, r7
        bl note
        E2844030  add r4, r4, #0x30
        b next
end:    E8BD41F0  pop {r4, r5, r6, r7, r8, lr}
        E28D6028  add r6, sp, #0x28             the instruction the hook replaced
        E12FFF1E  bx lr
"""


def code():
    labels, lines = dict(CALLS), []
    for line in PROGRAM.strip().splitlines():
        if ":" in line.split()[0]:
            name, line = line.split(":", 1)
            labels[name.strip()] = CODE + 4 * len(lines)
        lines.append(line.split())
    ops = {"bl": 0xEB000000, "b": 0xEA000000, "beq": 0x0A000000, "bne": 0x1A000000}
    out = b""
    for n, (first, second, *_) in enumerate(lines):
        at = CODE + 4 * n
        if first == "table":
            word = 0xE28F4000 | (len(lines) - n) * 4 - 8        # add r4, pc, #...
        elif first in ops:
            word = branch(at, labels[second], ops[first])
        else:
            word = int(first, 16)
        out += struct.pack("<I", word)
    for page, words, *notes in REPAIRS:
        out += struct.pack("<2I", page, len(words))
        for at, (was, new) in words.items():
            out += struct.pack("<3I", at - page, was, new)
        for text in notes:
            out += text.encode().ljust(TEXT, b"\0")
    return out + bytes(4)


def add_repairs(library):
    if hashlib.md5(library).hexdigest() != COMPILED:
        raise SystemExit("prebuilt/libpljet.so is another build than the one tools/add_repairs.py was written for.\n"
                         "Use --without-repairs, or work out HOOK and CALLS for your build.")
    new, out = code(), bytearray(library)
    size = 0x2538
    # First program header, at 0x34: type, offset, address, address, size in the file, size in memory.
    if struct.unpack_from("<6I", out, 0x34) != (1, 0, 0, 0, size, size) or any(out[size:CODE + len(new) + 64]):
        raise SystemExit("libpljet.so has no room for the repairs")
    out[CODE:CODE + len(new)] = new
    struct.pack_into("<2I", out, 0x34 + 16, CODE + len(new), CODE + len(new))
    struct.pack_into("<I", out, HOOK, branch(HOOK, CODE))
    for at, (was, new) in PAUSE.items():
        if struct.unpack_from("<I", out, at)[0] != was:
            raise SystemExit(f"libpljet.so has something else at {at:#x}")
        struct.pack_into("<I", out, at, new)
    return bytes(out)
