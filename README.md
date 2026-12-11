# LYF JioPhone F50Y (`MSM8909`) — EDL Toolkit, F50Y DroidOS 1.0 & Alpine Linux 3.20

Pure-Python reverse-engineering, Qualcomm **EDL 9008** (`Sahara` + `Firehose`) backup/flasher, `boot.img` root patcher, **F50Y Unlocked Pro 2.5**, and **F50Y DroidOS 1.0** (Android-style OS shell + native ARMv7 **Alpine Linux 3.20** environment) for the **LYF F50Y / JioPhone F50Y** (`Qualcomm MSM8909`, `X68N`, Linux `3.10.49`).

> **Zero external flashing suites required:** Pure Python 3 + `pyserial` (plus Android `adb` for stage-2 `/system` overlay sync and DevTools deployment).

---

## Can You Run Stock Android (`AOSP` / APKs) or Other Phones' OS on F50Y?

Measured directly on live hardware (`F50Y` + `/proc/config.gz`):

- **Direct Stock Android / LineageOS / Other Phones' ROMs (`GerdaOS`, `F90M`, `F220B`):** **No prebuilt image exists**, and flashing another phone's firmware will soft-brick or fail display/keypad init due to different partition tables, `dt` LCD init sequences, and keypad matrices.
- **Why full Android (`AOSP` APKs) doesn't work out-of-the-box — even though keypad Android phones share similar hardware:** F50Y's `/system/build.prop` and `23` hardware HALs in `/system/lib/hw/` (`gralloc.msm8909.so`, `hwcomposer.msm8909.so`, `audio.primary.msm8909.so`, `rild`, etc.) actually come from an **Android 6.0.1 (`MMB29M`, `API 23`, `msm8909_512-user`, `armeabi-v7a`)** BSP base! However, LYF/Jio stripped `/system/framework/`, `/system/app/`, `/system/bin/app_process*`, `libart.so`, and `SurfaceFlinger` (`b2g` Gecko sits there instead), leaving only `415,356 kB` RAM and a `240x320` non-touch LCD + T9 keypad. Running true `.apk` apps requires compiling or porting a matching Android 6.0.1 `msm8909` `armeabi-v7a` AOSP framework + D-pad IME on a Linux build host.
- **What we built instead (`F50Y DroidOS 1.0` + Native ARMv7 `Alpine Linux 3.20`):** Uses the working Qualcomm `3.10.49` BSP, modem/VoLTE stack, and display/keypad drivers while replacing the KaiOS shell & bootanimation with a new **Android-style `F50Y DroidOS 1.0` OS** + **on-device ARMv7 Alpine Linux 3.20.10** root userland (`/data/alpine`, `/system/xbin/alpine`, and Gecko Chrome runner `f50y.alpine.cmd` -> `f50y.alpine.out`).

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

## Features (`F50Y DroidOS 1.0` & `F50Y Unlocked Pro 2.5`)

- **Custom OS Shell (`F50Y DroidOS 1.0`):** Android-inspired dark-teal launcher (`launcher.gaiamobile.org`), custom DroidOS bootanimation (`240x320` `ZIP_STORED`), Material-style dock + 3-page app drawer + T9 instant dialer + Quick Settings + on-device Linux Terminal (`deviceinfo.os="F50Y DroidOS 1.0"`).
- **Native ARMv7 Alpine Linux (`3.20.10`):** Extracts official `alpine-minirootfs-armv7` into `/data/alpine` with `/system/xbin/alpine` interactive root shell, `BusyBox v1.36.1`, `apk-tools 2.14.4`, and Chrome bridge `f50y.alpine.cmd` -> `f50y.alpine.out`.
- **Persistent Root ADB + DevTools:** `uid=0(root)` ADB, `ro.secure=0`, `ro.debuggable=1`, `adb-devtools` enabled by default, lockscreen ADB dropout patched in `chrome/chrome/content/devtools/adb.js`, plus `adb_usb.ini` Qualcomm `0x05C6` (`PID_9039` `mtp,adb`) support.
- **Tethering & Hotspot Unlocked:** Enables Wi-Fi Hotspot (`F50Y Hotspot`), USB Tethering, `tethering.dun.required=false`, and hidden Settings UI toggles (`dm.tethering.*.settings.ui="show"`).
- **On-Device Sideloading (`F50Y Unlocker`):** Custom `app://f50y.unlocker.local` system app + `SettingsListener` backend (`f50y.install.zip`) enabling `.zip` & OmniSD app installs directly from device storage without PC.
- **Debloated & Clean Telemetry:** Removes 15 preinstalled carrier bloat/ad apps (`jioads`, `jiocinema`, `jiogames`, etc.) and neutralizes `SalesTrackerService.js`.

---

## Repository Layout

| Path | Purpose |
|---|---|
| `tools/f50y_edl.py` | Pure-Python Sahara + Firehose EDL 9008 GPT inspector, partition dumper, SHA-256 verified flasher, and safety allowlist |
| `tools/f50y_boot_builder.py` | Pure-Python `boot.img` + `070701` CPIO unpack/patch/repack (`fstab` dm-verity removal, permissive SELinux, `/sbin/adbd` root patch) |
| `tools/f50y_rom_builder.py` | Builds the `/system` custom ROM overlay (`omni.ja`, `settings.json`, `settings`/`system`/`default_theme` Gaia zips, `f50y.unlocker.local`) |
| `tools/f50y_droidos_builder.py` | Builds & flashes **F50Y DroidOS 1.0** (`launcher.gaiamobile.org`, `bootanimation.zip`, `omni.ja` Alpine bridge, `/system/xbin/alpine`) |
| `tools/f50y_diag.py` | Pure-Python Qualcomm Diag (`05C6:901D` COM) HDLC NV reader & factory IMEI (`NV 550`) / MAC restorer (`EFS2_DIAG_SYNC`) |
| `tools/f50y_app_installer.py` | DevTools socket (`listTabs` / `webappsActor` / `settingsActor`) client over USB ADB for app `.zip` install & live settings |
| `tools/f50y_customize_one_shot.py` | End-to-end automated workflow: EDL `boot_unlocked.img` flash -> root ADB `/system` overlay push -> live DevTools verification |
| `tools/f50y_ext4.py` | Pure-Python read-only EXT4 image inspector/extractor |
| `tools/f50y_gui.py` & `tools/f50y_web.py` | Real-time Windows SetupAPI/USB `9008`/`900E`/`ADB` desktop & web monitor (`127.0.0.1:8765`) with live screen cast |
| `tools/f50y_cast.py` | scrcpy alternative for KaiOS/Gonk: streams live `240x320` DevTools screenshots (`MJPEG`) & injects `/dev/input/event*` keypad controls |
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
4. **Build, flash, and verify `F50Y DroidOS 1.0` + `Alpine Linux 3.20`:**
   ```bash
   python tools/f50y_droidos_builder.py --wait 600
   python tools/f50y_droidos_builder.py --verify-only
   ```
5. **Download & install curated open-source KaiOS `.zip` apps:**
   ```bash
   python tools/f50y_fetch_apps.py --install --wait 60
   ```

---

## Disclaimer

For educational and device-ownership research on your own hardware. Flashing partitions carries risk if power/USB drops or incompatible firmware is used — always verify SHA-256 readbacks and keep clean backups of `modemst1`, `modemst2`, `fsg`, `persist`, and `aboot`.
