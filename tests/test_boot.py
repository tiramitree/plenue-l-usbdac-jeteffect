# SPDX-License-Identifier: GPL-2.0-only
"""Boot the PL root filesystem in a sandbox and check cowonegg.sh and uafsg.

rc.local, launcher.sh, stock uafsg and busybox are the player's own files, run
under qemu-arm. The sandbox has exactly the commands of the firmware's RAM disk and
init's PATH: PL has no cmp, head, tail, printf or basename. Hardware commands and
EmflashApp are stand-ins. What is tested is ./package, as make_package.py wrote it.
"""
import concurrent.futures
import hashlib
import os
import pathlib
import re
import shutil
import subprocess
import sys

from paths import PACKAGE, QEMU, ROOT as RUNTIME, WORK as BUILD

WORK = BUILD / "test-boot"
STOCK_SWF = b"stock dac screen"
CW = "sys/devices/virtual/detect_pin/cw_ioctl"

SHIM = r"""
#include <string.h>
#include <unistd.h>
int main(int c, char **v, char **e)
{
	char *n[c + 8], *b = strrchr(v[0], '/');
	int i = 0, k;
	b = b ? b + 1 : v[0];
	if (*b == '-') b++;
	n[i++] = "/.qemu"; n[i++] = "-r"; n[i++] = "3.4.35-tcc"; n[i++] = "-0"; n[i++] = b; n[i++] = "/.busybox";
	for (k = 1; k < c; k++) n[i++] = v[k];
	n[i] = 0;
	execve("/.qemu", n, e);
	return 126;
}
"""

STUBS = {
    "udevd": "exit 0", "udevadm": "exit 0", "blkid": "exit 0", "dmesg": "echo kernel line",
    "fpoweroff": 'echo "fpoweroff" >> /calls; /.kill',
    "sleep": 'exec /.sleep "$1"',
    "mv": '[ -f /fail/swap_uafsg ] && [ "$1" = /usr/sbin/uafsg.pl ] && exit 1\nexec /bin/busybox mv "$@"',
    "insmod": r'''echo "insmod $*" >> /calls
n=${1##*/}; n=$(echo "${n%.ko}" | tr - _)
[ -f "/fail/$n" ] && exit 1
[ "$n" = g_audio ] && [ -n "$2" ] && [ -f /fail/fn_play ] && exit 1
echo "$n 1 0 - Live" >> /proc/modules
if [ "$n" = pl_jetpipe ]; then
	mkdir -p /sys/module/pl_jetpipe/parameters
	echo 0 > /sys/module/pl_jetpipe/parameters/reader; echo 0 > /sys/module/pl_jetpipe/parameters/drain
	[ -f /fail/nodes ] || { ln -s /dev/null /dev/pl_jetpipe; ln -s /dev/null /dev/pcmC1D0p; }
fi
exit 0''',
    "rmmod": r'''echo "rmmod $*" >> /calls
[ "$1" = g_audio ] && echo "drain $(cat /sys/module/pl_jetpipe/parameters/drain 2>/dev/null)" >> /calls
[ "$1" = g_audio ] && [ -f /fail/hang ] && [ -d /pljet ] && /.sleep 100000
n=$(echo "$1" | tr - _)
grep -q "^$n " /proc/modules || exit 1
grep -v "^$n " /proc/modules > /proc/modules.new; cat /proc/modules.new > /proc/modules
[ "$n" = pl_jetpipe ] && rm -rf /sys/module/pl_jetpipe /dev/pl_jetpipe /dev/pcmC1D0p
[ "$n" = g_audio ] && ( /.sleep 6; echo closed > /proc/asound/card0/pcm0p/sub0/status ) &
exit 0''',
    # The player's own mount, behind the rule in its kernel's graft_tree().
    "mount": r'''echo "mount $*" >> /calls
case "$3" in
/dev/shm/*) [ -f /fail/mount ] || exec /bin/busybox mount "$@" ;;
esac
echo "mount: mounting $3 on $4 failed: Invalid argument" >&2
exit 255''',
    "umount": r'''echo "umount $*" >> /calls
exec /bin/busybox umount "$@"''',
    "amixer": "echo mixer",
}

APP = r'''#!/bin/sh
# EmflashApp stand-in
echo "app preload=${LD_PRELOAD:-none} args=$*" >> /calls
p=${LD_PRELOAD:-none}; unset LD_PRELOAD
[ "$p" = none ] || [ -f /fail/reader ] || echo 1 > /sys/module/pl_jetpipe/parameters/reader
echo "screen $(md5sum /nand1/System/FlashUI/dac_popup.swf | cut -d ' ' -f 1)" >> /calls
if /.umount /mnt/SD0p8; then echo "storage free, $(busybox tail -n 1 /mnt/SD0p8/pljet/boot.txt)" >> /calls; else echo "storage busy" >> /calls; fi
/.mount --bind /mnt/SD0p8 /mnt/SD0p8
[ -f /fail/crash ] && [ "$p" != none ] && exit 139
echo "-- dac on" >> /calls
uafsg on
echo "RUNNING" > /proc/asound/card0/pcm0p/sub0/status
i=0
while [ -f /mnt/SD0p8/pljet/trial ] && [ ! -f /mnt/SD0p8/pljet/state_dac.txt ] && [ $i -lt 50 ]; do /.sleep 20; i=$((i + 1)); done
/.sleep 60
echo "-- dac off" >> /calls
uafsg off
echo "after off: $(cat /proc/asound/card0/pcm0p/sub0/status)" >> /calls
if /.umount /mnt/SD0p8; then echo "storage free again" >> /calls; else echo "storage busy" >> /calls; fi
/.sleep 700
exit 100
'''


def packed(name):
    return PACKAGE / name if name == "cowonegg.sh" else PACKAGE / "pljet" / name


def md5(data):
    return hashlib.md5(data).hexdigest()


def tree(path):
    return {str(p.relative_to(path)): md5(p.read_bytes()) for p in sorted(path.rglob("*")) if p.is_file()}


def prepare():
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    for name, body in (("shim", SHIM), ("napper", """
#include <stdlib.h>
#include <unistd.h>
int main(int c, char **v) { usleep(c > 1 ? atof(v[1]) * 1e6 / 100 : 0); return 0; }
"""), ("killer", """
#include <signal.h>
int main(void) { kill(-1, SIGKILL); return 0; }
""")):
        (WORK / f"{name}.c").write_text(body)
        subprocess.run(["gcc", "-O1", "-static", "-w", f"{WORK}/{name}.c", "-o", f"{WORK}/{name}"], check=True)
    return [(f"{d}/{p.name}", os.readlink(p) if p.is_symlink() else "file")
            for d in ("bin", "sbin", "usr/bin", "usr/sbin") for p in sorted((RUNTIME / d).iterdir())]


def missing_commands(applets):
    """Uses of a busybox applet the player has no command for, in the scripts we install."""
    known = subprocess.run([QEMU, "-L", RUNTIME, RUNTIME / "bin/busybox", "--list"], capture_output=True, text=True, check=True).stdout.split()
    there = {p[0].rpartition("/")[2] for p in applets} | {"addgroup", "adduser", "who", "id", "cut"}
    found = []
    for f in ("cowonegg.sh", "uafsg", "look", "guard"):
        for n, line in enumerate(packed(f).read_text().splitlines(), 1):
            for word in re.findall(r"(?:^|[|&;({!]|\bthen|\bdo|\bif|\belse)\s*(?:exec\s+)?([\w.\[-]+)", line.split(" #")[0]):
                if word in known and word not in there and not line.lstrip().startswith("#"):
                    found.append(f"{f}:{n} {word}")
    return found


def fresh_root(root, applets):
    """RAM root as it is after power-on. The two flash partitions are kept."""
    keep = {}
    for part in ("SD0p7", "SD0p8"):
        if (root / "mnt" / part).exists():
            keep[part] = root.parent / f"{root.name}.{part}"
            shutil.move(root / "mnt" / part, keep[part])
    shutil.rmtree(root, ignore_errors=True)
    for d in ("bin", "sbin", "usr/bin", "usr/sbin", "usr/etc", "lib", "dev/shm", "proc/asound/card0/pcm0p/sub0", "proc/sys/vm", "mnt", "home",
              "fail", "etc", "sys/cw_touch", "sys/class/detect_pin/cw_ioctl", "tmp", CW):
        (root / d).mkdir(parents=True)
    shutil.copytree(RUNTIME / "lib", root / "lib", dirs_exist_ok=True, symlinks=True)
    for f in ("launcher.sh", "usr/etc/rc.local", "usr/sbin/uafsg"):
        shutil.copy(RUNTIME / f, root / f)
        (root / f).chmod(0o755)
    shutil.copy(RUNTIME / "bin/busybox", root / ".busybox")
    shutil.copy(QEMU, root / ".qemu")
    shutil.copy(WORK / "shim", root / "bin/busybox")
    shutil.copy(WORK / "napper", root / ".sleep")
    shutil.copy(WORK / "killer", root / ".kill")
    stubbed = set()
    for path, link in applets:
        name = path.rpartition("/")[2]
        if name in STUBS:
            stubbed.add(name)
            (root / path).write_text(f"#!/bin/sh\n{STUBS[name]}\n")
            (root / path).chmod(0o755)
        elif link.endswith("busybox"):
            (root / path).symlink_to(link)
    assert stubbed == set(STUBS), set(STUBS) - stubbed
    (root / "proc/mounts").write_text("/dev/mmcblk0p8 /mnt/SD0p8 vfat rw 0 0\n/dev/mmcblk0p7 /mnt/SD0p7 vfat rw 0 0\n")
    for f in ("proc/partitions", "proc/cpuinfo", "proc/cmdline", "proc/modules", "calls"):
        (root / f).write_text("")
    (root / "proc/asound/card0/pcm0p/sub0/status").write_text("closed\n")
    for f, v in (("recovery", "0"), ("testmode", "0"), ("detect", "1"), ("modelname", "PLENUE_L"), ("modelarch", "x")):
        (root / CW / f).write_text(v + "\n")
    (root / "sys/cw_touch/fw_path").write_text("/nand2/melfas\n")
    for part, src in keep.items():
        shutil.move(src, root / "mnt" / part)


def install(root, trial):
    p7, p8 = root / "mnt/SD0p7", root / "mnt/SD0p8"
    (p7 / "System/FlashUI").mkdir(parents=True)
    (p7 / "EmflashApp").write_text(APP)
    (p7 / "EmflashApp").chmod(0o755)
    (p7 / "System/FlashUI/launcher.swf").write_text("launcher")
    (p7 / "System/FlashUI/dac_popup.swf").write_bytes(STOCK_SWF)
    (p8 / "pljet").mkdir(parents=True)
    (p8 / "Music").mkdir()
    for f in ("libpljet.so", "dac_popup.swf", "pl_jetpipe.ko", "uafsg", "look", "guard"):
        shutil.copy(packed(f), p8 / "pljet" / f)
        (p8 / "pljet" / f).chmod(0o755)
    shutil.copy(packed("cowonegg.sh"), p8 / "cowonegg.sh")
    (p8 / "cowonegg.sh").chmod(0o755)
    if trial:
        (p8 / "pljet/trial").write_text("")
    listed = ["/mnt/SD0p7/EmflashApp", "/mnt/SD0p7/System/FlashUI/dac_popup.swf", "/launcher.sh", "/usr/sbin/uafsg",
              "/lib/modules/g_audio.ko"] + [f"/mnt/SD0p8/pljet/{f}" for f in ("libpljet.so", "dac_popup.swf", "pl_jetpipe.ko", "uafsg", "look", "guard")]
    (p8 / "pljet/files.md5").write_text("".join(f"{md5((root / f[1:]).read_bytes())}  {f}\n" for f in listed))


def boot(root, applets, fail=(), change=None):
    fresh_root(root, applets)
    if not (root / "mnt/SD0p7").exists():
        raise SystemExit("not installed")
    for f in fail:
        (root / "fail" / f).write_text("")
    if change:
        change(root)
    before = tree(root / "mnt/SD0p7")
    script = f"""
mount --bind {root} {root}; cd {root}
for t in mount umount; do touch .$t; done
cat > .mount <<'X'
#!/.host/ld --library-path
X
mkdir -p .host/lib; cp /lib64/ld-linux-x86-64.so.2 .host/ld
for t in mount umount; do
  cp $(readlink -f $(command -v $t)) .host/$t
  for l in $(ldd $(command -v $t) | grep -o '/[^ ]*' ); do cp -L $l .host/lib/ 2>/dev/null; done
  printf '#!/bin/sh\\nexec /.host/ld --library-path /.host/lib /.host/%s "$@"\\n' $t > .$t; chmod 755 .$t
done
mount --bind mnt/SD0p8 mnt/SD0p8
mount -t tmpfs tmpfs dev/shm
touch dev/null; mount --bind /dev/null dev/null
export PATH=/sbin:/usr/sbin:/bin:/usr/bin HOME=/
timeout 50 chroot . /bin/sh /usr/etc/rc.local > console.txt 2>&1 < /dev/null
wait_for=0
while [ $wait_for -lt 120 ] && ! grep -q '^fpoweroff' calls && ! grep -q b proc/sysrq-trigger 2>/dev/null; do /bin/sleep 0.1; wait_for=$((wait_for+1)); done
"""
    subprocess.run(["unshare", "-Urmpf", "--kill-child", "bash", "-c", script], timeout=110,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    calls = (root / "calls").read_text().splitlines()
    log = root / "mnt/SD0p8/pljet/boot.txt"
    ran = [c for c in calls if c.startswith("app ")]
    after = tree(root / "mnt/SD0p7")
    return {
        "calls": calls, "log": log.read_text().splitlines() if log.exists() else [],
        "on": bool(ran) and "libpljet" in ran[0], "app": bool(ran),
        "screen": next((c.split()[1] for c in calls if c.startswith("screen ")), None),
        "restarted": (root / "proc/sysrq-trigger").exists(),
        "system_same": before == after, "console": (root / "console.txt").read_text(errors="replace"),
        "tries": (root / "mnt/SD0p8/pljet/tries").read_text().strip() if (root / "mnt/SD0p8/pljet/tries").exists() else None,
    }


def is_on(r):
    return r["on"] and r["screen"] == md5(packed("dac_popup.swf").read_bytes()) and r["system_same"]


def is_stock(r):
    pipe_left = sum(c.startswith("insmod /pljet/pl_jetpipe") for c in r["calls"]) and "rmmod pl_jetpipe" not in r["calls"] \
        and "refused" not in " ".join(r["log"])
    g = [c for c in r["calls"] if "g_audio.ko" in c]
    return r["app"] and not r["on"] and r["screen"] == md5(STOCK_SWF) and r["system_same"] and not pipe_left \
        and g == ["insmod /lib/modules/g_audio.ko"]


def between(r, a, b):
    c = r["calls"]
    return c[c.index(a) + 1:c.index(b)] if a in c and b in c else [""]


def corrupt(path):
    def change(root):
        p = root / path
        p.write_bytes(p.read_bytes() + b"\n#\n")
    return change


def put(path, text=""):
    def change(root):
        (root / path).write_text(text)
    return change


def case_trial(root, ap):
    r = boot(root, ap)
    ok = is_on(r) and "player running" in r["log"] and r["tries"] == "0"
    ok &= between(r, "-- dac on", "-- dac off") == [
        "insmod /lib/modules/udc-core.ko", "insmod /lib/modules/dwc_usb3.ko", "insmod /lib/modules/dwc3-tcc.ko",
        "insmod /lib/modules/g_audio.ko fn_play=/dev/pcmC1D0p"]
    ok &= [c for c in r["calls"] if c.startswith("rmmod")] == ["rmmod g_audio", "rmmod dwc3-tcc", "rmmod dwc_usb3", "rmmod udc_core"]
    ok &= "drain 1" in r["calls"] and not r["restarted"]
    ok &= "after off: closed" in r["calls"] and (root / "mnt/SD0p8/pljet/kernel.txt").exists() and "screen ON" in r["log"]
    saved = [root / f"mnt/SD0p8/pljet/state_{n}.txt" for n in ("boot", "dac")]
    ok &= all(f.exists() and "mixer" in f.read_text() and "not found" not in f.read_text() for f in saved)
    ok &= not any("not found" in line for line in r["log"] + r["console"].splitlines() if "pljet" in line or "cowonegg" in line)
    ok &= not (root / "mnt/SD0p8/cowonegg.sh").exists() and "storage free, ON" in r["calls"] and "storage free again" in r["calls"]
    return ok and is_stock(boot(root, ap)), r


def case_hang(root, ap):
    """Leaving DAC mode never finishes, as in the third trial: restart by itself, then stock."""
    r = boot(root, ap, ["hang"])
    note = root / "mnt/SD0p8/pljet/hang.txt"
    ok = is_on(r) and r["restarted"] and "after off: closed" not in r["calls"] and note.exists() and "drain:1" in note.read_text()
    ok &= (root / "mnt/SD0p8/pljet/kernel.txt").exists() and "not found" not in note.read_text()
    return ok and is_stock(boot(root, ap)), r


def case_every_boot(root, ap):
    results = [boot(root, ap) for _ in range(2)]
    return all(is_on(r) and r["tries"] == "0" for r in results), results[-1]


def case_crash(root, ap):
    results = [boot(root, ap, ["crash"]) for _ in range(3)]
    last = boot(root, ap, ["crash"])
    return all(r["on"] and "fpoweroff" in r["calls"] for r in results) and is_stock(last), last


def case_screen_refused(root, ap):
    r = boot(root, ap, ["mount"])
    return r["on"] and r["screen"] == md5(STOCK_SWF) and r["system_same"] and r["tries"] == "0" and "screen stock" in r["log"] \
        and any("Invalid argument" in x for x in r["log"]) \
        and between(r, "-- dac on", "-- dac off")[-1] == "insmod /lib/modules/g_audio.ko fn_play=/dev/pcmC1D0p", r


def case_not_reading(root, ap):
    r = boot(root, ap, ["reader"])
    return r["on"] and "insmod /lib/modules/g_audio.ko" in between(r, "-- dac on", "-- dac off") and r["tries"] == "1", r


def case_pipe_refused(root, ap):
    r = boot(root, ap, ["fn_play"])
    return is_on(r) and between(r, "-- dac on", "-- dac off")[-1] == "insmod /lib/modules/g_audio.ko", r


def stock_when(fail=(), change=None):
    def case(root, ap):
        r = boot(root, ap, fail, change)
        return is_stock(r), r
    return case


def untouched_when(change):
    def case(root, ap):
        r = boot(root, ap, (), change)
        return not r["on"] and r["tries"] is None and not any("pljet" in c for c in r["calls"]) and r["system_same"], r
    return case


CASES = {
    "one-boot trial, then stock again": (case_trial, True),
    "leaving DAC mode hangs": (case_hang, True),
    "on at every boot": (case_every_boot, False),
    "player crashes three times": (case_crash, False),
    "JetEffect thread not running": (case_not_reading, False),
    "USB audio refuses the pipe": (case_pipe_refused, False),
    "module refused": (stock_when(["pl_jetpipe"]), False),
    "no device nodes": (stock_when(["nodes"]), False),
    "screen refused, sound still on": (case_screen_refused, False),
    "launcher.sh differs": (stock_when(change=corrupt("launcher.sh")), False),
    "EmflashApp differs": (stock_when(change=corrupt("mnt/SD0p7/EmflashApp")), False),
    "stock screen differs": (lambda root, ap: (lambda r: (r["app"] and not r["on"] and r["screen"] == md5(STOCK_SWF + b"\n#\n"), r))(
        boot(root, ap, (), corrupt("mnt/SD0p7/System/FlashUI/dac_popup.swf"))), False),
    "stock uafsg differs": (lambda root, ap: (lambda r: (r["app"] and not r["on"], r))(
        boot(root, ap, (), corrupt("usr/sbin/uafsg"))), False),
    "uafsg cannot be replaced": (stock_when(["swap_uafsg"]), False),
    "library damaged": (stock_when(change=corrupt("mnt/SD0p8/pljet/libpljet.so")), False),
    "a file is missing": (stock_when(change=lambda root: (root / "mnt/SD0p8/pljet/uafsg").unlink()), False),
    "recovery boot": (untouched_when(put(f"{CW}/recovery", "1\n")), False),
    "factory test boot": (untouched_when(put(f"{CW}/testmode", "1\n")), False),
    "folder deleted, script left": (untouched_when(lambda root: shutil.rmtree(root / "mnt/SD0p8/pljet")), False),
}


def main():
    applets = prepare()
    missing = missing_commands(applets)
    print("commands PL does not have:", missing or "none used")
    wanted = [n for n in CASES if len(sys.argv) < 2 or re.search(sys.argv[1], n)]

    def run(item):
        i, name = item
        case, trial = CASES[name]
        root = WORK / f"r{i}"
        fresh_root(root, applets)
        install(root, trial)
        return name, *case(root, applets)

    bad = len(missing)
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        for name, ok, r in pool.map(run, enumerate(wanted)):
            print(f"{'ok  ' if ok else 'FAIL'} {name}: {r['log'][-1] if r['log'] else 'script did nothing'}")
            if not ok:
                bad += 1
                print("    " + "\n    ".join(r["calls"] + r["log"] + r["console"].splitlines()[-12:]))
    return bad


if __name__ == "__main__":
    sys.exit(main())
