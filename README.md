# JetEffect in USB DAC mode for the COWON PLENUE L

[中文说明](README.zh-CN.md)

Used as a USB DAC, the PLENUE L plays the sound of your phone or computer without its JetEffect
sound processing. This adds it: USB audio goes through the player's own JetEffect engine, and the
multi-function wheel picks any of its effects on the USB DAC screen. A gear on that screen opens the
player's own settings and JetEffect equalizer, so effects can be edited while the music plays.

    phone -> USB -> virtual sound card -> the player's own JetEffect -> DAC

Nothing is installed on the phone or computer, and no system partition is written. The change is made
in memory at every start, by one script and one folder on the player's own drive. Delete them and the
player is stock again.

## Read this first

- **Only for firmware 1.40.** Every start compares checksums; if anything differs, the player stays stock.
- **Experimental, at your own risk.** It has been used on one PLENUE L. An early version froze the
  player when the cable was pulled; holding play/pause and next together for 6 seconds restarted it.
  The cause was fixed and a watchdog was added, but nobody can promise the same for your player.
- Not made or supported by COWON. This repository contains no COWON files: you need your own copy of
  the firmware 1.40 update package.

## Install

1. Get `PLENUE_L_1.40.zip`, the official update package, and Python 3.9 or later.
2. Build the folder for the player:

       python make_package.py PLENUE_L_1.40.zip

   This version works for one start and then retires itself. When you are happy with it, build it
   again with `--every-boot`.
3. Connect the player in USB storage mode. Make sure there is no `*_FW` or `*_FW_key` file at the top
   level of its drive. Copy `package/cowonegg.sh` and `package/pljet` there.
4. Eject it, switch the player **off completely**, and switch it on.
5. Connect the phone, choose USB DAC, and turn the wheel. The round icon with the gear at the lower right
   opens the settings; the ▶ at the top right there leads back. The phone stays connected.

### Optional: six tuned effects

They go into User 1-6 of the player's settings file. With the player in USB storage mode, copy
`System/user_setting.cfg` from its drive to the computer and keep that copy. Then build with

    python make_package.py PLENUE_L_1.40.zip --effects user_setting.cfg

and also copy `package/System/user_setting.cfg` over the one on the player. Do it in one go: a file made from
older settings would bring those back. Only slots that are still flat are filled, everything else stays.
Rebuilding later, for instance with `--every-boot`, needs `--effects` and a fresh copy again, else the screen
calls them User 1-6.

| Slot | Effect | Sound |
|---|---|---|
| 1 | Full Body | fuller below 500 Hz, a little more treble |
| 2 | Azure | open, slightly lifted mids, wider |
| 3 | Scarlet | warm and full, softer treble |
| 4 | Groove | moderate V shape |
| 5 | Night | for listening quietly (ISO 226, 60 against 75 phon) |
| 6 | Soft BBE | BBE at 4 of 10 |

All six are about as loud as Normal: within 1 dB at 44.1 and 48 kHz, about 1.5 to 2 dB quieter at 96 kHz (simulated).

## Remove

Delete `cowonegg.sh` and `pljet` from the player's drive, switch it off completely, and switch it on.
The tuned effects are ordinary user effects: flatten them in the player, or copy your saved
`user_setting.cfg` back.

If three starts in a row do not finish, it stays off by itself. `pljet/boot.txt` says what happened at
the last start, `pljet/dac.txt` describes the last USB DAC session.

## The settings in USB DAC mode

These are the player's own screens, loaded from the player as they are. Rows that do nothing, or do harm, while
it is a USB DAC are left off the lists. Outside USB DAC mode everything is there as before.

| Menu | Shown | Left off |
|---|---|---|
| JetEffect 7 | everything, with the equalizer of each user effect | |
| Music | Headphone mode, DAC filter rolloff | Skip interval, Seek interval, Resume, Remove silence |
| Display | Brightness, User presets | Language (restarts the interface), Show song change |
| Timer | everything | |
| AI Audio | | the whole menu: it is about songs in the player |
| System | Button lock, Locked screen, Multi wheel, Audio L/R, LED, USB DAC Power, Optical output | Hearing Protection, Multi button, USB mode (leaves a dead screen), Database update, Load defaults, Format, Information |

The play, next and previous buttons do nothing on these screens; they would start a song from the player.

Three things the untouched player does as well:

- With the screen off the wheel does not change the effect. Volume works.
- An effect is applied about a second after the last click. If the screen is switched off within that second,
  the list stays on the screen afterwards; turn the wheel once more.
- With the cable in, holding the power button does not switch the player off. Pulling the cable does.

## Three repairs of the player itself

All three faults are in the stock program and show in USB DAC mode. They are repaired in memory
(`tools/add_repairs.py`), and only where the program reads exactly as expected.

- **No sound at all until the next power-off.** If the player notices the USB cable before its sound part
  is ready, it forgets that it muted itself. This happens on some starts with the cable already plugged in.
  `pljet/dac.txt` starts with `mute mark repaired` when the repair is on.
- **Effects too quiet, or clipping.** With the USB cable in, the player skips its own headroom step: effects
  that lift something clip, and when it was switched on with an effect selected, everything but Normal plays
  6 or 12 dB too quietly. `pljet/dac.txt` says `headroom step on`.
- **No sound in USB DAC mode after USB storage mode.** Going into storage mode, the player switches off the
  amplifiers and both supplies of its output stage (ioctl 0x60), and nothing switches the supplies on again
  until it is switched off. USB DAC chosen later in the same boot played into a dead output stage. The repair
  leaves that switch-off out; shutting down still does it. `pljet/dac.txt` says `storage power kept`.

**Turn the volume down before trying effects.** The factory effects are now as loud as in normal playback:
up to 9 dB louder than Normal.

## The start of the music after a pause

The first version published here often lost the first 0.2 to 0.5 seconds when music went on after a pause of more
than 1.5 seconds; `xruns` in `pljet/dac.txt` counted up. The library stopped the DAC in a way after which the stock
driver does not go back to the start of its buffer. It now closes the DAC in a pause and opens it again at once.
If you have an older package on the player, build it again and copy `cowonegg.sh` and `pljet` once more.

## Known limits

- At 96 kHz the first moment after a pause can still be interrupted. It does not happen at 44.1 or 48 kHz.
- A gap in the audio shorter than about 0.2 seconds (the phone stalls, a song is skipped, or play is pressed right
  after pause) can be followed by one or a few short interruptions. In simulation this happened after about a
  quarter of such gaps; the library before the pause fix had it more often.
- The names of the tuned effects show only on the USB DAC screen, and only if the package was built with
  `--effects`. The player's own lists call them User 1-6.
- `src/pljet.c` still contains an older set (`my_effects`) that never reaches the player: the lock it waits for
  does not exist in USB DAC mode, so it gives up. `tools/put_effects.py` replaces it.
- With an effect on, the player's engine works on 16-bit samples, also when 24-bit audio comes in.
  With Normal, 24-bit audio stays 24-bit.
- The headroom step raises the noise floor of quiet passages with strong effects (up to about 17 dB in
  simulation, still some 60 dB below the music). Many neighbouring equalizer bands all at +6 can still clip,
  and near maximum volume there is no headroom left. The player does the same in normal playback.
- Above 48 kHz the player's effects also lower the highest frequencies (about 2 dB at 12.5 kHz and
  6 dB at 20 kHz, measured at 96 kHz).
- Azure, Scarlet and Groove are named after listening impressions of AK4191 modulator settings. They
  are equalizer settings, not AKM's algorithms; the PLENUE L has an ES9038PRO.

## How it works

| File | Purpose |
|---|---|
| `device/cowonegg.sh` | The player runs this file at start. It checks everything, then changes memory only |
| `src/pl_jetpipe.c` | Virtual sound card: takes the USB audio the kernel would send straight to the DAC |
| `src/pljet.c` | Loaded into the player's program: sends that audio through its playback processing |
| `tools/add_repairs.py` | Adds the three repairs and the pause fix above to the compiled library when the package is built |
| `tools/patch_dac_popup.py` | Gives the stock USB DAC screen the wheel list and the way into the settings, using your firmware copy |
| `tools/as2.py`, `tools/swftags.py` | Small ActionScript compiler and SWF writer for it |
| `tools/put_effects.py` | Puts the tuned effects into a copy of the settings file |
| `device/uafsg` | Switches paths when entering and leaving USB DAC mode; stock path if anything is missing |
| `device/guard` | Restarts the player if it hangs after the cable is pulled |

`prebuilt/` holds the two binaries built from `src/`; the repairs are added to `libpljet.so` afterwards.
The pause fix is added the same way, so `prebuilt/libpljet.so` is still the build of `src/`.
To build them yourself and run the tests, see `tools/setup.sh`, `tools/build.sh` and `tests/run.sh`
(Ubuntu 22.04 or WSL). If your compiler makes a different `libpljet.so`, use `--without-repairs`.

What has been tested:

- On one PLENUE L: the wheel, the sound, the mute repair, the gear and the way back, the shortened lists, and the
  loudness of the tuned effects. Loudness was judged by ear; the dB figures above are simulated.
- Off-device, the player's own program run by an emulator (`tests/run.sh screens`): every control of the
  equalizer, every row shown, random touches and buttons, and whole evenings from power-on to unplugging with
  music coming in. After each step all 32000 bytes of the settings are compared. Without a cable, 17 screens are
  the same, pixel by pixel, as on the untouched player. The kernel driver, the ALSA library and the chips are
  not part of this.
- The pause fix only in that emulator so far, with a DAC buffer that follows the driver in firmware 1.40:
  64 pauses of 0.14 to 5.7 seconds, all but one longer than 0.2 seconds, at 44.1 and 48 kHz without an
  interruption. The library before it fails the same test. Shorter gaps are under Known limits.
- The storage repair only in that emulator so far (`evening storage`), with the supplies switched as the kernel of
  firmware 1.40 does it, read from its code: the untouched player stays silent, the repaired one plays.
- The start script, without QEMU (`tests/test_start.sh`): on, off after three bad starts, damaged or missing
  files, a waiting firmware update, recovery, and the one-boot trial.
- The tests that need QEMU last ran before the repairs and the last change to the start script.

## License

GPL-2.0-only, see [LICENSE](LICENSE). COWON, PLENUE, JetEffect and BBE belong to their owners.
