# LYF JioPhone F50Y (`MSM8909`) — EDL Toolkit, Root Boot Patcher & F50Y Unlocked Pro ROM

Pure-Python reverse-engineering, Qualcomm **EDL 9008** (`Sahara` + `Firehose`) backup/flasher, `boot.img` root patcher, and **F50Y Unlocked Pro 2.5** custom ROM builder for the **LYF F50Y / JioPhone F50Y** (`Qualcomm MSM8909`, `X68N`, KaiOS 2.5 / Gonk over Linux `3.10.49`).

> **Zero external flashing suites required:** Pure Python 3 + `pyserial` (plus Android `adb` for stage-2 `/system` overlay sync and DevTools deployment).

---

## Hardware & Bootloader Research Findings

Measured directly on live hardware (`F50Y`) and stock firmware dumps:

- **SoC / Memory / Display:** `Qualcomm MSM8909` (`armv7l`, Linux `3.10.49`), `415,356 kB` usable RAM (~`405 MB`), `800 MB` `/system`, `1.12 GB` `/userdata`, `240x320` non-touch framebuffer (`fb0`), hardware T9 `matrix_keypad` + `qpnp_pon` + `gpio-keys`.
- **Fastboot Lockdown (`aboot`):** Disassembling stock `aboot.img` and testing live Fastboot confirms JioPhone `aboot` only exposes `getvar:` and `download:` — `flash`, `boot`, `reboot`, and `oem` return `FAILED (remote: 'unknown command')`. **Qualcomm EDL `9008` is the only pre-boot flash path.** (`devinfo` reports `is_unlocked=1`, so custom `boot.img` images boot without signature failure.)
- **EDL Firehose USB ZLP Rule (`qcser.sys`):** When `<configure ... ZlpAwareHost="1" />` is active on Windows `qcser.sys`, splitting a `<program>` payload across sub-writes corrupts flash around `0x4000`. Sending each `256 KB` (`512`-sector) `<program>` chunk in **one contiguous `ser.write()`** guarantees bit-exact eMMC writes (`SHA-256` readback verified).
- **KaiOS `adbd` Root Drop + SEPolicy Fix:**
  - Stock `/sbin/adbd` (`e_type=2` Thumb-2 ELF) unconditionally executes `setgroups`, `prctl(PR_CAPBSET_DROP)`, `setgid(2000)`, and `setuid(2000)` at `VA 0x08dda..0x08e84` regardless of `service.adb.root`. Patching `0x00dda` to `b #0x8e88` (`55 e0`) preserves `uid=0(root)` directly at boot.
  - Stock `-user` `boot/sepolicy` excludes `su`; services with `seclabel u:r:su:s0` fail `setexeccon()` even under `androidboot.selinux=permissive`. Keep `service adbd` on `u:r:adbd:s0` and helper services on `u:r:init:s0`.
- **Baseband SIM Lock Boundary:** Carrier UI restrictions and Dual-SIM/VoLTE toggles are unlocked in Gaia/Gecko, and the included **F50Y Unlocker** app includes an NCK code entry dialog; however, actual SIM network lock validation lives in RSA-signed `modem.img` and TrustZone SFS (`/persist/data/sfs`), so foreign carrier SIMs still require a valid carrier NCK unlock code.

---

## Features (`F50Y Unlocked Pro 2.5`)

- **Persistent Root ADB + DevTools:** `uid=0(root)` ADB, `ro.secure=0`, `ro.debuggable=1`, `adb-devtools` enabled by default, lockscreen ADB dropout patched in `chrome/chrome/content/devtools/adb.js`, plus `adb_usb.ini` Qualcomm `0x05C6` (`PID_9039` `mtp,adb`) support.
- **Tethering & Hotspot Unlocked:** Enables Wi-Fi Hotspot (`F50Y Hotspot`), USB Tethering, `tethering.dun.required=false`, and hidden Settings UI toggles (`dm.tethering.*.settings.ui="show"`).
- **On-Device Sideloading (`F50Y Unlocker`):** Custom `app://f50y.unlocker.local` system app + `SettingsListener` backend (`f50y.install.zip`) enabling `.zip` & OmniSD app installs directly from device storage without PC.
- **Debloated & Clean Telemetry:** Removes 15 preinstalled carrier bloat/ad apps (`jioads`, `jiocinema`, `jiogames`, etc.) and neutralizes `SalesTrackerService.js`.
- **Visual Refresh:** Dark-cyan theme (`default_theme.gaiamobile.org`) + custom `F50Y Unlocked Pro` wallpaper (`deviceinfo.os="F50Y Unlocked Pro 2.5"`).

---

## Repository Layout

| Path | Purpose |
|---|---|
| `tools/f50y_edl.py` | Pure-Python Sahara + Firehose EDL 9008 GPT inspector, partition dumper, SHA-256 verified flasher, and safety allowlist |
| `tools/f50y_boot_builder.py` | Pure-Python `boot.img` + `070701` CPIO unpack/patch/repack (`fstab` dm-verity removal, permissive SELinux, `/sbin/adbd` root patch) |
| `tools/f50y_rom_builder.py` | Builds the `/system` custom ROM overlay (`omni.ja`, `settings.json`, `settings`/`system`/`default_theme` Gaia zips, `f50y.unlocker.local`) |
| `tools/f50y_app_installer.py` | DevTools socket (`listTabs` / `webappsActor` / `settingsActor`) client over USB ADB for app `.zip` install & live settings |
| `tools/f50y_customize_one_shot.py` | End-to-end automated workflow: EDL `boot_unlocked.img` flash -> root ADB `/system` overlay push -> live DevTools verification |
| `tools/f50y_ext4.py` | Pure-Python read-only EXT4 image inspector/extractor |
| `tools/f50y_gui.py` & `tools/f50y_web.py` | Real-time Windows SetupAPI/USB `9008`/`900E`/`ADB` desktop & web monitor (`127.0.0.1:8765`) |
| `tools/f50y_fetch_apps.py` | Fetches & installs curated open-source KaiOS `.zip` games/utilities (`Frogr`, `Pak-Man`, `User's Sudoku`, `Wallace Toolbox`) |
| `custom/rom_manifest.json` | Bloat removal list & custom app registry manifest |

---

## Quick Start

> **Important:** You must place your own stock partition dumps in `backup/` (`boot.img`, `system.img`, etc.) and compatible MSM8909 Firehose programmer `.bin` in `firmware/` before flashing. Always back up `modemst1`, `modemst2`, `fsg`, and `persist` first.

1. **Enter EDL `9008` and back up critical partitions (including IMEI/EFS):**
   ```bash
   python tools/f50y_edl.py --wait 60 dump CORE
   ```
2. **Build `boot_unlocked.img` & `overlay_system/`:**
   ```bash
   python tools/f50y_boot_builder.py --stock backup/boot.img --out custom/boot_unlocked.img
   python tools/f50y_rom_builder.py
   ```
3. **One-shot flash, install ROM overlay, and verify live:**
   ```bash
   python tools/f50y_customize_one_shot.py --wait 600
   ```
4. **Download & install curated open-source KaiOS `.zip` apps:**
   ```bash
   python tools/f50y_fetch_apps.py --install --wait 60
   ```

---

## Can You Run Full Android / KaiOS 3.0 on F50Y?

- **Stock Android (`AOSP` / `ART` APKs):** F50Y ships with **no Android Java framework (`NO_FRAMEWORK`, no `app_process`, no `SurfaceFlinger`)**, only `~405 MB` usable RAM, an `800 MB` `/system` partition, a `240x320` non-touch LCD, and a hardware T9 `matrix_keypad`. Standard Android ROMs/APKs will not fit or work cleanly without heavy custom BSP compilation and D-pad IME workarounds.
- **Other Phones' Custom ROMs (`GerdaOS`, JioPhone `F90M`/`F220B`):** Incompatible partition tables, `dt` display init sequences, and keypad matrices — do **not** flash firmware from other models.

---

## Disclaimer

For educational and device-ownership research on your own hardware. Flashing partitions carries risk if power/USB drops or incompatible firmware is used — always verify SHA-256 readbacks and keep clean backups of `modemst1`, `modemst2`, `fsg`, `persist`, and `aboot`.
