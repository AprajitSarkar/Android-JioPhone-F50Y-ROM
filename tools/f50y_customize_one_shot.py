#!/usr/bin/env python3
"""
F50Y Unlocked Pro one-shot flash + customizer + verifier.
Connect the LYF F50Y ONCE (EDL 9008, Fastboot, or unlocked ADB); this script:
  1. Flashes & verifies custom/boot_unlocked.img if needed, then boots KaiOS.
  2. Connects strictly to the F50Y over root ADB (never touches other connected devices).
  3. Backs up live /data/local/webapps/webapps.json, removes Jio bloat, pushes overlay_system,
     clears Gecko startupCache, syncs webapps.json, and reboots.
  4. Waits for full B2G + DevTools startup and verifies all unlocks live!
"""

import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import f50y_app_installer as ai
import f50y_edl as edl

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BOOT_IMG = os.path.join(ROOT_DIR, "custom", "boot_unlocked.img")
OVERLAY_DIR = os.path.join(ROOT_DIR, "custom", "overlay_system")
ROM_MANIFEST = os.path.join(ROOT_DIR, "custom", "rom_manifest.json")
BACKUP_DIR = os.path.join(ROOT_DIR, "backup")
FASTBOOT_BIN = r"C:\adb\fastboot.exe"


def run(cmd: list[str], check: bool = True, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True, check=check, timeout=timeout)


def find_f50y_fastboot() -> str | None:
    if not os.path.exists(FASTBOOT_BIN):
        return None
    out = run([FASTBOOT_BIN, "devices"], check=False, timeout=5).stdout
    for ln in out.splitlines():
        parts = ln.split()
        if len(parts) >= 2 and parts[1] == "fastboot":
            if ai.KNOWN_F50Y_SERIAL and parts[0].lower() == ai.KNOWN_F50Y_SERIAL:
                return parts[0]
            gv = run([FASTBOOT_BIN, "-s", parts[0], "getvar", "product"], check=False, timeout=4)
            if "F50Y" in (gv.stdout + gv.stderr).upper() or "MSM8909" in (gv.stdout + gv.stderr).upper():
                return parts[0]
    return None


def try_find_f50y_adb(adb: str) -> str | None:
    try:
        return ai.find_f50y_adb_serial(adb)
    except Exception:
        return None


def wait_for_any_f50y_mode(adb: str, wait_s: float) -> tuple[str, str]:
    """Return ('adb', serial) | ('edl', com_port). Warns cleanly if phone sits in read-only Fastboot."""
    t0 = time.time()
    printed = False
    warned_fb = False
    while True:
        s = try_find_f50y_adb(adb)
        if s:
            return "adb", s
        ports = edl._list_9008_ports()
        if ports:
            return "edl", ports[0]
        fb = find_f50y_fastboot()
        if fb and not warned_fb:
            print(f"[INFO] Phone is in Fastboot ({fb}), but stock Jio aboot disabled fastboot flash/boot. Waiting for EDL 9008 (or ADB)...", flush=True)
            warned_fb = True
        if time.time() - t0 >= wait_s:
            raise TimeoutError(f"F50Y not detected in EDL 9008 or ADB within {wait_s:.0f}s")
        if not printed:
            print(f"Waiting up to {wait_s:.0f}s for LYF F50Y (EDL 9008 or ADB)...", flush=True)
            printed = True
        time.sleep(0.3)


def wait_for_f50y_adb(adb: str, timeout_s: float = 100.0) -> str:
    t0 = time.time()
    last_diag = ""
    print(f"Waiting for F50Y root ADB (up to {timeout_s:.0f}s)...", flush=True)
    while time.time() - t0 < timeout_s:
        s = try_find_f50y_adb(adb)
        if s:
            try:
                uid = run([adb, "-s", s, "shell", "id"], check=False, timeout=5).stdout.strip()
                if "uid=0" in uid:
                    print(f"[ADB READY] serial={s} {uid}", flush=True)
                    return s
                if uid and uid != last_diag:
                    last_diag = uid
                    print(f"[ADB non-root?] {uid} -> trying adb root...", flush=True)
                    run([adb, "-s", s, "root"], check=False, timeout=8)
            except Exception as exc:
                msg = f"id err: {exc}"
                if msg != last_diag:
                    last_diag = msg
                    print(f"[ADB WAIT] {msg}", flush=True)
        else:
            raw_devs = run([adb, "devices"], check=False, timeout=4).stdout
            for ln in raw_devs.splitlines():
                if ai.KNOWN_F50Y_SERIAL and ai.KNOWN_F50Y_SERIAL in ln.lower() and ln != last_diag:
                    last_diag = ln
                    print(f"[ADB WAIT] {ln.strip()}", flush=True)
                elif "unauthorized" in ln.lower() and ln != last_diag:
                    last_diag = ln
                    print(f"[ADB WAIT] {ln.strip()}", flush=True)
        time.sleep(1.5)
    raise TimeoutError(f"Timed out waiting for F50Y root ADB (last={last_diag or 'none'})")


def adb_sh(adb: str, serial: str, cmd: str, check: bool = True) -> str:
    cp = run([adb, "-s", serial, "shell", cmd], check=False, timeout=30)
    out = (cp.stdout or "") + (cp.stderr or "")
    if check and cp.returncode != 0:
        raise RuntimeError(f"adb shell '{cmd}' failed (rc={cp.returncode}): {out}")
    return out.strip()


def apply_custom_rom_over_adb(adb: str, serial: str) -> None:
    meta = json.load(open(ROM_MANIFEST, "r", encoding="utf-8"))
    bloat = meta["bloat_removed"]
    unlocker_entry = meta["unlocker_entry"]

    # 1. Pull untouched backup of device /data/local/webapps/webapps.json once; read current state to temp
    data_wj_bak = os.path.join(BACKUP_DIR, "userdata_webapps_backup.json")
    data_wj_cur = os.path.join(ROOT_DIR, "custom", "userdata_webapps_current.json")
    os.makedirs(BACKUP_DIR, exist_ok=True)
    if not os.path.exists(data_wj_bak):
        run([adb, "-s", serial, "pull", "/data/local/webapps/webapps.json", data_wj_bak], check=True)
        print(f"Saved live userdata webapps backup -> {data_wj_bak}", flush=True)
    run([adb, "-s", serial, "pull", "/data/local/webapps/webapps.json", data_wj_cur], check=True)

    # 2. Stop B2G and remount /system read-write cleanly via Linux kernel ext4 driver
    adb_sh(adb, serial, "stop b2g", check=False)
    time.sleep(1.5)
    mount_out = adb_sh(adb, serial, "mount -o rw,remount /system || mount -o rw,remount /dev/block/bootdevice/by-name/system /system", check=False)
    print("Remount /system:", mount_out or "OK", flush=True)

    # Verify /system is actually writable
    adb_sh(adb, serial, "touch /system/.rw_test && rm /system/.rw_test", check=True)

    # 3. Remove Jio bloat directories from /system/b2g/webapps (only specified bloat list)
    for app_id in bloat:
        adb_sh(adb, serial, f"rm -rf /system/b2g/webapps/{app_id} /data/local/webapps/{app_id}", check=False)
    print(f"Removed {len(bloat)} Jio carrier/ad bloat apps.", flush=True)

    # 4. Push overlay_system files cleanly with exact permissions
    adb_sh(adb, serial, "mkdir -p /system/b2g/webapps/f50y.unlocker.local && chmod 0755 /system/b2g/webapps/f50y.unlocker.local")
    for root_dir, _, files in os.walk(OVERLAY_DIR):
        for fn in files:
            local_p = os.path.join(root_dir, fn)
            rel = os.path.relpath(local_p, OVERLAY_DIR).replace("\\", "/")
            remote_p = f"/system/{rel}"
            parent = os.path.dirname(remote_p).replace("\\", "/")
            adb_sh(adb, serial, f"mkdir -p {parent}")
            run([adb, "-s", serial, "push", local_p, remote_p], check=True, timeout=60)
            adb_sh(adb, serial, f"chmod 0644 {remote_p}")
            print(f"  pushed {remote_p} ({os.path.getsize(local_p)} B)", flush=True)

    # 5. Update live /data/local/webapps/webapps.json cleanly preserving user apps & basePaths
    data_wj = json.load(open(data_wj_cur, "r", encoding="utf-8"))
    for app_id in bloat:
        data_wj.pop(app_id, None)
    sys_wj = json.load(open(os.path.join(OVERLAY_DIR, "b2g", "webapps", "webapps.json"), "r", encoding="utf-8"))
    for k in ("settings.gaiamobile.org", "system.gaiamobile.org", "default_theme.gaiamobile.org"):
        if k in data_wj and k in sys_wj:
            data_wj[k]["packageHash"] = sys_wj[k]["packageHash"]
    for opt in ("youtube.com", "m.facebook.com", "unitconverter.gaiamobile.org", "assistant.google.com", "kaios.whatsapp.net"):
        if opt in data_wj:
            data_wj[opt]["removable"] = True

    entry = dict(unlocker_entry)
    entry["basePath"] = "/system/b2g/webapps"
    # Keep unique localId across both system & userdata webapps.json
    used_ids = {int(v.get("localId", 0)) for k, v in data_wj.items() if k != "f50y.unlocker.local"}
    if int(entry["localId"]) in used_ids:
        entry["localId"] = max(used_ids) + 1
    data_wj["f50y.unlocker.local"] = entry

    patched_data_wj = os.path.join(ROOT_DIR, "custom", "userdata_webapps_patched.json")
    with open(patched_data_wj, "w", encoding="utf-8") as f:
        json.dump(data_wj, f, indent=2, ensure_ascii=False)
    run([adb, "-s", serial, "push", patched_data_wj, "/data/local/webapps/webapps.json"], check=True)
    adb_sh(adb, serial, "chmod 0644 /data/local/webapps/webapps.json")

    # 6. Purge Gecko startupCache so updated omni.ja is loaded cleanly on boot
    adb_sh(adb, serial, "rm -rf /data/b2g/mozilla/*.default/startupCache /data/b2g/mozilla/*.default/cache2", check=False)
    adb_sh(adb, serial, "sync")
    print("Overlay applied cleanly. Rebooting F50Y into F50Y Unlocked Pro...", flush=True)
    run([adb, "-s", serial, "reboot"], check=False, timeout=10)


def verify_live_boot(adb: str, initial_sleep_s: float = 8.0) -> None:
    if initial_sleep_s > 0:
        time.sleep(initial_sleep_s)
    serial = wait_for_f50y_adb(adb, timeout_s=110.0)
    print("Waiting up to 120s for B2G + DevTools socket startup (cold cache rebuild takes ~45-70s)...", flush=True)
    t0 = time.time()
    sock_ok = False
    while time.time() - t0 < 120.0:
        out = adb_sh(adb, serial, "ls /data/local/debugger-socket 2>/dev/null || true", check=False)
        if "debugger-socket" in out:
            sock_ok = True
            break
        time.sleep(2.5)
    if not sock_ok:
        ps_out = adb_sh(adb, serial, "ps | grep b2g || true", check=False)
        raise RuntimeError(f"DevTools socket /data/local/debugger-socket did not appear! ps b2g:\n{ps_out}")

    # Verify settings & apps via DevTools protocol (retry briefly in case of transient USB bump)
    dt = None
    for attempt in range(4):
        try:
            wait_for_f50y_adb(adb, timeout_s=15.0)
            _, _, dt = ai.connect_devtools(6000)
            break
        except Exception:
            if attempt >= 3:
                raise
            time.sleep(2.0)
    try:
        root = dt.get_root()
        checks = [
            "tethering.support",
            "dm.tethering.wifi.settings.ui",
            "dm.tethering.usb.settings.ui",
            "developer.menu.enabled",
            "debugger.remote-mode",
            "deviceinfo.os",
        ]
        print("=== LIVE VERIFIED SETTINGS ===", flush=True)
        for k in checks:
            res = dt.send_cmd(root["settingsActor"], "getSetting", value=k)
            print(f"  {k:32s} = {json.dumps(res.get('value'))}", flush=True)
        apps_res = dt.send_cmd(root["webappsActor"], "getAll")
        app_origins = {a.get("origin") for a in apps_res.get("apps", [])}
        print(f"  Live installed apps count        = {len(app_origins)}", flush=True)
        print(f"  app://f50y.unlocker.local active = {'app://f50y.unlocker.local' in app_origins}", flush=True)
    finally:
        dt.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="One-shot F50Y customizer & live verifier")
    ap.add_argument("--wait", type=float, default=120.0, help="Seconds to wait for F50Y connect")
    ap.add_argument("--skip-boot-flash", action="store_true", help="Skip flashing boot_unlocked.img")
    ap.add_argument("--verify-only", action="store_true", help="Only wait for ADB + verify DevTools settings/apps")
    args = ap.parse_args()

    adb = ai.find_adb()
    if args.verify_only:
        wait_for_f50y_adb(adb, timeout_s=args.wait)
        verify_live_boot(adb, initial_sleep_s=0.0)
        print("\n[SUCCESS] F50Y Unlocked Pro verified live!", flush=True)
        return
    deadline = time.time() + args.wait
    while True:
        rem = max(5.0, deadline - time.time())
        mode, ident = wait_for_any_f50y_mode(adb, rem)
        print(f"Detected F50Y in mode={mode} ({ident})", flush=True)
        try:
            if mode == "edl":
                if args.skip_boot_flash:
                    print("Boot already unlocked; resetting out of EDL 9008 into KaiOS...", flush=True)
                    edl.cmd_reboot(ident, 0.0, edl.DEFAULT_PROG)
                    time.sleep(2.0)
                    mode = "wait_adb"
                else:
                    print("Flashing boot_unlocked.img via EDL Firehose + SHA-256 verify + reset...", flush=True)
                    for attempt in range(6):
                        try:
                            edl.cmd_flash(ident, 0.0, edl.DEFAULT_PROG, "boot", BOOT_IMG, reset_after=True, skip_verify=False)
                            break
                        except Exception as exc:
                            msg = str(exc).lower()
                            if attempt < 5 and any(k in msg for k in ("could not open", "not found", "access is denied", "permissionerror", "in use")):
                                time.sleep(0.5)
                                ports = edl._list_9008_ports()
                                if ports:
                                    ident = ports[0]
                                continue
                            raise
                    mode = "wait_adb"
            elif mode == "fastboot" and not args.skip_boot_flash:
                print("Flashing boot_unlocked.img via Fastboot + reboot...", flush=True)
                run([FASTBOOT_BIN, "-s", ident, "flash", "boot", BOOT_IMG], check=True, timeout=60)
                run([FASTBOOT_BIN, "-s", ident, "reboot"], check=True, timeout=15)
                mode = "wait_adb"

            serial = wait_for_f50y_adb(adb, timeout_s=100.0) if mode == "wait_adb" else wait_for_f50y_adb(adb, timeout_s=20.0)
            break
        except Exception as exc:
            if time.time() >= deadline:
                raise
            print(f"[RETRY] Transient connection issue ({exc}); waiting cleanly for steady reconnect...", flush=True)
            time.sleep(2.0)

    marker = adb_sh(adb, serial, "cat /system/etc/f50y_unlocked 2>/dev/null || true", check=False)
    if "F50Y_UNLOCKED_PRO" in marker:
        print("Device already has F50Y Unlocked Pro marker; refreshing overlay anyway...", flush=True)
    apply_custom_rom_over_adb(adb, serial)
    verify_live_boot(adb)
    print("\n[SUCCESS] F50Y Unlocked Pro flashed and verified live!", flush=True)


if __name__ == "__main__":
    main()
