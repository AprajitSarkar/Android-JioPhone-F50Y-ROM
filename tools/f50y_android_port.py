#!/usr/bin/env python3
"""
Builds a genuine Android 6.0.1 (CyanogenMod 13 / CAF API 23, armeabi-v7a) port for LYF F50Y (MSM8909):
  1. Preserves F50Y's untouched Linux 3.10.49 kernel + dt + 23 Qualcomm HALs + Adreno 304 + RIL/Modem/Wi-Fi.
  2. Grafts CyanogenMod 13 (Android 6.0.1 MOB31K armeabi-v7a) ART, SurfaceFlinger, Framework, SystemUI,
     trimmed core apps, and compiled F50YLauncher.apk + F50YKeyIME.apk tuned for 240x320 @ 120dpi + 405MB RAM.
  3. Produces:
     - custom/boot_android.img  (Android zygote32 + surfaceflinger + root adbd + permissive cmdline)
     - custom/android_system.tar (POSIX-exact tree ready for Linux mkfs.ext4 / loop packaging)
  4. With --pack-on-phone: uses F50Y's Linux Alpine e2fsprogs + /dev/block/loop* in /data/usbmsc_mnt to
     format an exact 3.10.49-compatible ext4 image custom/system_android.img (verified by e2fsck & f50y_ext4).
"""

import argparse
import base64
import gzip
import io
import os
import posixpath
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import time
import zipfile
import zlib

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS_DIR)

import f50y_android_apps as apps_builder
import f50y_app_installer as ai
import f50y_boot_builder as bb
import f50y_edl as edl
from f50y_ext4 import Ext4Image

BACKUP_BOOT = os.path.join(ROOT_DIR, "backup", "boot.img")
BACKUP_SYS = os.path.join(ROOT_DIR, "backup", "system.img")
DONOR_SYS = os.path.join(ROOT_DIR, "custom", "donors", "jalebi_unpacked", "jalebi_system.img")
DONOR_BOOT = os.path.join(ROOT_DIR, "custom", "donors", "jalebi_unpacked", "boot.img")
DONOR_FILE_CONTEXTS = os.path.join(ROOT_DIR, "custom", "donors", "jalebi_unpacked", "file_contexts")
VINPUT_BIN = os.path.join(ROOT_DIR, "custom", "f50y_vinput")
KEYD_BIN = os.path.join(ROOT_DIR, "custom", "f50y_keyd")
NFCD_BIN = os.path.join(ROOT_DIR, "custom", "f50y_nfcd")
CLOUDD_BIN = os.path.join(ROOT_DIR, "custom", "f50y_cloudd")
SFHOOK_BIN = os.path.join(ROOT_DIR, "custom", "f50y_sfhook.bin")
SFHOOK_MAKE_VA = 0x45000
SFHOOK_SWAP_VA = 0x451E4
# Compressed binary of tools/f50y_sfhook.c (ARMv7 Thumb-2 PIC, 0 relocs) used if custom/f50y_sfhook.bin is absent
SFHOOK_B85_ZLIB = (
    "c-n1KZ%A8L6hH6zlDzj6jIAHCwI6Q$Q&M%^)2&c&vS?rLdv0ZUcGJy$nVCi#P~-9s-R73H`yl&JBBhXmh#&ePTG+C&4aA8pj3G$24x|KR;"
    "Kn`}q>u#jc!hn~xiM~|?83e0o^yWZch9}&+`@M?U%ilr`rDZV{eto<(9i9=3;`Bt&eDncJhVY!Ga;03wR=k=gAYoaZO?K#ck-~hzOiT3f"
    "w%@6fj1iHJ^G2-^Yiz#=i&0fJj_1?!tmL=9qefq1xeds9XQsYn6`_n2IZQ^Xhsv)9H|{-8PYG8E^(vJ&8j0$f03Qk`!p+aBL>A2oGER`as"
    "oTmXMPOlTn3ft>lh0jD14e2rn&r?)d9;@->Mqxw&E<$k)-A`e=wR{wZ%q`X?xaLxN$|;+Or6Jc4hq0p5;QWZA5s@-;Jc!TjIRErr40p^Jw2"
    "S&QU@26+mQOaHHqcn>3q;RMv7PRy12#jxkT4$#K3T*R{09G~W>!_*d&Qc}_3Ac<Mx}scL&xBc5>2=yK_%*I=2s6rY(fE>?8i-0wyFwX6k+w6"
    ">FXth)Ad*7eH0g+r(_@ZK^#o!LBq`ptuacSHjs?w@crRXI6wj3{i%0>E+&K%rXW#f%**%=Pp8u=Uq~04s-_{LSQJ>v|?K4Q-CwQ1~;!nB+s"
    "?85g+a@-0tNlgl?0D4vz1@=r4fEoX_!#(G?r%1g1%Y4QH7`sfMNV*Nl)W}k?)IZGgpR9f4%L||BGhr*8ub_e9OIa0&)U7D^`Z#|K-TEKn>J"
    "nFBb`dI(0DkkSt=b}_x;&ii9$y$w>n#Bc8DyD7X8s~;){?1J*B-3d5*7gpv)ZEogMOo1JC1=HdldfpYzO4y&rDC06Lw%Tf=x@lhqFsGWD!O"
    "Vs6x<)GDdcG3Jaj?R`=#P5yob)INo_kX8ISX4nx*pTI1q3{YX*BM!Cu7fHUCgDSkDG8TR*7mRb1H}q@vC(;5&WZsh1vj7tnUxVeBQ3dn{*p5"
    "S8P>ozyyX@k^;V!m)18%GmL3N~PnyxC64FVXqBI<p^fLyL(IaK4{KpQh6|9!;FNcl;&9SnOE6s^23x+#_e?4@V^QQq4s4N|AuS-1i{|B;h&"
    "CiR<ONaSF2%XF*0?e@He%3s<^@?&jTEB0Fx*=oCmnKaPH!GTLEwaz))3QLdix7CI27&C6pKfUX<8|(1Oy2vKgfvWm8pWcz-k+4!$3Y21q<G"
    "+C}_EDAG;h{_tFIdg9m=AB>|V6dWT{{@}Fd{71|}dMZ%TMwAN|NjqD+$;9M)XbVPzp=tDE@XH<s>Oim3K{_ue=ex-~#NG<b0<*(RI4~NFF!"
    "WSlEEt=bA>)%FfAs&(k4*>1L*XeB@lVZ62Ett`VKmR=h3C_-f8ugzG8D!HqJi0HEF9=kJq+8yh$;!}0wlJo^VMhemH9W^j09Z"
)
APPS_DIR = os.path.join(ROOT_DIR, "apps")

OUT_BOOT = os.path.join(ROOT_DIR, "custom", "boot_android.img")
OUT_TAR = os.path.join(ROOT_DIR, "custom", "android_system.tar")
OUT_SYS = os.path.join(ROOT_DIR, "custom", "system_android.img")

# Exact ext4 image block geometry matching backup/system.img (793 MiB inside 800 MiB GPT partition)
SYS_BLOCKS = 203178
BLK_SIZE = 4096

# F50Y MSM8909 Qualcomm BSP/HAL libraries to preserve over Jalebi;
# ALL other overlapping /system/lib/*.so MUST come from Jalebi so Bionic libc/linker/C++/ART ABI matches.
F50Y_HAL_LIBS = {
    "libQWiFiSoftApCfg.so", "libc2dcolorconvert.so", "libhdmi.so", "libmemalloc.so",
    "liboverlay.so", "libqdMetaData.so", "libqdutils.so", "libqservice.so",
    "libqomx_core.so", "libqsap_sdk.so", "libOmxCore.so", "libOmxVdec.so",
    "libOmxVenc.so", "libOmxAacEnc.so", "libOmxAmrEnc.so", "libOmxEvrcEnc.so",
    "libOmxQcelp13Enc.so", "libstagefrighthw.so", "libmm-qcamera.so",
    "libmmcamera_interface.so", "libmmjpeg_interface.so", "libloc_api_v02.so",
    "libloc_core.so", "libloc_ds_api.so", "libloc_eng.so", "libgps.utils.so",
    "libalsautils.so",
}

OMIT_JALEBI_LIB_PREFIXES = (
    "libmmcamera_gc2355", "libmmcamera_ov8865", "libmmcamera_qtech_",
    "libchromatix_gc2355", "libchromatix_ov8865", "libactuator_wv517s",
    "libc_malloc_debug",
)

SKIP_F50Y_BINS = {
    "b2g.sh", "b2g-info", "b2g-prlimit", "b2g-ps", "gonksched", "fakeappops",
    "lmdmesgservice", "lmhttpgeckolog", "lminitlogservice", "lmlogcatservice",
    "lmqxdmservice", "lmtcpdumpservice", "install-recovery.sh",
}

SKIP_F50Y_HALS = {
    "vendor/lib/hw/keystore.msm8909.so",
    "vendor/lib/hw/gatekeeper.msm8909.so",
    "lib/hw/keystore.qcom.so",
}

KEEP_PRIV_APPS = {
    "BackupRestoreConfirmation", "CMAudioService", "CMSettingsProvider",
    "CalendarProvider", "CallLogBackup", "CarrierConfig", "Contacts",
    "ContactsProvider", "DataUsageProvider", "DefaultContainerService",
    "Dialer", "DownloadProvider", "ExternalStorageProvider", "FusedLocation",
    "InputDevices", "ManagedProvisioning", "MediaProvider", "MmsService",
    "PackageInstaller", "ProxyHandler", "Settings", "SettingsProvider",
    "SharedStorageBackup", "Shell", "Snap", "StatementService", "SystemUI",
    "TeleService", "Telecom", "TelephonyProvider", "ThemeManagerService",
    "ThemesProvider", "VpnDialogs", "qcrilmsgtunnel",
}

KEEP_APPS = {
    "Bluetooth", "BluetoothExt", "BluetoothMidiService", "CMFileManager",
    "CaptivePortalLogin", "CertInstaller", "DeskClock", "Development",
    "DocumentsUI", "DownloadProviderUi", "ExactCalculator", "Gallery2", "HTMLViewer",
    "KeyChain", "PacProcessor", "Profiles", "SoundRecorder", "Terminal",
    "TimeService", "UserDictionaryProvider", "messaging", "shutdownlistener",
    "telresources", "webview",
}


def make_android_bootanimation() -> bytes:
    """Crisp 240x320 RGB PNG frame sequence for Android 6.0.1 F50Y Edition."""
    import zlib
    W, H = 240, 320

    def png_bytes(rgb: bytearray) -> bytes:
        def chk(tag: bytes, data: bytes) -> bytes:
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        import struct
        ihdr = struct.pack(">IIBBBBB", W, H, 8, 2, 0, 0, 0)
        raw = bytearray()
        stride = W * 3
        for y in range(H):
            raw.append(0)
            raw.extend(rgb[y * stride : (y + 1) * stride])
        return b"\x89PNG\r\n\x1a\n" + chk(b"IHDR", ihdr) + chk(b"IDAT", zlib.compress(bytes(raw), 6)) + chk(b"IEND", b"")

    FONT = {
        "A": [0x0E, 0x11, 0x11, 0x1F, 0x11, 0x11, 0x11], "D": [0x1E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x1E],
        "F": [0x1F, 0x10, 0x10, 0x1E, 0x10, 0x10, 0x10], "I": [0x0E, 0x04, 0x04, 0x04, 0x04, 0x04, 0x0E],
        "N": [0x11, 0x19, 0x15, 0x13, 0x11, 0x11, 0x11], "O": [0x0E, 0x11, 0x11, 0x11, 0x11, 0x11, 0x0E],
        "R": [0x1E, 0x11, 0x11, 0x1E, 0x14, 0x12, 0x11], "Y": [0x11, 0x11, 0x0A, 0x04, 0x04, 0x04, 0x04],
        "0": [0x0E, 0x11, 0x13, 0x15, 0x19, 0x11, 0x0E], "1": [0x04, 0x0C, 0x04, 0x04, 0x04, 0x04, 0x0E],
        "5": [0x1F, 0x10, 0x1E, 0x01, 0x01, 0x11, 0x0E], "6": [0x0E, 0x10, 0x1E, 0x11, 0x11, 0x11, 0x0E],
        ".": [0x00, 0x00, 0x00, 0x00, 0x00, 0x0C, 0x0C], " ": [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00],
    }

    def draw_text(fb: bytearray, text: str, cx: int, cy: int, scale: int, col: tuple[int, int, int]):
        tw = len(text) * 6 * scale
        x0 = cx - tw // 2
        for ci, ch in enumerate(text):
            g = FONT.get(ch, FONT[" "])
            for ry, bits in enumerate(g):
                for rx in range(5):
                    if bits & (1 << (4 - rx)):
                        for sy in range(scale):
                            yy = cy + ry * scale + sy
                            if not (0 <= yy < H): continue
                            for sx in range(scale):
                                xx = x0 + (ci * 6 + rx) * scale + sx
                                if 0 <= xx < W:
                                    idx = (yy * W + xx) * 3
                                    fb[idx], fb[idx+1], fb[idx+2] = col

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("desc.txt", f"{W} {H} 12\np 1 0 part0\np 0 0 part1\n")
        for idx in range(12):
            fb = bytearray(W * H * 3)
            for i in range(0, len(fb), 3):
                fb[i], fb[i+1], fb[i+2] = 10, 18, 32
            fade = min(1.0, (idx + 1) / 8.0)
            draw_text(fb, "ANDROID 6.0.1", 120, 118, 3, (int(56*fade), int(189*fade), int(248*fade)))
            draw_text(fb, "F50Y", 120, 160, 4, (int(226*fade), int(232*fade), int(240*fade)))
            for x in range(40, 200):
                bar_col = (56, 189, 248) if (x - 40) <= (idx * 14) else (30, 41, 59)
                for y in range(214, 219):
                    k = (y * W + x) * 3
                    fb[k], fb[k+1], fb[k+2] = bar_col
            zf.writestr(f"part0/{idx:05d}.png", png_bytes(fb))
        for idx in range(8):
            fb = bytearray(W * H * 3)
            for i in range(0, len(fb), 3):
                fb[i], fb[i+1], fb[i+2] = 10, 18, 32
            draw_text(fb, "ANDROID 6.0.1", 120, 118, 3, (56, 189, 248))
            draw_text(fb, "F50Y", 120, 160, 4, (226, 232, 240))
            pos = 40 + ((idx * 20) % 140)
            for x in range(40, 200):
                bar_col = (16, 185, 129) if pos <= x < pos + 36 else (30, 41, 59)
                for y in range(214, 219):
                    k = (y * W + x) * 3
                    fb[k], fb[k+1], fb[k+2] = bar_col
            zf.writestr(f"part1/{idx:05d}.png", png_bytes(fb))
    return buf.getvalue()


def build_android_boot_img(diag_safe: bool = False) -> str:
    stock_raw = open(BACKUP_BOOT, "rb").read()
    info = bb.parse_boot_img(stock_raw)
    entries, _ = bb.parse_cpio_newc(gzip.decompress(info["ramdisk_gz"]))

    j_info = bb.parse_boot_img(open(DONOR_BOOT, "rb").read())
    j_entries, _ = bb.parse_cpio_newc(gzip.decompress(j_info["ramdisk_gz"]))
    j_map = {e["name"]: e for e in j_entries}

    def patch_default_android_prop(txt: str) -> str:
        t = bb.patch_default_prop(txt)
        repl = {
            "persist.sys.usb.config": "adb",
            "service.adb.tcp.port": "5555",
            "dalvik.vm.image-dex2oat-Xms": "32m",
            "dalvik.vm.image-dex2oat-Xmx": "64m",
            "dalvik.vm.dex2oat-Xms": "32m",
            "dalvik.vm.dex2oat-Xmx": "128m",
            "dalvik.vm.dex2oat-threads": "2",
            "dalvik.vm.dex2oat-filter": "interpret-only",
            "persist.sys.timezone": "Asia/Kolkata",
            "ro.zygote": "zygote32",
        }
        lines = []
        seen = set()
        for ln in t.splitlines():
            s = ln.strip()
            if s and not s.startswith("#") and "=" in s:
                k, _ = s.split("=", 1)
                k = k.strip()
                if k in repl:
                    lines.append(f"{k}={repl[k]}")
                    seen.add(k)
                    continue
            lines.append(ln)
        for k, v in repl.items():
            if k not in seen:
                lines.append(f"{k}={v}")
        return "\n".join(lines) + "\n"

    def patch_f50y_init_permissive(raw: bytes) -> bytes:
        """Keep proven F50Y kernel-matched /init, patching SELinux cmdline default=PERMISSIVE(1) & enforce=0."""
        if len(raw) != 555620 or raw[:4] != b"\x7fELF":
            raise ValueError(f"Unexpected F50Y /init binary (size={len(raw)})")
        exp_set = bytes.fromhex("0020022e08bf01200ef063ff")
        exp_def = bytes.fromhex("02210c940890")
        if raw[0x58e6:0x58f2] != exp_set or raw[0x5dae:0x5db4] != exp_def:
            raise ValueError("Unexpected opcodes in F50Y /init selinux_initialize")
        out = bytearray(raw)
        out[0x58ec] = 0x00  # moveq r0, #0 (never security_setenforce(1))
        out[0x5dae] = 0x01  # movs r1, #1 (SELINUX_PERMISSIVE, !=0 so not disabled)
        return bytes(out)

    def patch_adbd_noauth(raw: bytes) -> bytes:
        """Apply root adbd patch and bypass A_CNXN auth challenge (`unauthorized`) unconditionally."""
        out = bytearray(bb.patch_adbd(raw))
        # 0x0befa (off 0x03efa): cmp r0, #0 (00 28); bne.w #0xc1de (40 f0 6f 81 -> send_auth_request)
        if out[0x03efa:0x03f00] != bytes.fromhex("002840f06f81"):
            raise ValueError(f"Unexpected opcodes at adbd 0x03efa: {out[0x03efa:0x03f00].hex()}")
        out[0x03efc:0x03f00] = b"\x00\xbf\x00\xbf"  # nop.n; nop.n -> always fall through to send_connect()
        return bytes(out)

    def patch_init_rc(txt: str) -> str:
        out = txt.replace(
            "import /init.b2g.rc",
            "import /init.zygote32.rc\nimport /init.cm.rc",
        )
        out = out.replace(
            "on post-fs\n    start logd",
            (
                "on post-fs\n"
                "    start logd\n"
                "    mkdir /cache/t1_postfs 0777 root root\n"
                "    setprop sys.usb.configfs 0\n"
                "    write /sys/class/android_usb/android0/enable 0\n"
                "    write /sys/class/android_usb/android0/idVendor 18d1\n"
                "    write /sys/class/android_usb/android0/idProduct 4EE7\n"
                "    write /sys/class/android_usb/android0/functions adb\n"
                "    write /sys/class/android_usb/android0/enable 1\n"
                "    setprop service.adb.root 1\n"
                "    start adbd"
            ),
            1,
        )
        out = out.replace(
            "    mkdir /mnt/secure/asec 0700 root root\n",
            "    mkdir /mnt/secure/asec 0700 root root\n    mkdir /mnt/asec 0755 root system\n    mkdir /mnt/obb 0755 root system\n",
            1,
        )
        out = out.replace(
            (
                "    chown system system /dev/cpuset/background/tasks\n"
                "    chmod 0664 /dev/cpuset/foreground/tasks\n"
                "    chmod 0664 /dev/cpuset/foreground/boost/tasks\n"
                "    chmod 0664 /dev/cpuset/background/tasks\n"
                "    chmod 0664 /dev/cpuset/tasks\n"
            ),
            (
                "    chown system system /dev/cpuset/system-background\n"
                "    chown system system /dev/cpuset/background/tasks\n"
                "    chown system system /dev/cpuset/system-background/tasks\n"
                "    chmod 0775 /dev/cpuset/system-background\n"
                "    chmod 0664 /dev/cpuset/foreground/tasks\n"
                "    chmod 0664 /dev/cpuset/foreground/boost/tasks\n"
                "    chmod 0664 /dev/cpuset/background/tasks\n"
                "    chmod 0664 /dev/cpuset/system-background/tasks\n"
                "    chmod 0664 /dev/cpuset/tasks\n"
            ),
            1,
        )
        out = out.replace(
            "    exec /system/bin/rm -rf /data/local/tmp\n    mkdir /data/local/tmp 0771 root root\n",
            "    mkdir /data/local/tmp 0771 shell shell\n",
            1,
        )
        out = out.replace(
            "    mkdir /data/property 0700 root root\n",
            "    mkdir /data/property 0700 root root\n    rm /data/property/persist.sys.usb.config\n",
            1,
        )
        out = out.replace(
            "    exec - system system -- /system/bin/tzdatacheck /system/usr/share/zoneinfo /data/misc/zoneinfo",
            "    # disabled blocking tzdatacheck for faster bringup\n    mkdir /cache/t2_postfsdata_end 0777 root root",
            1,
        )
        out = out.replace(
            "on boot\n    # basic network init",
            "on boot\n    mkdir /cache/t3_onboot 0777 root root\n    # basic network init",
            1,
        )
        out = out.replace("--root_seclabel=u:r:su:s0", "--root_seclabel=u:r:init:s0")
        if "service healthd " not in out:
            healthd_stanza = (
                "service healthd /sbin/healthd\n"
                "    class core\n"
                "    seclabel u:r:healthd:s0\n"
                "    group root system\n\n"
            )
            if "service console /system/bin/sh" not in out:
                raise ValueError("Missing service console stanza in init.rc")
            out = out.replace("service console /system/bin/sh", healthd_stanza + "service console /system/bin/sh", 1)
        dbg_old = "on property:ro.debuggable=1\n    start console"
        dbg_new = (
            "on property:ro.debuggable=1\n"
            "    start console\n"
            "    setprop service.adb.root 1\n"
            "    start adbd"
        )
        if dbg_old not in out:
            raise ValueError("Missing ro.debuggable=1 console stanza in init.rc")
        out = out.replace(dbg_old, dbg_new, 1)
        out = out.replace(
            "service bootanim /system/bin/bootanimation\n    class core\n    user media\n    group graphics audio\n    disabled\n    oneshot",
            "service bootanim /system/bin/bootanimation\n    class core\n    user graphics\n    group graphics audio\n    disabled\n    oneshot\n    writepid /dev/cpuset/system-background/tasks",
            1,
        )
        if "service surfaceflinger " not in out:
            sf_stanza = (
                "service surfaceflinger /system/bin/surfaceflinger\n"
                "    class core\n"
                "    user system\n"
                "    group graphics drmrpc\n"
                "    onrestart restart zygote\n\n"
            )
            out = out.replace("service drm /system/bin/drmserver", sf_stanza + "service drm /system/bin/drmserver", 1)
        guard_svc = (
            "\nservice f50y_adb_guard /system/bin/sh /sbin/f50y_adb_guard.sh\n"
            "    class core\n"
            "    user root\n"
            "    group root\n"
            "    oneshot\n"
            "    seclabel u:r:init:s0\n"
            "\nservice f50y_keyd /system/xbin/f50y_keyd\n"
            "    class main\n"
            "    user root\n"
            "    group root input\n"
            "    seclabel u:r:init:s0\n"
        )
        if diag_safe:
            out = out.replace("    exec /system/bin/rm -rf /data/local/tmp\n", "    # diag_safe: skip rm -rf\n", 1)
            out = out.replace("    setprop selinux.reload_policy 1\n", "    # diag_safe: skip reload_policy\n", 1)
            out = out.replace("    restorecon_recursive /data\n", "    # diag_safe: skip restorecon /data\n", 1)
            out = out.replace("    class_start core\n", "    start servicemanager\n    start f50y_adb_guard\n    # diag_safe: held class_start core\n", 1)
            out = out.replace("    class_start main\n", "    # diag_safe: held class_start main\n")
            out = out.replace("    class_start late_start\n", "    # diag_safe: held class_start late_start\n")
        return out + guard_svc

    # Strip bfqio cgroup mount from init.cm.rc (F50Y 3.10.49 kernel omits CONFIG_BLK_CGROUP/BFQIO)
    cm_lines = []
    for ln in j_map["init.cm.rc"]["data"].decode("utf-8", "replace").splitlines():
        if "bfqio" in ln or "rt-display" in ln or "# Set up the BFQIO" in ln or "# Soft realtime class" in ln:
            continue
        cm_lines.append(ln)
    cm_rc = "\n".join(cm_lines) + "\n"
    cm_rc = cm_rc.replace(
        "service sysinit /system/bin/sysinit\n    user root\n    oneshot\n    disabled",
        "service sysinit /system/bin/sysinit\n    user root\n    oneshot\n    disabled\n    seclabel u:r:init:s0",
        1,
    )
    su_rc = j_map["init.superuser.rc"]["data"].decode("utf-8", "replace").replace("seclabel u:r:sudaemon:s0", "seclabel u:r:init:s0")

    if diag_safe:
        cm_rc = cm_rc.replace("    start sysinit\n", "    # diag_safe: held sysinit\n", 1)

    adb_guard_sh = (
        "#!/system/bin/sh\n"
        "touch /cache/t4_guard 2>/dev/null || true\n"
        "echo 0 > /sys/fs/selinux/enforce 2>/dev/null || true\n"
        "if [ -f /adb_keys ]; then\n"
        "  mkdir -p /data/misc/adb 2>/dev/null || true\n"
        "  cp /adb_keys /data/misc/adb/adb_keys 2>/dev/null || true\n"
        "  chmod 0644 /data/misc/adb/adb_keys 2>/dev/null || true\n"
        "fi\n"
        "if [ ! -f /data/.f50y_usb_adb_ok ]; then\n"
        "  rm -f /data/property/persist.sys.usb.config 2>/dev/null || true\n"
        "  setprop persist.sys.usb.config adb\n"
        "  setprop sys.usb.config adb\n"
        "  touch /data/.f50y_usb_adb_ok 2>/dev/null || true\n"
        "fi\n"
        "setprop service.adb.root 1\n"
        "start adbd\n"
        "(\n"
        "  {\n"
        "    echo '=== F50Y BOOT GUARD START ==='\n"
        "    ls -la /cache/t* /dev/pts /dev/ptmx /dev/graphics 2>&1\n"
        "    cat /proc/mounts 2>&1\n"
        "    cat /sys/fs/pstore/console-ramoops 2>&1 | tail -n 80\n"
        "  } > /cache/v7_stage.log 2>&1\n"
        "  sleep 6\n"
        "  for delay in 0 35 55; do\n"
        "    [ \"$delay\" -gt 0 ] && sleep \"$delay\"\n"
        "    {\n"
        "      echo \"=== F50Y BOOT DIAG (+${delay}s) ===\"\n"
        "      getenforce 2>&1\n"
        "      getprop sys.usb.config 2>&1\n"
        "      getprop sys.boot_completed 2>&1\n"
        "      getprop init.svc.healthd 2>&1\n"
        "      getprop init.svc.surfaceflinger 2>&1\n"
        "      getprop init.svc.bootanim 2>&1\n"
        "      getprop init.svc.zygote 2>&1\n"
        "      ps 2>&1\n"
        "      dmesg | tail -n 80\n"
        "      logcat -d -v time | tail -n 150 2>&1\n"
        "    } > /cache/f50y_boot.log 2>&1\n"
        "    [ \"$(getprop sys.boot_completed)\" = \"1\" ] && break\n"
        "  done\n"
        ") </dev/null >/dev/null 2>&1 &\n"
    )

    max_ino = max(e["ino"] for e in entries) + 1
    new_entries = []
    present = set()
    for e in entries:
        nm = e["name"]
        if nm == "init.b2g.rc":
            continue
        ne = dict(e)
        if nm == "init":
            ne["data"] = patch_f50y_init_permissive(ne["data"])
        elif nm == "init.environ.rc":
            env_txt = j_map[nm]["data"].decode("utf-8", "replace")
            env_lines = [ln for ln in env_txt.splitlines() if "LD_PRELOAD" not in ln]
            ne["data"] = ("\n".join(env_lines) + "\n").encode("utf-8")
        elif nm == "init.zygote32.rc":
            zy_txt = ne["data"].decode("utf-8", "replace")
            if "libsigchain.so" not in zy_txt:
                zy_txt = zy_txt.rstrip() + "\n    setenv LD_PRELOAD libsigchain.so\n"
            ne["data"] = zy_txt.encode("utf-8")
        elif nm == "init.qcom.rc":
            qt = ne["data"].decode("utf-8", "replace")
            qt = qt.replace(
                "service dpmd /system/bin/dpmd\n    class late_start\n",
                "service dpmd /system/bin/dpmd\n    class late_start\n    disabled\n",
                1,
            )
            if diag_safe:
                qt = qt.replace("    write /sys/kernel/boot_adsp/boot 1\n", "    # diag_safe: held boot_adsp\n", 1)
                qt = qt.replace("    exec u:r:qti_init_shell:s0 -- /init.qcom.early_boot.sh\n", "    # diag_safe: held early_boot.sh\n", 1)
            ne["data"] = qt.encode("utf-8")
        elif nm == "init.target.rc":
            tt = ne["data"].decode("utf-8", "replace")
            tt = tt.replace(
                "on property:init.svc.surfaceflinger=running\n    start ppd\n",
                "on property:init.svc.surfaceflinger=running\n    # ppd disabled (KaiOS/CM13 ABI mismatch)\n",
                1,
            )
            ne["data"] = tt.encode("utf-8")
        elif nm == "init.emmc.true.rc":
            et = ne["data"].decode("utf-8", "replace")
            et = et.replace("dmask=227,fmask=337", "dmask=022,fmask=133")
            if diag_safe:
                et = et.replace("    start rmt_storage\n", "    # diag_safe: held rmt_storage\n", 1)
            ne["data"] = et.encode("utf-8")
        elif nm == "default.prop":
            ne["data"] = patch_default_android_prop(ne["data"].decode("utf-8", "replace")).encode("utf-8")
        elif nm == "fstab.qcom":
            ne["data"] = bb.patch_fstab_qcom(ne["data"].decode("utf-8", "replace")).encode("utf-8")
        elif nm == "sbin/adbd":
            ne["data"] = patch_adbd_noauth(ne["data"])
        elif nm == "sbin/healthd" and "sbin/healthd" in j_map:
            ne["data"] = j_map["sbin/healthd"]["data"]
        elif nm == "init.qcom.usb.sh":
            ne["data"] = bb.patch_usb_sh(ne["data"].decode("utf-8", "replace")).encode("utf-8")
        elif nm == "init.rc":
            ne["data"] = patch_init_rc(ne["data"].decode("utf-8", "replace")).encode("utf-8")
        new_entries.append(ne)
        present.add(nm)

    extra_files = [
        ("init.cm.rc", cm_rc.encode("utf-8"), 0o100750),
        ("init.superuser.rc", su_rc.encode("utf-8"), 0o100750),
        ("sbin/f50y_adb_guard.sh", adb_guard_sh.encode("utf-8"), 0o100750),
    ]
    if "res/images/charger/cm_battery_scale.png" in j_map:
        extra_files.append((
            "res/images/charger/cm_battery_scale.png",
            j_map["res/images/charger/cm_battery_scale.png"]["data"],
            0o100644,
        ))
    adb_pub_path = os.path.expanduser(r"~\.android\adbkey.pub")
    if os.path.exists(adb_pub_path):
        extra_files.append(("adb_keys", open(adb_pub_path, "rb").read(), 0o100644))

    for nm, data_bytes, mode in extra_files:
        if nm not in present:
            new_entries.append({
                "ino": max_ino, "mode": mode, "uid": 0, "gid": 0,
                "nlink": 1, "mtime": 0, "dmaj": 0, "dmin": 0, "rmaj": 0, "rmin": 0,
                "name": nm, "data": data_bytes, "check": 0,
            })
            max_ino += 1

    ramdisk_gz = bb.gzip_deterministic(bb.pack_cpio_newc(new_entries))
    cmdline = info["cmdline"]
    if "androidboot.selinux=" not in cmdline:
        cmdline = (cmdline + " androidboot.selinux=permissive").strip()
    out_bytes = bb.pack_boot_img(info, info["kernel"], ramdisk_gz, cmdline, info["second"], info["dt"])
    os.makedirs(os.path.dirname(OUT_BOOT), exist_ok=True)
    with open(OUT_BOOT, "wb") as f:
        f.write(out_bytes)
    print(f"[BOOT OK] {OUT_BOOT} ({len(out_bytes):,} B)")
    return OUT_BOOT


def build_build_prop(f50y_prop: str) -> bytes:
    """Tune F50Y Qualcomm MSM8909 build.prop for Android 6.0.1 QVGA 240x320 @ 120dpi low_ram."""
    keep_lines = []
    overrides = {
        "ro.build.display.id": "F50Y Android 6.0.1 (CM13 Port)",
        "ro.build.type": "userdebug",
        "ro.sf.lcd_density": "120",
        "ro.config.low_ram": "true",
        "dalvik.vm.heapstartsize": "4m",
        "dalvik.vm.heapgrowthlimit": "48m",
        "dalvik.vm.heapsize": "96m",
        "dalvik.vm.heaptargetutilization": "0.75",
        "dalvik.vm.heapminfree": "512k",
        "dalvik.vm.heapmaxfree": "2m",
        "dalvik.vm.dex2oat-Xmx": "128m",
        "dalvik.vm.dex2oat-filter": "interpret-only",
        "ro.sys.fw.dex2oat_thread_count": "2",
        "persist.sys.dalvik.vm.lib.2": "libart.so",
        "persist.sys.timezone": "Asia/Kolkata",
        "qcom.bluetooth.soc": "smd",
        "net.bt.name": "F50Y",
        "persist.sys.usb.config": "adb",
        "ro.sys.usb.default.config": "adb",
        "persist.sys.root_access": "3",
        "ro.adb.secure": "0",
        "ro.secure": "0",
        "ro.debuggable": "1",
        "ro.build.selinux": "0",
        "fw.max_users": "1",
        "ro.cm.version": "13.0-F50Y",
        "ro.cm.display.version": "13.0-F50Y",
        "ro.cm.build.version.plat.sdk": "6",
        "ro.cm.build.version.plat.rev": "0",
        "ro.cm.device": "F50Y",
        "persist.radio.multisim.config": "dsds",
        "DEVICE_PROVISIONED": "1",
        "ro.lockscreen.disable.default": "true",
        "wifi.interface": "wlan0",
    }
    seen = set()
    for ln in f50y_prop.splitlines():
        s = ln.strip()
        if s.startswith("ro.moz.") or s.startswith("ro.kaios.") or s.startswith("ro.fota."):
            continue
        if s and not s.startswith("#") and "=" in s:
            k, _ = s.split("=", 1)
            k = k.strip()
            if k in overrides:
                keep_lines.append(f"{k}={overrides[k]}")
                seen.add(k)
                continue
        keep_lines.append(ln)
    for k, v in overrides.items():
        if k not in seen:
            keep_lines.append(f"{k}={v}")
    return ("\n".join(keep_lines) + "\n").encode("utf-8")


KEYLAYOUT_PATCHES = {
    "matrix_keypad.kl": """# F50Y Android 6.0.1 Hardware T9 & D-Pad Keypad Mapping
key 2       1
key 3       2
key 4       3
key 5       4
key 6       5
key 7       6
key 8       7
key 9       8
key 10      9
key 11      0

key 139     MENU
key 158     BACK

key 103     DPAD_UP
key 108     DPAD_DOWN
key 105     DPAD_LEFT
key 106     DPAD_RIGHT
key 352     DPAD_CENTER
key 231     CALL

key 116     POWER       WAKE

key 522     STAR
key 523     POUND
""",
    "f50y-keypad.kl": """# F50Y Unified Keymap for /system/xbin/f50y_keyd
key 2       1
key 3       2
key 4       3
key 5       4
key 6       5
key 7       6
key 8       7
key 9       8
key 10      9
key 11      0
key 14      DEL
key 102     HOME
key 103     DPAD_UP
key 105     DPAD_LEFT
key 106     DPAD_RIGHT
key 107     ENDCALL
key 108     DPAD_DOWN
key 114     VOLUME_DOWN
key 115     VOLUME_UP
key 116     POWER       WAKE
key 139     MENU
key 143     WAKEUP      WAKE
key 158     BACK
key 227     STAR
key 228     POUND
key 231     CALL
key 352     DPAD_CENTER
key 522     STAR
key 523     POUND
key 528     FOCUS
key 580     APP_SWITCH
key 766     CAMERA
""",
    "qpnp_pon.kl": """# F50Y Power & Down key
key 108   DPAD_DOWN
key 114   VOLUME_DOWN
key 116   POWER       WAKE
""",
    "gpio-keys.kl": """# F50Y GPIO keys
key 115   VOLUME_UP
key 114   VOLUME_DOWN
key 102   HOME
key 528   FOCUS
key 766   CAMERA
key 103   DPAD_UP
""",
}

FIRST_BOOT_SH = """#!/system/bin/sh
# Load pronto/wlan.ko on every boot after wcnss FW initialization (~23s) finishes.
# Also ensure f50y_keyd, IST timezone, and TCP ADB :5555 are active cleanly.
(
  [ -x /system/xbin/f50y_keyd ] && ! pidof f50y_keyd >/dev/null 2>&1 && /system/xbin/f50y_keyd --daemon >/dev/null 2>&1 &
  chmod 0666 /sys/class/leds/flashlight/brightness /sys/class/leds/lcd-backlight/brightness 2>/dev/null || true
  [ -x /system/xbin/f50y_nfcd ] && ! pidof f50y_nfcd >/dev/null 2>&1 && /system/xbin/f50y_nfcd --daemon >/dev/null 2>&1 &
  [ -x /system/xbin/f50y_cloudd ] && ! pidof f50y_cloudd >/dev/null 2>&1 && /system/xbin/f50y_cloudd --daemon >/dev/null 2>&1 &
  setprop dalvik.vm.dex2oat-filter interpret-only 2>/dev/null || true
  setprop persist.sys.timezone Asia/Kolkata 2>/dev/null || true
  setprop service.adb.tcp.port 5555 2>/dev/null || true
  j=0
  while [ "$j" -lt 30 ]; do
    [ -d /sys/class/net/wlan0 ] && break
    insmod /system/lib/modules/wlan.ko 2>/dev/null && break
    j=$((j + 1))
    sleep 2
  done
  setprop wlan.driver.status ok
  k=0
  while [ "$k" -lt 30 ]; do
    [ "$(getprop sys.boot_completed)" = "1" ] && break
    k=$((k + 1))
    sleep 2
  done
  service call alarm 3 s16 Asia/Kolkata >/dev/null 2>&1 || true
  am broadcast -a android.intent.action.TIMEZONE_CHANGED --es time-zone Asia/Kolkata >/dev/null 2>&1 || true
  if [ "$(settings get global wifi_on 2>/dev/null)" = "1" ] && ! pidof wpa_supplicant >/dev/null 2>&1; then
    svc wifi disable >/dev/null 2>&1 || true
    sleep 1
    svc wifi enable >/dev/null 2>&1 || true
  fi
  if ! content query --uri content://cmsettings/secure --where "name='cm_setup_wizard_completed'" 2>/dev/null | grep -q "value=1"; then
    content insert --uri content://cmsettings/secure --bind name:s:cm_setup_wizard_completed --bind value:i:1 >/dev/null 2>&1 || true
  fi
) &

if [ ! -f /data/.f50y_android_init ]; then
  (
    i=0
    while [ "$i" -lt 90 ]; do
      if [ "$(getprop sys.boot_completed)" = "1" ]; then
        settings put global device_provisioned 1
        settings put secure user_setup_complete 1
        content insert --uri content://cmsettings/secure --bind name:s:cm_setup_wizard_completed --bind value:i:1 >/dev/null 2>&1 || true
        content insert --uri content://cmsettings/secure --bind name:s:sysui_qs_tiles --bind value:s:wifi,bt,cell,volume_panel,hotspot,airplane,flashlight,dnd,rotation,location,edit >/dev/null 2>&1 || true
        content insert --uri content://cmsettings/system --bind name:s:qs_quick_pulldown --bind value:i:1 >/dev/null 2>&1 || true
        settings delete global policy_control >/dev/null 2>&1 || true
        settings put global adb_enabled 1
        settings put global stay_on_while_plugged_in 0
        settings put global wifi_sleep_policy 2
        settings put global auto_time 1
        settings put global auto_time_zone 1
        settings put system screen_off_timeout 30000
        settings put system end_button_behavior 0
        settings put secure bluetooth_name "F50Y"
        pm enable com.android.bluetooth 2>/dev/null || true
        settings put global bluetooth_on 1
        settings put secure enabled_notification_listeners com.f50y.launcher/com.f50y.launcher.F50YNotifService
        settings put global policy_control "immersive.navigation=*"
        settings put secure immersive_mode_confirmations confirmed
        settings put secure lockscreen.disabled 0
        settings put secure lock_screen_lock_after_timeout 0
        settings put secure lockscreen.power_button_instantly_locks 1
        if [ -f /data/system/locksettings.db ] && [ -x /system/xbin/sqlite3 ]; then
          /system/xbin/sqlite3 /data/system/locksettings.db "DELETE FROM locksettings WHERE name IN ('lockscreen.disabled','lock_screen_lock_after_timeout','lockscreen.power_button_instantly_locks'); INSERT INTO locksettings(name,user,value) VALUES('lockscreen.disabled',0,'0'),('lock_screen_lock_after_timeout',0,'0'),('lockscreen.power_button_instantly_locks',0,'1');" 2>/dev/null || true
        fi
        for p in CAMERA RECORD_AUDIO WRITE_EXTERNAL_STORAGE READ_EXTERNAL_STORAGE ACCESS_FINE_LOCATION; do
          pm grant org.cyanogenmod.snap android.permission.$p 2>/dev/null || true
        done
        pm grant com.f50y.launcher android.permission.CALL_PHONE 2>/dev/null || true
        pm grant com.f50y.launcher android.permission.READ_CONTACTS 2>/dev/null || true
        pm grant com.convx.music android.permission.READ_EXTERNAL_STORAGE 2>/dev/null || true
        for apk_extra in YouTube.apk F50YNfc.apk F50YCloud.apk; do
          if [ -f "/system/etc/f50y_apks/$apk_extra" ]; then
            pm install -r "/system/etc/f50y_apks/$apk_extra" >/dev/null 2>&1 || true
          fi
        done
        ime enable com.f50y.ime/.F50YKeyIME
        ime set com.f50y.ime/.F50YKeyIME
        am startservice -n com.f50y.nfc/.NfcBtService >/dev/null 2>&1 || true
        touch /data/.f50y_android_init
        break
      fi
      i=$((i + 1))
      sleep 2
    done
  ) &
fi
am startservice -n com.f50y.nfc/.NfcBtService >/dev/null 2>&1 || true
"""


def _iter_ext4(img: Ext4Image, base_path: str):
    """Yield (rel_posix_path, node_dict, data_or_linktarget_bytes_or_None) recursively."""
    root = img.resolve(base_path, follow_symlinks=False)
    def rec(cur_path: str, cur_node: dict):
        yield cur_path, cur_node
        if stat.S_ISDIR(cur_node["mode"]):
            for e in img.read_dir(cur_node["ino"]):
                if e["name"] in (".", ".."):
                    continue
                cn = img.read_inode(e["ino"])
                yield from rec(posixpath.join(cur_path, e["name"]), cn)
    yield from rec(base_path, root)


def build_system_tar(launcher_apk: str, ime_apk: str) -> str:
    f50y = Ext4Image(BACKUP_SYS)
    jal = Ext4Image(DONOR_SYS)

    # Track exact staged entries by normalized posix path (without leading slash, e.g. 'bin/surfaceflinger')
    # Value: (mode, uid, gid, mtime, kind: 'd'|'-'|'l', payload_bytes_or_target)
    staged: dict[str, tuple[int, int, int, int, str, bytes]] = {}

    def put_dir(rel: str, mode: int = 0o755, uid: int = 0, gid: int = 0):
        rel = rel.strip("/")
        if not rel:
            return
        if rel not in staged:
            staged[rel] = (mode & 0o7777, uid, gid, 1648471888, "d", b"")

    def ensure_parents(rel: str):
        parts = rel.strip("/").split("/")[:-1]
        cur = ""
        for p in parts:
            cur = p if not cur else f"{cur}/{p}"
            put_dir(cur)

    def put_file(rel: str, data: bytes, mode: int = 0o644, uid: int = 0, gid: int = 0, mtime: int = 1648471888):
        rel = rel.strip("/")
        ensure_parents(rel)
        staged[rel] = (mode & 0o7777, uid, gid, mtime, "-", data)

    def put_link(rel: str, target: str, uid: int = 0, gid: int = 0):
        rel = rel.strip("/")
        ensure_parents(rel)
        staged[rel] = (0o777, uid, gid, 1648471888, "l", target.encode("utf-8"))

    def copy_tree(img: Ext4Image, src_root: str, dst_root: str | None = None, filter_fn=None):
        dst_root = (dst_root or src_root).strip("/")
        for p, node in _iter_ext4(img, src_root):
            sub = posixpath.relpath(p, src_root)
            rel = dst_root if sub == "." else f"{dst_root}/{sub}".strip("/")
            if filter_fn and not filter_fn(rel, p, node):
                continue
            m = node["mode"] & 0o7777
            uid, gid, mt = node["uid"], node["gid"], node["mtime"]
            if stat.S_ISDIR(node["mode"]):
                put_dir(rel, m, uid, gid)
            elif stat.S_ISLNK(node["mode"]):
                tgt = img.read_inode_data(node).decode("utf-8", "replace")
                put_link(rel, tgt, uid, gid)
            elif stat.S_ISREG(node["mode"]):
                put_file(rel, img.read_inode_data(node), m, uid, gid, mt)

    # 1. F50Y Base Hardware BSP (/vendor, /lib, /etc, /fonts, /tts, /rfs, /usr, non-b2g /bin)
    # Skip F50Y QSEE keymaster/gatekeeper HALs (qseecomd fails loading TZ app -> keystore.default.so fallback)
    def f50y_hal_filter(rel: str, _p: str, _node: dict) -> bool:
        return rel not in SKIP_F50Y_HALS

    f50y_top = {e["name"] for e in f50y.ls("/")}
    for d in ("vendor", "fonts", "tts", "rfs", "usr", "xbin", "etc", "lib"):
        if d in f50y_top:
            copy_tree(f50y, "/" + d, filter_fn=f50y_hal_filter)

    def f50y_bin_filter(rel, p, node):
        nm = posixpath.basename(rel)
        if nm in SKIP_F50Y_BINS:
            return False
        return True
    copy_tree(f50y, "/bin", filter_fn=f50y_bin_filter)

    # 2. Overlay Jalebi Android 6.0.1 Core Runtime, Framework, Priv-Apps, Apps, Media, Bins, Permissions
    print("Overlaying CM-13.0 framework, binaries, libraries, and trimmed apps...", flush=True)
    copy_tree(jal, "/framework")
    copy_tree(jal, "/etc/permissions")
    copy_tree(jal, "/etc/sysconfig")
    copy_tree(jal, "/etc/init.d")
    copy_tree(jal, "/etc/terminfo")
    copy_tree(jal, "/etc/security")
    for fn in ("mkshrc", "hosts", "media_codecs_ffmpeg.xml", "media_codecs_google_audio.xml",
               "media_codecs_google_telephony.xml", "media_codecs_google_video.xml", "media_codecs_google_video_le.xml"):
        try:
            n = jal.resolve("/etc/" + fn, False)
            put_file(f"etc/{fn}", jal.read_inode_data(n), n["mode"] & 0o7777)
        except Exception:
            pass

    # Overlay core CM13 binaries + tool scripts & symlinks
    f50y_bins_keep_hal = {
        "rild", "mediaserver", "qmuxd", "netmgrd", "wpa_supplicant", "hostapd",
        "mm-qcamera-daemon", "wcnss_service", "time_daemon", "audiod", "btnvtool",
        "qmiproxy", "ipacm", "irsc_util", "rmt_storage", "tftp_server",
        "ims_rtp_daemon", "imsdatadaemon", "imsqmidaemon", "cnd", "hvdcp",
        "charger_monitor", "thermal-engine", "pm-service", "mm-pp-daemon",
    }
    for e in jal.ls("/bin"):
        nm = e["name"]
        if nm in f50y_bins_keep_hal or nm == "install-recovery.sh":
            continue
        p = "/bin/" + nm
        node = jal.resolve(p, follow_symlinks=False)
        if stat.S_ISDIR(node["mode"]):
            copy_tree(jal, p)
        elif stat.S_ISLNK(node["mode"]):
            put_link("bin/" + nm, jal.read_inode_data(node).decode("utf-8", "replace"))
        elif stat.S_ISREG(node["mode"]):
            put_file("bin/" + nm, jal.read_inode_data(node), node["mode"] & 0o7777, node["uid"], node["gid"])

    copy_tree(jal, "/xbin")

    # Overlay all CM13 AOSP/Bionic libs + missing libs while preserving F50Y_HAL_LIBS & skipping jalebi camera sensor blobs
    for e in jal.ls("/lib"):
        nm = e["name"]
        if any(nm.startswith(pref) for pref in OMIT_JALEBI_LIB_PREFIXES):
            continue
        if nm in F50Y_HAL_LIBS:
            continue
        p = "/lib/" + nm
        node = jal.resolve(p, follow_symlinks=False)
        if stat.S_ISDIR(node["mode"]):
            continue
        elif stat.S_ISLNK(node["mode"]):
            put_link("lib/" + nm, jal.read_inode_data(node).decode("utf-8", "replace"))
        elif stat.S_ISREG(node["mode"]):
            put_file("lib/" + nm, jal.read_inode_data(node), node["mode"] & 0o7777)

    # Overlay CM13 Bluetooth Bluedroid HAL (matches CM13 libbluetooth_jni.so ABI; KaiOS blob crashes SIGSEGV)
    bt_hal = jal.resolve("/lib/hw/bluetooth.default.so", follow_symlinks=False)
    put_file("lib/hw/bluetooth.default.so", jal.read_inode_data(bt_hal), bt_hal["mode"] & 0o7777)

    # Patch F50Y hwcomposer.msm8909.so so hwc_getDisplayAttributes cleanly handles attr 0 (NO_ATTRIBUTE) & attr 6
    hwc_rel = "lib/hw/hwcomposer.msm8909.so"
    if hwc_rel in staged:
        hwc_buf = bytearray(staged[hwc_rel][5])
        if hwc_buf[0x0cc6a:0x0cc7c] != bytes.fromhex("bcf1060f53d8dfe80cf0040a1e353b524b00"):
            raise ValueError("Unexpected opcodes in F50Y hwcomposer.msm8909.so hwc_getDisplayAttributes")
        hwc_buf[0x0cc6e] = 0x5f  # bhi #0xcd30 (return 0 on HWC_DISPLAY_NO_ATTRIBUTE)
        hwc_buf[0x0cc79] = 0x5c  # tbb[5] (attr=6) -> #0xcd30 (return 0)
        m, u, g, mt, k, _ = staged[hwc_rel]
        staged[hwc_rel] = (m, u, g, mt, k, bytes(hwc_buf))

    # Patch CM13 libsurfaceflinger.so:
    # - Primary display (disp==0) outputs native RGB_565 (format=4, 240x320) matching gc9305 MDP_RGB_565 (zero stripes)
    # - Virtual displays (disp!=0, scrcpy/screenrecord) use RGBA_8888 (format=1) rendered on primary ctx565 via
    #   an offscreen RGBA_8888 FBO and blitted to mEGLSurface via shared ctx8888 for OMX.qcom.video.encoder.avc
    sf_rel = "lib/libsurfaceflinger.so"
    if sf_rel in staged:
        sf_buf = bytearray(staged[sf_rel][5])
        if (
            len(sf_buf) != 247484
            or sf_buf[0x0c1ec:0x0c1f4] != bytes.fromhex("606ea16efdf72ceb")
            or sf_buf[0x0c2b8:0x0c2c2] != bytes.fromhex("30460a462b46fdf7deea")
            or sf_buf[0x22b18:0x22b1c] != bytes.fromhex("03290cd8")
            or sf_buf[0x22b36:0x22b38] != bytes.fromhex("0120")
            or sf_buf[0x2333e:0x23340] != bytes.fromhex("0120")
            or sf_buf[0x27e40:0x27e42] != bytes.fromhex("0824")
            or sf_buf[0x27ede:0x27ee2] != bytes.fromhex("43f2380a")
        ):
            raise ValueError("Unexpected opcodes/size in CM13 libsurfaceflinger.so")

        def _encode_thumb_bl(src_va: int, dst_va: int) -> bytes:
            diff = dst_va - (src_va + 4)
            assert -(1 << 24) <= diff < (1 << 24) and (diff & 1) == 0
            S = (diff >> 24) & 1
            I1 = (diff >> 23) & 1
            I2 = (diff >> 22) & 1
            J1 = (~(I1 ^ S)) & 1
            J2 = (~(I2 ^ S)) & 1
            imm10 = (diff >> 12) & 0x3FF
            imm11 = (diff >> 1) & 0x7FF
            return struct.pack("<HH", 0xF000 | (S << 10) | imm10, 0xD000 | (J1 << 13) | (J2 << 11) | imm11)

        sf_buf[0x22b18:0x22b3a] = bytes.fromhex("002901d10420704701207047").ljust(0x22b3a - 0x22b18, b"\x00")
        sf_buf[0x2333e:0x23340] = bytes.fromhex("0420")      # HWComposer::getVisualID -> 4
        sf_buf[0x27e40:0x27e42] = bytes.fromhex("0524")      # chooseEglConfig min RGB = 5 bits
        sf_buf[0x27ede:0x27ee2] = bytes.fromhex("03e000bf")  # chooseEglConfig matches EGL_NATIVE_VISUAL_ID == format
        sf_buf[0x0c1ec:0x0c1f4] = bytes.fromhex("2046") + _encode_thumb_bl(0x121EE, SFHOOK_SWAP_VA) + bytes.fromhex("00bf")
        sf_buf[0x0c2b8:0x0c2c2] = bytes.fromhex("204631462a46") + _encode_thumb_bl(0x122BE, SFHOOK_MAKE_VA)

        hook_bin = open(SFHOOK_BIN, "rb").read() if os.path.isfile(SFHOOK_BIN) else zlib.decompress(base64.b85decode(SFHOOK_B85_ZLIB))
        assert len(hook_bin) <= 0x1000
        e_phoff = 52
        assert struct.unpack_from("<I", sf_buf, e_phoff + 5 * 32)[0] == 4
        assert struct.unpack_from("<I", sf_buf, e_phoff + 6 * 32)[0] == 0x6474E551
        struct.pack_into("<8I", sf_buf, e_phoff + 5 * 32, 1, 0x3D000, 0x45000, 0x45000, 0x1000, 0x1000, 5, 0x1000)
        struct.pack_into("<8I", sf_buf, e_phoff + 6 * 32, 1, 0x3E000, 0x47000, 0x47000, 0x1000, 0x1000, 6, 0x1000)
        sf_buf.extend(b"\x00" * (0x3D000 - len(sf_buf)))
        sf_buf.extend(hook_bin.ljust(0x1000, b"\x00"))
        sf_buf.extend(b"\x00" * 0x1010)  # +16B padding keeps RW p_offset+p_filesz strictly < st_size in Android 6 linker

        m, u, g, mt, k, _ = staged[sf_rel]
        staged[sf_rel] = (m, u, g, mt, k, bytes(sf_buf))

    # Omit libNimsWrap.so (causes recursive connect()/__android_log_buf_write deadlock in non-MSM8916 init)

    # Merge any missing font/soundfx files from Jalebi
    f_fonts = {e["name"] for e in f50y.ls("/fonts")}
    for e in jal.ls("/fonts"):
        if e["name"] not in f_fonts:
            n = jal.resolve("/fonts/" + e["name"], False)
            if stat.S_ISREG(n["mode"]):
                put_file("fonts/" + e["name"], jal.read_inode_data(n), 0o644)

    # Trimmed priv-app & app
    for d in sorted(KEEP_PRIV_APPS):
        copy_tree(jal, f"/priv-app/{d}")
    for d in sorted(KEEP_APPS):
        copy_tree(jal, f"/app/{d}")

    # Media audio (skip 720p bootanimation.zip, generate crisp 240x320 one instead)
    copy_tree(jal, "/media/audio")
    put_file("media/bootanimation.zip", make_android_bootanimation(), 0o644)

    # 3. F50Y Custom Android Additions (Launcher APK, T9 IME APK, keylayouts, build.prop, vinput, first-boot setup)
    put_file("priv-app/F50YLauncher/F50YLauncher.apk", open(launcher_apk, "rb").read(), 0o644)
    put_file("app/F50YKeyIME/F50YKeyIME.apk", open(ime_apk, "rb").read(), 0o644)
    for fn, kl_text in KEYLAYOUT_PATCHES.items():
        put_file(f"usr/keylayout/{fn}", kl_text.encode("utf-8"), 0o644)

    f50y_prop = f50y.read_inode_data(f50y.resolve("/build.prop")).decode("utf-8", "replace")
    put_file("build.prop", build_build_prop(f50y_prop), 0o644)
    put_file("bin/install-recovery.sh", b"#!/system/bin/sh\nexit 0\n", 0o750)
    put_file("etc/init.d/99f50y_android", FIRST_BOOT_SH.encode("utf-8"), 0o755)
    if os.path.isfile(VINPUT_BIN):
        put_file("xbin/f50y_vinput", open(VINPUT_BIN, "rb").read(), 0o755)
    if os.path.isfile(KEYD_BIN):
        put_file("xbin/f50y_keyd", open(KEYD_BIN, "rb").read(), 0o755)
    if os.path.isfile(NFCD_BIN):
        put_file("xbin/f50y_nfcd", open(NFCD_BIN, "rb").read(), 0o755)
    if os.path.isfile(CLOUDD_BIN):
        put_file("xbin/f50y_cloudd", open(CLOUDD_BIN, "rb").read(), 0o755)
    for app_name in ("AuroraStore", "Lightning"):
        apk_p = os.path.join(APPS_DIR, f"{app_name}.apk")
        if os.path.isfile(apk_p):
            put_file(f"app/{app_name}/{app_name}.apk", open(apk_p, "rb").read(), 0o644)
    convx_apk = os.path.join(ROOT_DIR, "custom", "android_apps_build", "ConvxMusic.apk")
    if os.path.isfile(convx_apk):
        put_file("app/ConvxMusic/ConvxMusic.apk", open(convx_apk, "rb").read(), 0o644)
    for extra_apk in ("YouTube.apk", "F50YNfc.apk", "F50YCloud.apk"):
        apk_p = os.path.join(ROOT_DIR, "custom", "android_apps_build", extra_apk)
        if os.path.isfile(apk_p):
            put_file(f"etc/f50y_apks/{extra_apk}", open(apk_p, "rb").read(), 0o644)

    put_dir("lost+found", 0o700)

    f50y.close()
    jal.close()

    total_bytes = sum(len(v[5]) for v in staged.values() if v[4] == "-")
    print(f"Total staged /system payload: {len(staged)} entries, {total_bytes / 1048576:.1f} MB (limit ~760 MB)")
    if total_bytes > 740 * 1024 * 1024:
        raise RuntimeError(f"Staged /system too big for F50Y 793MB partition: {total_bytes} B")

    for req in ("bin/surfaceflinger", "bin/app_process32", "bin/dex2oat", "framework/framework.jar",
                "framework/framework-res.apk", "priv-app/F50YLauncher/F50YLauncher.apk",
                "app/F50YKeyIME/F50YKeyIME.apk", "lib/hw/hwcomposer.msm8909.so", "lib/libart.so"):
        if req not in staged:
            raise RuntimeError(f"Missing critical Android port path: {req}")

    os.makedirs(os.path.dirname(OUT_TAR), exist_ok=True)
    with tarfile.open(OUT_TAR, "w") as tf:
        for rel in sorted(staged.keys()):
            mode, uid, gid, mtime, kind, payload = staged[rel]
            ti = tarfile.TarInfo(name=rel)
            ti.mode = mode
            ti.uid = uid
            ti.gid = gid
            ti.mtime = mtime
            if kind == "d":
                ti.type = tarfile.DIRTYPE
                tf.addfile(ti)
            elif kind == "l":
                ti.type = tarfile.SYMTYPE
                ti.linkname = payload.decode("utf-8")
                tf.addfile(ti)
            else:
                ti.type = tarfile.REGTYPE
                ti.size = len(payload)
                tf.addfile(ti, io.BytesIO(payload))

    print(f"[TAR OK] {OUT_TAR} ({os.path.getsize(OUT_TAR) / 1048576:.1f} MB)")
    return OUT_TAR


def pack_ext4_on_phone(tar_path: str) -> str:
    """Use F50Y's Alpine Linux kernel + e2fsprogs in /data/usbmsc_mnt to create Linux-verified system_android.img."""
    adb = ai.find_adb()
    serial = ai.find_f50y_adb_serial(adb)
    print(f"[{serial}] Preparing Linux Alpine tar + e2fsprogs + util-linux (tar on /data, img on /usbmsc)...", flush=True)

    subprocess.run([adb, "-s", serial, "shell", "/system/xbin/alpine 'apk add tar e2fsprogs util-linux >/dev/null 2>&1 || true; echo APK_READY'"], check=True, timeout=120)
    # Free all space on /data/usbmsc_mnt by storing tar on /data/local/tmp (~896MB free) and img on /data/usbmsc_mnt (~941MB free)
    remote_tar = "/data/local/tmp/android_system.tar"
    remote_img = "/data/usbmsc_mnt/system_android.img"
    subprocess.run([
        adb, "-s", serial, "shell",
        f"umount /data/alpine/mnt/newsys 2>/dev/null || true; rm -f /data/usbmsc_mnt/android_system.tar {remote_img}",
    ], check=False, timeout=15)

    local_sz = os.path.getsize(tar_path)
    chk_sz = subprocess.run([
        adb, "-s", serial, "shell",
        f"/data/alpine/bin/busybox stat -c %s {remote_tar} 2>/dev/null || ls -l {remote_tar} 2>/dev/null || echo 0",
    ], capture_output=True, text=True, timeout=10).stdout
    if str(local_sz) in chk_sz:
        print(f"[{serial}] Reusing already-pushed {local_sz/1048576:.1f} MB tar on /data/local/tmp.", flush=True)
    else:
        print(f"[{serial}] Pushing {local_sz/1048576:.1f} MB tar to /data/local/tmp...", flush=True)
        subprocess.run([adb, "-s", serial, "push", tar_path, remote_tar], check=True, timeout=300)

    subprocess.run([
        adb, "-s", serial, "shell",
        "mkdir -p /data/alpine/mnt/usbmsc /data/alpine/mnt/datatmp; "
        "grep -q '/data/alpine/mnt/usbmsc' /proc/mounts || mount -o bind /data/usbmsc_mnt /data/alpine/mnt/usbmsc; "
        "grep -q '/data/alpine/mnt/datatmp' /proc/mounts || mount -o bind /data/local/tmp /data/alpine/mnt/datatmp",
    ], check=True, timeout=15)

    alpine_tar = "/mnt/datatmp/android_system.tar"
    alpine_img = "/mnt/usbmsc/system_android.img"
    build_sh = (
        "set -e; "
        "umount /mnt/newsys 2>/dev/null || true; "
        "losetup -d /dev/block/loop7 2>/dev/null || true; "
        f"rm -f {alpine_img}; "
        "mkdir -p /mnt/newsys; "
        f"truncate -s {SYS_BLOCKS * BLK_SIZE} {alpine_img}; "
        f"mke2fs -t ext4 -I 256 -b {BLK_SIZE} -L system -m 0 -O has_journal,ext_attr,resize_inode,filetype,extent,sparse_super,large_file,extra_isize,^64bit,^metadata_csum,^orphan_file,^huge_file,^dir_nlink,^flex_bg,^dir_index -F {alpine_img}; "
        f"losetup /dev/block/loop7 {alpine_img}; "
        "mount -t ext4 /dev/block/loop7 /mnt/newsys; "
        f"tar --numeric-owner -xpf {alpine_tar} -C /mnt/newsys; "
        "sync; "
        "umount /mnt/newsys; "
        "losetup -d /dev/block/loop7 2>/dev/null || true; "
        f"e2fsck -fn {alpine_img}; "
        f"rm -f {alpine_tar}; "
        f"ls -l {alpine_img}; "
        "echo PACK_EXT4_OK"
    )
    print(f"[{serial}] Formatting & populating ext4 system_android.img via Linux kernel loop mount...", flush=True)
    cp = subprocess.run([adb, "-s", serial, "shell", f"/system/xbin/alpine \"{build_sh}\""], capture_output=True, text=True, timeout=300)
    print(cp.stdout, cp.stderr, flush=True)
    subprocess.run([
        adb, "-s", serial, "shell",
        "umount /data/alpine/mnt/usbmsc 2>/dev/null || true; umount /data/alpine/mnt/datatmp 2>/dev/null || true",
    ], check=False, timeout=10)
    if "PACK_EXT4_OK" not in cp.stdout:
        raise RuntimeError("Linux loop ext4 build failed on F50Y (missing PACK_EXT4_OK sentinel)")

    print(f"[{serial}] Pulling {remote_img} -> {OUT_SYS}...", flush=True)
    subprocess.run([adb, "-s", serial, "pull", remote_img, OUT_SYS], check=True, timeout=300)
    subprocess.run([adb, "-s", serial, "shell", f"rm -f {remote_img}"], check=False, timeout=15)

    # Offline Python Ext4Image sanity check
    chk = Ext4Image(OUT_SYS)
    assert chk.resolve("/bin/surfaceflinger")["size"] > 0
    assert chk.resolve("/bin/app_process32")["size"] > 0
    assert chk.resolve("/framework/framework.jar")["size"] > 0
    assert chk.resolve("/priv-app/F50YLauncher/F50YLauncher.apk")["size"] > 0
    chk.close()
    print(f"[SYS IMG OK] Verified {OUT_SYS} ({os.path.getsize(OUT_SYS):,} B)", flush=True)
    return OUT_SYS


def fetch_extra_apks() -> None:
    """Download open-source Aurora Store & Lightning Browser F-Droid APKs into apps/."""
    import urllib.request
    os.makedirs(APPS_DIR, exist_ok=True)
    items = (
        ("AuroraStore.apk", "https://f-droid.org/repo/com.aurora.store_76.apk"),
        ("Lightning.apk", "https://f-droid.org/repo/acr.browser.lightning_101.apk"),
    )
    for fn, url in items:
        dst = os.path.join(APPS_DIR, fn)
        if os.path.isfile(dst) and os.path.getsize(dst) > 100000:
            print(f"[APK CACHED] {dst} ({os.path.getsize(dst):,} B)")
            continue
        print(f"Downloading {fn} from {url}...", flush=True)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=45) as r, open(dst, "wb") as f:
            f.write(r.read())
        print(f"[APK SAVED] {dst} ({os.path.getsize(dst):,} B)")


def main() -> None:
    ap = argparse.ArgumentParser(description="Build & flash Android 6.0.1 (CM-13.0) port for LYF F50Y")
    ap.add_argument("--fetch-apps", action="store_true", help="Download open-source Aurora Store & Lightning Browser APKs to apps/")
    ap.add_argument("--build-only", action="store_true", help="Build APKs, boot_android.img, and android_system.tar locally")
    ap.add_argument("--reuse-tar", action="store_true", help="Reuse existing custom/android_system.tar")
    ap.add_argument("--pack-on-phone", action="store_true", help="Package tar into verified ext4 system_android.img on F50Y")
    ap.add_argument("--flash", action="store_true", help="Reboot to EDL 9008 and flash boot_android.img + system_android.img")
    ap.add_argument("--flash-only", action="store_true", help="Skip rebuild/repack and flash existing boot_android.img + system_android.img")
    ap.add_argument("--flash-boot", action="store_true", help="Rebuild boot_android.img and flash ONLY boot over EDL 9008")
    ap.add_argument("--diag-boot", action="store_true", help="Build safe-staged diagnostic boot_android.img (use with --build-only or --flash-boot)")
    args = ap.parse_args()

    if args.fetch_apps:
        fetch_extra_apks()

    if args.flash_boot:
        build_android_boot_img(diag_safe=args.diag_boot)
        targets = (("boot", OUT_BOOT),)
        args.flash = True
    elif args.flash_only:
        if not os.path.isfile(OUT_BOOT) or not os.path.isfile(OUT_SYS):
            raise SystemExit(f"Missing {OUT_BOOT} or {OUT_SYS}")
        targets = (("boot", OUT_BOOT), ("system", OUT_SYS))
        args.flash = True
    else:
        targets = (("boot", OUT_BOOT), ("system", OUT_SYS))
        if args.reuse_tar and os.path.isfile(OUT_TAR) and os.path.isfile(OUT_BOOT):
            tar_path = OUT_TAR
            print(f"[REUSE] Using {OUT_BOOT} and {OUT_TAR}")
        else:
            l_apk, i_apk = apps_builder.build_all()
            build_android_boot_img(diag_safe=args.diag_boot)
            tar_path = build_system_tar(l_apk, i_apk)
    if args.build_only and not args.pack_on_phone and not args.flash:
        return

    if not args.flash_only and not args.flash_boot and (args.pack_on_phone or args.flash):
        if not os.path.exists(OUT_SYS) or args.pack_on_phone:
            pack_ext4_on_phone(tar_path)

    if args.flash:
        print("\nReady to flash over EDL 9008...")
        if not edl._list_9008_ports():
            adb = ai.find_adb()
            try:
                s = ai.find_f50y_adb_serial(adb, try_wifi=False)
                print(f"[{s}] Rebooting F50Y into EDL 9008 (adb reboot edl)...", flush=True)
                subprocess.run([adb, "-s", s, "reboot", "edl"], check=False, timeout=8)
            except Exception:
                pass
        wait_edl = 0.0 if edl._list_9008_ports() else 60.0
        ser, fh = edl.connect_firehose(None, wait_edl, edl.DEFAULT_PROG)
        try:
            fh.get_storage_info()
            gpt_raw = fh.read_sectors_mem(0, 34)
            parts = {p["name"].lower(): p for p in edl.parse_gpt(gpt_raw)}
            for part_name, img_path in targets:
                p = parts[part_name]
                payload = open(img_path, "rb").read()
                if len(payload) > p["bytes"]:
                    raise SystemExit(f"Image too large for {part_name}: {len(payload)} > {p['bytes']}")
                n_sec = (len(payload) + fh.sector_size - 1) // fh.sector_size
                print(f"Flashing {img_path} ({len(payload):,} B = {n_sec} sectors) -> {p['name']} (start={p['start']})", flush=True)
                sha = fh.program_bytes(p["start"], payload, label=p["name"])
                print(f"Verifying {p['name']} readback ({n_sec} sectors)...", flush=True)
                fh.verify_sectors_sha256(p["start"], n_sec, sha)
            fh.reset_device()
        finally:
            ser.close()
        print("[FLASHED] Done with SHA-256 verification! Rebooting...", flush=True)


if __name__ == "__main__":
    main()
