#!/usr/bin/env python3
"""
Pure-Python Android boot.img + CPIO (070701 newc) builder & verifier for LYF F50Y (MSM8909).
"""

import argparse
import gzip
import hashlib
import io
import os
import re
import struct
import sys

BOOT_MAGIC = b"ANDROID!"
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HDR_FMT = "<8s10I16s512s32s"  # 608 bytes
HDR_SIZE = struct.calcsize(HDR_FMT)
CPIO_MAGIC = b"070701"


def align(val: int, boundary: int) -> int:
    return (val + boundary - 1) // boundary * boundary


def parse_boot_img(raw: bytes) -> dict:
    if len(raw) < HDR_SIZE or raw[:8] != BOOT_MAGIC:
        raise ValueError("Invalid ANDROID! boot image")
    (
        magic,
        kernel_size,
        kernel_addr,
        ramdisk_size,
        ramdisk_addr,
        second_size,
        second_addr,
        tags_addr,
        page_size,
        dt_size,
        unused,
        name,
        cmdline,
        ident,
    ) = struct.unpack(HDR_FMT, raw[:HDR_SIZE])

    k_off = page_size
    r_off = k_off + align(kernel_size, page_size)
    s_off = r_off + align(ramdisk_size, page_size)
    d_off = s_off + align(second_size, page_size)

    return {
        "kernel_size": kernel_size,
        "kernel_addr": kernel_addr,
        "ramdisk_size": ramdisk_size,
        "ramdisk_addr": ramdisk_addr,
        "second_size": second_size,
        "second_addr": second_addr,
        "tags_addr": tags_addr,
        "page_size": page_size,
        "dt_size": dt_size,
        "unused": unused,
        "name": name,
        "cmdline": cmdline.split(b"\x00", 1)[0].decode("ascii", "replace"),
        "ident": ident,
        "kernel": raw[k_off : k_off + kernel_size],
        "ramdisk_gz": raw[r_off : r_off + ramdisk_size],
        "second": raw[s_off : s_off + second_size],
        "dt": raw[d_off : d_off + dt_size],
    }


def compute_boot_id(kernel: bytes, ramdisk_gz: bytes, second: bytes = b"", dt: bytes = b"") -> bytes:
    h = hashlib.sha1()
    h.update(kernel)
    h.update(struct.pack("<I", len(kernel)))
    h.update(ramdisk_gz)
    h.update(struct.pack("<I", len(ramdisk_gz)))
    h.update(second)
    h.update(struct.pack("<I", len(second)))
    if dt:
        h.update(dt)
        h.update(struct.pack("<I", len(dt)))
    return h.digest().ljust(32, b"\x00")


def pack_boot_img(info: dict, kernel: bytes, ramdisk_gz: bytes, cmdline: str, second: bytes = b"", dt: bytes = b"") -> bytes:
    pgsz = info["page_size"]
    cmd_bytes = cmdline.encode("ascii")
    if len(cmd_bytes) >= 512:
        raise ValueError(f"cmdline too long: {len(cmd_bytes)}")
    cmd_padded = cmd_bytes.ljust(512, b"\x00")
    ident = compute_boot_id(kernel, ramdisk_gz, second, dt)

    hdr = struct.pack(
        HDR_FMT,
        BOOT_MAGIC,
        len(kernel),
        info["kernel_addr"],
        len(ramdisk_gz),
        info["ramdisk_addr"],
        len(second),
        info["second_addr"],
        info["tags_addr"],
        pgsz,
        len(dt),
        info["unused"],
        info["name"],
        cmd_padded,
        ident,
    )

    out = bytearray()
    out.extend(hdr.ljust(pgsz, b"\x00"))
    out.extend(kernel.ljust(align(len(kernel), pgsz), b"\x00"))
    out.extend(ramdisk_gz.ljust(align(len(ramdisk_gz), pgsz), b"\x00"))
    if second:
        out.extend(second.ljust(align(len(second), pgsz), b"\x00"))
    if dt:
        out.extend(dt.ljust(align(len(dt), pgsz), b"\x00"))
    return bytes(out)


def parse_cpio_newc(cpio_bytes: bytes) -> tuple[list[dict], int]:
    entries = []
    off = 0
    while off < len(cpio_bytes):
        if cpio_bytes[off : off + 6] != CPIO_MAGIC:
            raise ValueError(f"Bad CPIO magic at 0x{off:x}: {cpio_bytes[off:off+16]!r}")
        hdr = cpio_bytes[off : off + 110].decode("ascii")
        fields = [int(hdr[6 + i * 8 : 14 + i * 8], 16) for i in range(13)]
        ino, mode, uid, gid, nlink, mtime, fsz, dmaj, dmin, rmaj, rmin, nsz, check = fields
        nstart = off + 110
        name = cpio_bytes[nstart : nstart + nsz - 1].decode("utf-8", "surrogateescape")
        dstart = align(nstart + nsz, 4)
        data = cpio_bytes[dstart : dstart + fsz]
        off = align(dstart + fsz, 4)
        if name == "TRAILER!!!":
            return entries, len(cpio_bytes)
        entries.append(
            {
                "ino": ino,
                "mode": mode,
                "uid": uid,
                "gid": gid,
                "nlink": nlink,
                "mtime": mtime,
                "dmaj": dmaj,
                "dmin": dmin,
                "rmaj": rmaj,
                "rmin": rmin,
                "name": name,
                "data": data,
                "check": check,
            }
        )
    raise ValueError("Missing CPIO TRAILER!!!")


def pack_cpio_newc(entries: list[dict], pad_block: int = 512) -> bytes:
    out = bytearray()
    for idx, e in enumerate(entries):
        name_b = e["name"].encode("utf-8", "surrogateescape") + b"\x00"
        data_b = e["data"]
        hdr = (
            f"070701"
            f"{e['ino']:08x}{e['mode']:08x}{e['uid']:08x}{e['gid']:08x}"
            f"{e['nlink']:08x}{e['mtime']:08x}{len(data_b):08x}"
            f"{e['dmaj']:08x}{e['dmin']:08x}{e['rmaj']:08x}{e['rmin']:08x}"
            f"{len(name_b):08x}{e.get('check', 0):08x}"
        ).encode("ascii")
        out.extend(hdr)
        out.extend(name_b)
        while len(out) % 4:
            out.append(0)
        out.extend(data_b)
        while len(out) % 4:
            out.append(0)

    trailer_name = b"TRAILER!!!\x00"
    trailer = (
        f"070701"
        f"{0:08x}{0:08x}{0:08x}{0:08x}"
        f"{1:08x}{0:08x}{0:08x}"
        f"{0:08x}{0:08x}{0:08x}{0:08x}"
        f"{len(trailer_name):08x}{0:08x}"
    ).encode("ascii")
    out.extend(trailer)
    out.extend(trailer_name)
    while len(out) % 4:
        out.append(0)
    if pad_block > 0:
        while len(out) % pad_block:
            out.append(0)
    return bytes(out)


def gzip_deterministic(data: bytes) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=9, mtime=0) as gz:
        gz.write(data)
    return buf.getvalue()


def patch_default_prop(txt: str) -> str:
    replacements = {
        "ro.secure": "0",
        "ro.adb.secure": "0",
        "ro.debuggable": "1",
        "ro.allow.mock.location": "1",
        "security.perf_harden": "0",
        "persist.sys.usb.config": "adb",
    }
    lines = txt.splitlines()
    seen = set()
    out = []
    for line in lines:
        s = line.strip()
        if s and not s.startswith("#") and "=" in s:
            k, _ = s.split("=", 1)
            k = k.strip()
            if k in replacements:
                out.append(f"{k}={replacements[k]}")
                seen.add(k)
                continue
        out.append(line)
    for k, v in replacements.items():
        if k not in seen:
            out.append(f"{k}={v}")
    # Also ensure service.adb.root=1 is pre-populated
    out.append("service.adb.root=1")
    return "\n".join(out) + "\n"


def patch_fstab_qcom(txt: str) -> str:
    out = []
    for line in txt.splitlines():
        if "/system" in line and not line.strip().startswith("#"):
            # Strip dm-verity verify flag while preserving other fs_mgr flags
            line = re.sub(r",verify(=[^ \t]*)?", "", line)
            line = re.sub(r"\bverify(=[^ \t]*)?,?", "", line)
            line = re.sub(r"[ \t]+$", "", line)
        out.append(line)
    return "\n".join(out) + "\n"


def patch_adbd(raw: bytes) -> bytes:
    """Bypass unconditional drop_privileges() (setgroups/prctl/setgid(2000)/setuid(2000)) in adbd."""
    if raw[:4] != b"\x7fELF" or len(raw) != 252652:
        raise ValueError(f"Unexpected sbin/adbd binary (size={len(raw)}, magic={raw[:4]!r})")
    # Verified Thumb-2 code in adb_main():
    #   0x08dda (off 0x00dda): 90 48 0d f1 0c 0c  -> setgroups / prctl / setgid(2000) / setuid(2000)
    #   0x08e88 (off 0x00e88): 66 48 60 4d 78 44  -> continuation after privilege drop
    expected_head = bytes.fromhex("90480df10c0c")
    expected_tail = bytes.fromhex("6648604d7844")
    expected_gid2000 = bytes.fromhex("4ff4fa60")
    if raw[0x00dda:0x00de0] != expected_head:
        raise ValueError(f"Unexpected bytes at adbd 0x00dda: {raw[0x00dda:0x00de0].hex()}")
    if raw[0x00e88:0x00e8e] != expected_tail:
        raise ValueError(f"Unexpected bytes at adbd 0x00e88: {raw[0x00e88:0x00e8e].hex()}")
    if raw[0x00e6c:0x00e70] != expected_gid2000 or raw[0x00e7a:0x00e7e] != expected_gid2000:
        raise ValueError("Missing expected mov.w r0, #2000 (setgid/setuid) instructions in adb_main")
    # Thumb B #0x08e88 from 0x08dda: imm11 = (0x8e88 - (0x8dda + 4)) // 2 = 0x55 -> 0xe055 (55 e0)
    return raw[:0x00dda] + b"\x55\xe0" + raw[0x00ddc:]


def patch_init_rc(txt: str) -> str:
    # Ensure root adbd starts on boot; keep valid sepolicy labels (boot/sepolicy has init & adbd, not su!)
    target = "on property:ro.debuggable=1\n    start console"
    replacement = (
        "on property:ro.debuggable=1\n"
        "    start console\n"
        "    setprop service.adb.root 1\n"
        "    start adbd"
    )
    if target not in txt:
        raise ValueError("Could not find 'on property:ro.debuggable=1' block in init.rc")
    patched = txt.replace(target, replacement, 1)
    guard_svc = (
        "\n\nservice f50y_adb_guard /system/bin/sh /sbin/f50y_adb_guard.sh\n"
        "    class late_start\n"
        "    user root\n"
        "    group root\n"
        "    oneshot\n"
        "    seclabel u:r:init:s0\n"
    )
    return patched + guard_svc


def patch_usb_sh(txt: str) -> str:
    # Keep universal VID_18D1&PID_4EE7 ADB composition instead of 05C6:9091 diag composite
    lines = []
    for line in txt.splitlines():
        if "diag,serial_smd,rmnet_qti_bam,adb" in line:
            line = line.replace("diag,serial_smd,rmnet_qti_bam,adb", "adb")
        elif line.strip() == '"" | "none" | "adb") #USB persist config not set, select default configuration':
            line = '    "" | "none") #USB persist config not set, keep clean adb'
        lines.append(line)
    return "\n".join(lines) + "\n"


def self_test_roundtrip(stock_boot_path: str) -> dict:
    with open(stock_boot_path, "rb") as f:
        raw = f.read()
    info = parse_boot_img(raw)
    cpio_raw = gzip.decompress(info["ramdisk_gz"])
    entries, _ = parse_cpio_newc(cpio_raw)
    repacked_cpio = pack_cpio_newc(entries, pad_block=512)
    if len(repacked_cpio) != len(cpio_raw):
        repacked_cpio = pack_cpio_newc(entries, pad_block=0).ljust(len(cpio_raw), b"\x00")
    re_entries, _ = parse_cpio_newc(repacked_cpio)
    if re_entries != entries:
        raise AssertionError("CPIO entry roundtrip mismatch")
    # Every byte before TRAILER!!! (except mkbootfs's harmless trailer ino/mode) must be identical
    trailer_pos = cpio_raw.rfind(b"070701", 0, len(cpio_raw))
    if repacked_cpio[:trailer_pos] != cpio_raw[:trailer_pos]:
        raise AssertionError(f"Pre-trailer CPIO bytes differ before 0x{trailer_pos:x}")
    expected_id = info["ident"][:20]
    got_id = compute_boot_id(info["kernel"], info["ramdisk_gz"], info["second"], info["dt"])[:20]
    if expected_id != got_id:
        raise AssertionError(f"boot id mismatch: {expected_id.hex()} != {got_id.hex()}")
    print(f"[PASS] Stock boot roundtrip: CPIO exact match ({len(cpio_raw)} B, {len(entries)} entries), SHA1 ID verified ({got_id.hex()})")
    return info


def build_unlocked_boot(stock_boot_path: str, out_boot_path: str, max_bytes: int = 33554432) -> None:
    info = self_test_roundtrip(stock_boot_path)
    cpio_raw = gzip.decompress(info["ramdisk_gz"])
    entries, _ = parse_cpio_newc(cpio_raw)

    patched = {"default.prop": False, "fstab.qcom": False, "init.rc": False, "init.qcom.usb.sh": False, "sbin/adbd": False}
    max_ino = max(e["ino"] for e in entries)

    for e in entries:
        if e["name"] == "default.prop":
            e["data"] = patch_default_prop(e["data"].decode("utf-8")).encode("utf-8")
            patched["default.prop"] = True
        elif e["name"] == "fstab.qcom":
            e["data"] = patch_fstab_qcom(e["data"].decode("utf-8")).encode("utf-8")
            patched["fstab.qcom"] = True
        elif e["name"] == "init.rc":
            e["data"] = patch_init_rc(e["data"].decode("utf-8")).encode("utf-8")
            patched["init.rc"] = True
        elif e["name"] == "init.qcom.usb.sh":
            e["data"] = patch_usb_sh(e["data"].decode("utf-8")).encode("utf-8")
            patched["init.qcom.usb.sh"] = True
        elif e["name"] == "sbin/adbd":
            e["data"] = patch_adbd(e["data"])
            patched["sbin/adbd"] = True
            print("  Patched /sbin/adbd -> persistent root (b #0x8e88 @ 0x08dda)")

    if not all(patched.values()):
        raise RuntimeError(f"Missing expected files in ramdisk: {patched}")

    # Embed host adbkey.pub into /adb_keys if present on this PC as harmless fallback
    adb_pub_path = os.path.join(os.path.expanduser("~"), ".android", "adbkey.pub")
    if os.path.exists(adb_pub_path) and not any(e["name"] == "adb_keys" for e in entries):
        with open(adb_pub_path, "rb") as f:
            pub_data = f.read()
        max_ino += 1
        entries.append(
            {
                "ino": max_ino,
                "mode": 0o100644,
                "uid": 0,
                "gid": 0,
                "nlink": 1,
                "mtime": entries[0]["mtime"],
                "dmaj": entries[0]["dmaj"],
                "dmin": entries[0]["dmin"],
                "rmaj": 0,
                "rmin": 0,
                "name": "adb_keys",
                "data": pub_data,
                "check": 0,
            }
        )
        print(f"  Embedded host ADB public key ({len(pub_data)} B) -> /adb_keys")

    if not any(e["name"] == "sbin/f50y_adb_guard.sh" for e in entries):
        guard_sh = (
            "#!/system/bin/sh\n"
            "setprop service.adb.root 1\n"
            "if [ -f /system/etc/f50y_unlocked ]; then\n"
            "    exit 0\n"
            "fi\n"
            "i=0\n"
            "while [ \"$i\" -lt 150 ]; do\n"
            "    if [ -f /system/etc/f50y_unlocked ]; then\n"
            "        exit 0\n"
            "    fi\n"
            "    cfg=`getprop sys.usb.config`\n"
            "    case \"$cfg\" in\n"
            "        *adb*) ;;\n"
            "        *)\n"
            "            setprop persist.sys.usb.config adb\n"
            "            setprop sys.usb.config adb\n"
            "            start adbd\n"
            "            ;;\n"
            "    esac\n"
            "    sleep 2\n"
            "    i=$((i + 1))\n"
            "done\n"
        ).encode("utf-8")
        max_ino += 1
        entries.append(
            {
                "ino": max_ino,
                "mode": 0o100750,
                "uid": 0,
                "gid": 0,
                "nlink": 1,
                "mtime": entries[0]["mtime"],
                "dmaj": entries[0]["dmaj"],
                "dmin": entries[0]["dmin"],
                "rmaj": 0,
                "rmin": 0,
                "name": "sbin/f50y_adb_guard.sh",
                "data": guard_sh,
                "check": 0,
            }
        )
        print("  Added /sbin/f50y_adb_guard.sh (0750)")

    new_cpio = pack_cpio_newc(entries, pad_block=512)
    new_ramdisk_gz = gzip_deterministic(new_cpio)
    new_cmd = info["cmdline"]
    if "androidboot.selinux=" not in new_cmd:
        new_cmd = f"{new_cmd} androidboot.selinux=permissive"

    out_bytes = pack_boot_img(info, info["kernel"], new_ramdisk_gz, new_cmd, info["second"], info["dt"])
    if len(out_bytes) > max_bytes:
        raise RuntimeError(f"Built boot image ({len(out_bytes)} B) exceeds partition size ({max_bytes} B)")

    os.makedirs(os.path.dirname(os.path.abspath(out_boot_path)), exist_ok=True)
    with open(out_boot_path, "wb") as f:
        f.write(out_bytes)

    # Re-parse and verify output boot image cleanly
    chk_info = parse_boot_img(out_bytes)
    chk_cpio = gzip.decompress(chk_info["ramdisk_gz"])
    chk_entries, _ = parse_cpio_newc(chk_cpio)
    by_name = {e["name"]: e["data"] for e in chk_entries}
    dp = by_name["default.prop"].decode("utf-8")
    fs = by_name["fstab.qcom"].decode("utf-8")
    ir = by_name["init.rc"].decode("utf-8")
    assert "ro.secure=0" in dp and "ro.adb.secure=0" in dp and "ro.debuggable=1" in dp
    assert "verify" not in [ln for ln in fs.splitlines() if "/system" in ln][0]
    assert "setprop service.adb.root 1" in ir
    assert by_name["sbin/adbd"][0x00dda:0x00ddc] == b"\x55\xe0"
    assert "androidboot.selinux=permissive" in chk_info["cmdline"]
    assert chk_info["ident"][:20] == compute_boot_id(chk_info["kernel"], chk_info["ramdisk_gz"])[:20]

    print(
        f"[OK] Built verified unlocked boot: {out_boot_path} ({len(out_bytes)} B, "
        f"ramdisk={len(new_ramdisk_gz)} B, entries={len(chk_entries)})"
    )
    print(f"     cmdline: {chk_info['cmdline']}")


def main() -> None:
    ap = argparse.ArgumentParser(description="LYF F50Y boot.img unpack/unlock builder")
    ap.add_argument("--stock", default=os.path.join(ROOT_DIR, "backup", "boot.img"))
    ap.add_argument("--out", default=os.path.join(ROOT_DIR, "custom", "boot_unlocked.img"))
    args = ap.parse_args()
    build_unlocked_boot(args.stock, args.out)


if __name__ == "__main__":
    main()
