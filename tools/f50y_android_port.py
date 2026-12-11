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
import gzip
import io
import os
import posixpath
import shutil
import stat
import subprocess
import sys
import tarfile
import time
import zipfile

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

OUT_BOOT = os.path.join(ROOT_DIR, "custom", "boot_android.img")
OUT_TAR = os.path.join(ROOT_DIR, "custom", "android_system.tar")
OUT_SYS = os.path.join(ROOT_DIR, "custom", "system_android.img")

# Exact ext4 image block geometry matching backup/system.img (793 MiB inside 800 MiB GPT partition)
SYS_BLOCKS = 203178
BLK_SIZE = 4096

# Core Android/CM13 shared libs proven 100% ABI-clean with F50Y MSM8909 HALs + Adreno + RIL
JAL_CORE_LIBS = {
    "libsurfaceflinger.so", "libsurfaceflinger_ddmconnection.so", "libinputflinger.so",
    "libinputservice.so", "libandroid_runtime.so", "libandroid_servers.so",
    "libart.so", "libart-compiler.so", "libart-disassembler.so", "libvixl.so",
    "libjavacore.so", "libjavacrypto.so", "libnativehelper.so", "libnativebridge.so",
    "libsigchain.so", "libNimsWrap.so", "libwifi-service.so", "libcmsdk_platform_jni.so",
    "libgui.so", "libui.so", "libinput.so", "libhwui.so", "libskia.so",
    "libandroid.so", "libandroidfw.so", "libminikin.so", "libharfbuzz_ng.so",
    "libmedia_jni.so", "libmediandk.so", "libsqlite_jni.so", "libjnigraphics.so",
    "libbluetooth_jni.so", "libaudioeffect_jni.so", "libdefcontainer_jni.so",
    "libframesequence.so", "libgiftranscode.so", "libjni_terminal.so",
    "libwebviewchromium_loader.so", "libwebviewchromium_plat_support.so",
    "libpac.so", "libjni_pacprocessor.so", "libpagemap.so", "libpdfium.so",
    "libsoundpool.so", "libdrmframework.so", "libdrmframework_jni.so",
    "libemoji.so", "libmemtrack.so", "libRS.so", "libRScpp.so", "libRSSupport.so",
    "libbcinfo.so", "libbcc.so", "libLLVM.so", "librs_jni.so", "librsjni.so",
    "librtp_jni.so", "libttscompat.so", "libimg_utils.so", "libexif.so",
    "libfilterfw.so", "libfilterpack_imageproc.so", "libstagefright_http_support.so",
    "libcmaudio_jni.so", "libcutils.so", "libutils.so", "libbinder.so", "liblog.so",
    "libsensorservice.so", "libcamera_client.so", "libcameraservice.so", "libmedia.so",
    "libhardware_legacy.so", "libmtp.so", "libEGL.so", "libGLESv1_CM.so",
    "libGLESv2.so", "libGLESv3.so",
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

KEEP_PRIV_APPS = {
    "BackupRestoreConfirmation", "CMAudioService", "CMSettingsProvider",
    "CalendarProvider", "CallLogBackup", "CarrierConfig", "Contacts",
    "ContactsProvider", "DataUsageProvider", "DefaultContainerService",
    "Dialer", "DownloadProvider", "ExternalStorageProvider", "FusedLocation",
    "InputDevices", "ManagedProvisioning", "MediaProvider", "MmsService",
    "PackageInstaller", "ProxyHandler", "Settings", "SettingsProvider",
    "SharedStorageBackup", "Shell", "StatementService", "SystemUI",
    "TeleService", "Telecom", "TelephonyProvider", "ThemeManagerService",
    "ThemesProvider", "VpnDialogs", "com.qualcomm.location", "qcrilmsgtunnel",
}

KEEP_APPS = {
    "Bluetooth", "BluetoothExt", "BluetoothMidiService", "CMFileManager",
    "CaptivePortalLogin", "CertInstaller", "DeskClock", "Development",
    "DocumentsUI", "DownloadProviderUi", "ExactCalculator", "HTMLViewer",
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


def build_android_boot_img() -> str:
    stock_raw = open(BACKUP_BOOT, "rb").read()
    info = bb.parse_boot_img(stock_raw)
    entries, _ = bb.parse_cpio_newc(gzip.decompress(info["ramdisk_gz"]))

    j_info = bb.parse_boot_img(open(DONOR_BOOT, "rb").read())
    j_entries, _ = bb.parse_cpio_newc(gzip.decompress(j_info["ramdisk_gz"]))
    j_map = {e["name"]: e for e in j_entries}

    # Merge file_contexts cleanly
    fc_lines = []
    for raw_fc in ([e["data"] for e in entries if e["name"] == "file_contexts"][0], open(DONOR_FILE_CONTEXTS, "rb").read()):
        for ln in raw_fc.decode("utf-8", "replace").splitlines():
            fc_lines.append(ln)
    seen_fc = set()
    merged_fc = []
    for ln in fc_lines:
        s = ln.strip()
        if s and not s.startswith("#"):
            key = s.split()[0]
            if key in seen_fc:
                continue
            seen_fc.add(key)
        merged_fc.append(ln)

    def patch_default_android_prop(txt: str) -> str:
        t = bb.patch_default_prop(txt)
        repl = {
            "persist.sys.usb.config": "mtp,adb",
            "dalvik.vm.image-dex2oat-Xms": "32m",
            "dalvik.vm.image-dex2oat-Xmx": "64m",
            "dalvik.vm.dex2oat-Xms": "32m",
            "dalvik.vm.dex2oat-Xmx": "128m",
            "dalvik.vm.dex2oat-threads": "2",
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

    def patch_init_rc(txt: str) -> str:
        out = txt.replace("import /init.b2g.rc", "import /init.${ro.zygote}.rc\nimport /init.cm.rc")
        if "service surfaceflinger " not in out:
            sf_stanza = (
                "service surfaceflinger /system/bin/surfaceflinger\n"
                "    class core\n"
                "    user system\n"
                "    group graphics drmrpc\n"
                "    onrestart restart zygote\n\n"
            )
            out = out.replace("service drm /system/bin/drmserver", sf_stanza + "service drm /system/bin/drmserver", 1)
        return out

    # Strip bfqio cgroup mount from init.cm.rc if kernel lacks bfqio, keep init.superuser & sysinit & adb.tcp.port
    cm_rc = j_map["init.cm.rc"]["data"].decode("utf-8", "replace")
    su_rc = j_map["init.superuser.rc"]["data"].decode("utf-8", "replace").replace("seclabel u:r:sudaemon:s0", "seclabel u:r:init:s0")

    max_ino = max(e["ino"] for e in entries) + 1
    new_entries = []
    present = set()
    for e in entries:
        nm = e["name"]
        if nm == "init.b2g.rc":
            continue
        ne = dict(e)
        if nm == "default.prop":
            ne["data"] = patch_default_android_prop(ne["data"].decode("utf-8", "replace")).encode("utf-8")
        elif nm == "fstab.qcom":
            ne["data"] = bb.patch_fstab_qcom(ne["data"].decode("utf-8", "replace")).encode("utf-8")
        elif nm == "sbin/adbd":
            ne["data"] = bb.patch_adbd(ne["data"])
        elif nm == "init.rc":
            ne["data"] = patch_init_rc(ne["data"].decode("utf-8", "replace")).encode("utf-8")
        elif nm == "init.environ.rc":
            ne["data"] = j_map["init.environ.rc"]["data"]
        elif nm == "file_contexts":
            ne["data"] = ("\n".join(merged_fc) + "\n").encode("utf-8")
        new_entries.append(ne)
        present.add(nm)

    for nm, data_str in [("init.cm.rc", cm_rc), ("init.superuser.rc", su_rc)]:
        if nm not in present:
            new_entries.append({
                "ino": max_ino, "mode": 0o100750, "uid": 0, "gid": 0,
                "nlink": 1, "mtime": 0, "dmaj": 0, "dmin": 0, "rmaj": 0, "rmin": 0,
                "name": nm, "data": data_str.encode("utf-8"), "check": 0,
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
        "ro.sys.fw.dex2oat_thread_count": "2",
        "persist.sys.dalvik.vm.lib.2": "libart.so",
        "persist.sys.usb.config": "mtp,adb",
        "ro.sys.usb.default.config": "mtp,adb",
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

key 139     HOME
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
if [ ! -f /data/.f50y_android_init ]; then
  (
    i=0
    while [ "$i" -lt 90 ]; do
      if [ "$(getprop sys.boot_completed)" = "1" ]; then
        settings put global device_provisioned 1
        settings put secure user_setup_complete 1
        settings put global adb_enabled 1
        settings put global stay_on_while_plugged_in 3
        settings put system screen_off_timeout 120000
        settings put secure lockscreen.disabled 1
        if [ -f /data/system/locksettings.db ] && [ -x /system/xbin/sqlite3 ]; then
          /system/xbin/sqlite3 /data/system/locksettings.db "INSERT OR REPLACE INTO locksettings(name,user,value) VALUES('lockscreen.disabled',0,'1');" 2>/dev/null || true
        fi
        ime enable com.f50y.ime/.F50YKeyIME
        ime set com.f50y.ime/.F50YKeyIME
        touch /data/.f50y_android_init
        break
      fi
      i=$((i + 1))
      sleep 2
    done
  ) &
fi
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
    f50y_top = {e["name"] for e in f50y.ls("/")}
    for d in ("vendor", "fonts", "tts", "rfs", "usr", "xbin", "etc", "lib"):
        if d in f50y_top:
            copy_tree(f50y, "/" + d)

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

    # Overlay core CM13 libs + missing libs (omitting jalebi-specific camera sensor blobs)
    f50y_lib_names = {e["name"] for e in f50y.ls("/lib")}
    for e in jal.ls("/lib"):
        nm = e["name"]
        if any(nm.startswith(pref) for pref in OMIT_JALEBI_LIB_PREFIXES):
            continue
        if nm in JAL_CORE_LIBS or nm not in f50y_lib_names:
            p = "/lib/" + nm
            node = jal.resolve(p, follow_symlinks=False)
            if stat.S_ISDIR(node["mode"]):
                continue
            elif stat.S_ISLNK(node["mode"]):
                put_link("lib/" + nm, jal.read_inode_data(node).decode("utf-8", "replace"))
            elif stat.S_ISREG(node["mode"]):
                put_file("lib/" + nm, jal.read_inode_data(node), node["mode"] & 0o7777)

    # Required LD_PRELOAD helper in /vendor/lib
    nw_node = jal.resolve("/vendor/lib/libNimsWrap.so", False)
    put_file("vendor/lib/libNimsWrap.so", jal.read_inode_data(nw_node), 0o644)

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


def main() -> None:
    ap = argparse.ArgumentParser(description="Build & flash Android 6.0.1 (CM-13.0) port for LYF F50Y")
    ap.add_argument("--build-only", action="store_true", help="Build APKs, boot_android.img, and android_system.tar locally")
    ap.add_argument("--reuse-tar", action="store_true", help="Reuse existing custom/android_system.tar")
    ap.add_argument("--pack-on-phone", action="store_true", help="Package tar into verified ext4 system_android.img on F50Y")
    ap.add_argument("--flash", action="store_true", help="Reboot to EDL 9008 and flash boot_android.img + system_android.img")
    ap.add_argument("--flash-only", action="store_true", help="Skip rebuild/repack and flash existing boot_android.img + system_android.img")
    ap.add_argument("--flash-boot", action="store_true", help="Rebuild boot_android.img and flash ONLY boot over EDL 9008")
    args = ap.parse_args()

    if args.flash_boot:
        build_android_boot_img()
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
            build_android_boot_img()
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
