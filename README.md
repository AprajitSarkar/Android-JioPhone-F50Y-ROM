# Android JioPhone F50Y ROM (`CyanogenMod 13 / Android 6.0.1`) & EDL Toolkit

Genuine **Android 6.0.1 (`CyanogenMod 13 / armeabi-v7a`)** port, **F50Y DroidOS 1.0**, pure-Python Qualcomm **EDL 9008** (`Sahara` + `Firehose`) backup/flasher, and **Alpine Linux 3.20** toolkit for the **LYF F50Y / JioPhone F50Y** (`Qualcomm MSM8909`, `armv7l`, Linux `3.10.49`).

> **Highlights:** Native `240x320` **RGB565** hardware LCD support (zero stripes), **Auto-Hidden Immersive Navigation Bar** (swipe up from bottom edge when using touch), **JioPhone-Style Quick Control Panel & Live Notification Center (`PanelActivity` + `F50YNotifService`)** with **Hardware Flashlight/Torch (`0`-key hold + Quick Tile)**, **Flipper Zero NFC Suite (`F50YNfc.apk` + `f50y_nfcd`) & Bluetooth Android Companion (`F50YNfcCompanion.apk`)** supporting NTAG213/215/216 dumps, EMV detection, Clean Scanning UI, Reader Sniffer, UID Cloning, Raw APDU & bidirectional `.nfc` card sync over Bluetooth SPP, **Any-Key Screen Wake & Instant `<300ms` Up-Button Lockscreen Unlock** (`30s` Auto-Lock + Swipe Lock Screen), **Self-Hosted Wi-Fi Cloud Phone (`F50YCloud.apk` + `f50y_cloudd` @ `:8080`)**, **Native YouTube (`YouTube.apk`)** (`144p–1080p`, Landscape Fullscreen), **Hardware `scrcpy` & `screenrecord`**, **Borderless Home Screen (`F50YLauncher` v4)**, **Convx Music (`YouTube Music + Offline MP3`)**, **Camera (`Snap` + `Gallery2`)**, **Lightning Browser**, **Aurora Store**, **T9 Keypad IME**, and **Wireless ADB (`:5555`)**.

---

## Screenshots (`240x320` QVGA Hardware UI)

| Home & Live Music Bar | Borderless App Menu | Convx Music Player |
| :---: | :---: | :---: |
| ![Home Screen with Live Music Bar](docs/screenshots/home_music.png) | ![Borderless App Menu](docs/screenshots/app_menu.png) | ![Convx Music Player](docs/screenshots/convx_player.png) |

| Convx Music Search | D-Pad Recent Apps | 5s Power Menu |
| :---: | :---: | :---: |
| ![Convx Music Search](docs/screenshots/convx_search.png) | ![D-Pad Recents Manager](docs/screenshots/recents.png) | ![Power Menu](docs/screenshots/power_menu.png) |

| Clean Borderless Home | YouTube Home (Big Cards) | YouTube VOD Player |
| :---: | :---: | :---: |
| ![Home Screen Idle](docs/screenshots/home_idle.png) | ![YouTube Home](docs/screenshots/youtube_home.png) | ![YouTube Player](docs/screenshots/youtube_player.png) |

| YouTube Landscape Fullscreen | NFC Studio (NXP NQ330 RX/TX) | Cloud Cast (:8080 Self-Hosted) |
| :---: | :---: | :---: |
| ![YouTube Landscape Fullscreen](docs/screenshots/youtube_fullscreen.png) | ![NFC Studio RX/TX](docs/screenshots/nfc_studio.png) | ![Cloud Cast Server](docs/screenshots/cloud_cast.png) |

| Menu Call / Soft-L Uninstall | JioPhone Quick Settings + Torch | JioPhone Live Notifications |
| :---: | :---: | :---: |
| ![Menu Uninstall Dialog](docs/screenshots/menu_uninstall.png) | ![JioPhone Quick Panel & Torch](docs/screenshots/panel_quick.png) | ![JioPhone Notification Center](docs/screenshots/panel_alerts.png) |

| Flipper NFC (Clean Scanning) | Flipper NFC Tools & Sniffer | F50Y <-> Android Bluetooth Link |
| :---: | :---: | :---: |
| ![Flipper NFC Clean Scan](docs/screenshots/nfc_scanning.png) | ![Flipper NFC Tools](docs/screenshots/nfc_tools.png) | ![F50Y Bluetooth Link](docs/screenshots/nfc_bt.png) |

| Volume Control Bar Overlay | Bluetooth Long-Press Settings | Android Companion (Scan) |
| :---: | :---: | :---: |
| ![JioPhone Volume Bar](docs/screenshots/panel_volume.png) | ![Bluetooth Long-Press Settings](docs/screenshots/panel_bt_settings.png) | ![Companion Scan](docs/screenshots/companion_ui.png) |

| Companion Emulate & Clone | Companion Saved Files | Companion Power Lab |
| :---: | :---: | :---: |
| ![Companion Emulate](docs/screenshots/companion_emulate.png) | ![Companion Files](docs/screenshots/companion_files.png) | ![Companion Lab Tools](docs/screenshots/companion_tools.png) |

---

## Android 6.0.1 (`CM13`) Port Architecture

Measured and built directly for F50Y hardware (`405 MB` RAM, `800 MB` `/system`, `240x320` non-touch `gc9305` SPI LCD, T9 + D-Pad keypad):

- **Kernel & Hardware BSP Preservation:** Keeps F50Y's untouched Linux `3.10.49` kernel, `dt`, `mm-qcamera-daemon`, Adreno 304 GPU drivers, RIL/Modem, Audio, and `WCNSS` Wi-Fi firmware while grafting CyanogenMod 13 (`API 23`, `armeabi-v7a`) ART, Framework, and SystemUI.
- **Native RGB565 LCD + VirtualDisplay `scrcpy` Fix (`tools/f50y_sfhook.c`):**
  - Patches F50Y `hwcomposer.msm8909.so` (`hwc_getDisplayAttributes` handling `HWC_DISPLAY_NO_ATTRIBUTE` & attribute `6`) and CM13 `libsurfaceflinger.so` (`HWComposer::getFormat(0)` -> `HAL_PIXEL_FORMAT_RGB_565`, `chooseEglConfig` `5-6-5-0`) so the `gc9305` panel renders cleanly without stripes, while `HWComposer::getFormat(disp != 0)` returns `HAL_PIXEL_FORMAT_RGBA_8888`.
  - Injects a position-independent `DisplayDevice::makeCurrent`/`swapBuffers` GPU FBO/blit hook (`tools/f50y_sfhook.c`) so VirtualDisplays (`scrcpy`, `screenrecord`) compose on the primary `ctx565` sharegroup via an `RGBA_8888` FBO and blit to `mEGLSurface` through a shared `ctx8888` context for `OMX.qcom.video.encoder.avc`. (Note: Android 6.0.1 / API 23 requires `scrcpy` <= `v3.3.4`; `scrcpy 4.1+` throws `NoClassDefFoundError` on `java.util.function.Predicate`.)
- **Bluetooth Fix:** Overlays CM13 `/system/lib/hw/bluetooth.default.so` so `com.android.bluetooth` matches `libbluetooth_jni.so` ABI without crashing, and sets `qcom.bluetooth.soc=smd` / `net.bt.name=F50Y`.
- **SoftKeymaster & Location Fixes:** Excludes QSEE `keystore.msm8909.so` / `gatekeeper.msm8909.so` / `keystore.qcom.so` (clean fallback to `keystore.default.so`) and omits incompatible `com.qualcomm.location` glue, plus disables mismatched `dpmd`/`ppd` loops.
- **Immersive Navigation & Keypad Wake (`tools/f50y_keyd.c`):**
  - Persists `policy_control=immersive.navigation=*` + `immersive_mode_confirmations=confirmed` so navigation buttons stay hidden during keypad usage and appear only when swiping up from the bottom edge via touch.
  - **Any-Key Screen Wake + Instant Unlock:** Pressing any keypad key wakes the LCD cleanly without toggling sleep; pressing **D-Pad Up** or **OK** on the Swipe Lock Screen unlocks in `<300ms` via Binder (`service call window 51`).
  - **Red / End / Power button (`116`):**
    - Screen **OFF** -> Wakes to **Swipe Lock Screen** (auto-locks after `30s` inactivity even while charging)
    - On **Lock Screen** -> Tap **OK** or **D-Pad Up** to swipe unlock; tap **Red** again to sleep
    - Short tap while **typing (keyboard open)** -> **Backspace (`DEL`)**
    - Short tap on **Home Screen** -> **Lock Screen** (`KEY_POWER`)
    - Short tap inside **any other app / menu** -> **End Call / Back**
    - Hold **`3s` anywhere** -> **Instant Home** (`KEY_HOME` fires at 3.0s without needing release)
    - Hold **`5s` anywhere** -> **Power Menu** (`Power off / Reboot / Airplane mode`)
  - **Soft Left (`139`):**
    - **Single Click in any app** -> Opens / closes JioPhone **Notifications (`PanelActivity` `Notices`)**
    - **Double Click (`< 320ms`) in any app** -> Opens / closes JioPhone **Quick Status Bar (`PanelActivity` `3x4` grid)** (`127.0.0.1:18840` IPC with `OK` handshake)
    - Hold **`>= 600ms`** -> **Options Menu (`KEY_MENU`)**
  - **`0` Key (`11`):** Short = `0` / Space | **Hold `>= 550ms` = Hardware Flashlight Toggle** (`/sys/class/leds/flashlight/brightness` `127`/`0` from any screen!)
  - **Soft Right (`158`):**
    - Short tap -> **Back**
    - Hold **`>= 550ms`** -> Opens **Custom D-Pad Recent Apps Manager (`RecentsActivity`)** (`Up/Down` through apps & `Close All`, `Left/Right` switches between Open App card and `[X]` Force-Stop/Close button)
  - **Green Call (`231`):** Opens **F50Y Dialpad** / dials selected number
  - **`*` Key (`522`):** Short = `*` | **Hold `>= 450ms` = Volume Dialog Mode** (`Up/Down` adjusts volume)
  - **`#` Key (`523`):** Short = `#` / T9 mode (`abc` / `ABC` / `123`) | **Hold `>= 550ms` = Toggle D-Pad Mouse Cursor Mode** (D-Pad glides cursor @ 60Hz, Center OK = Left Click, `*` = Scroll Up, `#` = Scroll Down)
- **Built-in Keypad Apps (`tools/f50y_android_apps.py`, `tools/f50y_convx_app.py`, `tools/f50y_youtube_app.py`, `tools/f50y_nfc_app.py`, & `tools/f50y_cloud_app.py`):**
  - `F50YLauncher.apk` (`com.f50y.launcher` v4 + `tools/f50y_panel_app.py`): Borderless `240x320` Home Screen with live **Clock + Seconds**, **Now Playing controls (`<< Prev | Play/Pause | Next >>`)**, live **NFC / TORCH / Alert indicators**, JioPhone **Quick Status Bar (`3x4` D-pad tiles: Wi-Fi, Data, Torch `127`/`0`, Bluetooth, Location, Volume Bar beside Location, Brightness, Hotspot, Airplane, NFC Status Toggle, Settings, Notices)** with **Long-Press (`>= 520ms` `OK` or Touch Hold) to open each item's Android Settings**, **`⚙ Set`** header shortcut, **`F50YNotifService` Notification Center**, `MenuActivity` (`Call` uninstall), `RecentsActivity`, and `DialpadActivity`.
  - `YouTube.apk` (`com.f50y.youtube`): Native hardware-accelerated H.264 + AAC player with loopback proxy, full-width big card Home/Category feeds (`All`, `Music`, `Tech`, `Gaming`, `Cricket`, `News`), **144p / 240p / 360p / 480p / 720p / 1080p Quality Picker (`0`)**, **`#` / `Full` Landscape (`-90°`/`+90°`) & Vertical Fullscreen (`2` flips orientation)**, **`1`/`3` Volume Down/Up**, `Left/Right` (or `Up/Down` in landscape) `±10s` seek, T9 Search, Saved Watchlist & Up Next.
  - `F50YNfc.apk` (`com.f50y.nfc` v2 + `tools/f50y_nfcd.c`) & `F50YNfcCompanion.apk` (`com.f50y.nfc.companion`): Flipper Zero-style **NXP NQ330 (`/dev/nq-nci`) NFC Suite** with **persistent top System Status Bar NFC icon (`ic_stat_nfc`)** + **headless background Bluetooth RFCOMM control (`NfcBtService`)** even when the phone NFC app is closed, minimal `"Scanning..."` UI until tag capture, **NTAG213/215/216 full memory dump**, **EMV PPSE applet identification**, **Reader Sniffer (`Detect Reader`)**, **Gen2/Magic UID Cloning**, **Raw APDU Console**, Flipper `.nfc` + `.json` file export, and a **Bluetooth RFCOMM SPP Companion (`F50YNfcCompanion.apk`)** with **automatic Bluetooth reconnect** and **live F50Y battery telemetry (`BAT|<pct>|<chg>`)** so modern Android phones (tested live on Poco F5) always stay linked, monitor F50Y battery charge %, remotely control the F50Y's NFC hardware, and save `.nfc` dumps locally (`Downloads/F50Y_NFC/`).
  - `F50YCloud.apk` (`com.f50y.cloud` + `tools/f50y_cloudd.c`): **Self-Hosted Cloud Phone (`:8080`)** running directly on the F50Y over Wi-Fi (zero PC/USB needed) — open in any phone browser for fullscreen touch mirror + native phone soft keyboard + dynamic CPU display sizing (`360x480`, `480x640`, `300x640`) that resets to `240x320` on Stop.
  - `ConvxMusic.apk` (`com.convx.music` v2.1): Lightweight YouTube Music streamer & offline MP3 player (`160k AAC` background playback with loopback proxy), featuring clean Queue/Up-Next info (no lyrics clutter), **unlimited Radio Up-Next auto-loading (`youtubei/v1/next`) & infinite Search/Home pagination**, and an auto-focused **`2.Search`** tab (press **OK** to search or **Down** for Quick Picks, plus quick **Search** header button).
  - `F50YKeyIME.apk` (`com.f50y.ime` v2): Multi-tap `abc` / `ABC` / `123` hardware keypad IME.
- **Bundled / Optional Apps:**
  - **Camera & Gallery:** CM13 `Snap` (`org.cyanogenmod.snap`) + `Gallery2`
  - **Browser & App Store:** Open-source `Lightning Browser` (`acr.browser.lightning`) + `Aurora Store` (`com.aurora.store`, Android 6.0+ Play Store client) fetched via `--fetch-apps`
  - **Music Player (`Convx` by [cosmictaserdev-creator/Convx](https://github.com/cosmictaserdev-creator/Convx)):** Modified lightweight YouTube Music & offline MP3 player (`com.convx.music` / `ConvxMusic.apk`) adapted for QVGA non-touch keypad navigation (`160k AAC` streaming proxy, Queue/Up-Next view, quick search bar).
- **Performance, Timezone & Wireless ADB:** Sets `dalvik.vm.dex2oat-filter=interpret-only` for fast APK installs on `405 MB` RAM, auto-loads `wlan.ko` after `wcnss` firmware boot, configures `auto_time` + `Asia/Kolkata` timezone, and starts root `adbd` over USB & TCP `:5555`.

---

## Repository Layout

| Path | Purpose |
|---|---|
| `tools/f50y_android_port.py` | End-to-end Android 6.0.1 (`CM13`) ROM builder (`--fetch-apps`, `--build-only`, `--pack-on-phone`, `--flash`) |
| `tools/f50y_android_apps.py` & `tools/f50y_panel_app.py` | Compiles `F50YLauncher.apk` (Home, `PanelActivity` Quick/Notices, `F50YNotifService`, `MenuActivity`, `RecentsActivity`, `DialpadActivity`) and `F50YKeyIME.apk` |
| `tools/f50y_convx_app.py` | Compiles `ConvxMusic.apk` (F50Y QVGA port inspired by [cosmictaserdev-creator/Convx](https://github.com/cosmictaserdev-creator/Convx)) |
| `tools/f50y_youtube_app.py` | Compiles `YouTube.apk` (native H.264/AAC YouTube client with 144p–720p quality picker, Landscape Fullscreen, T9 Search & D-pad controls) |
| `tools/f50y_nfc_app.py`, `tools/f50y_nfc_companion.py`, & `tools/f50y_nfcd.c` | Builds F50Y Flipper (`F50YNfc.apk` w/ Bluetooth SPP bridge), Android Companion (`F50YNfcCompanion.apk`), & NXP NQ330 HAL engine (`f50y_nfcd`) |
| `tools/f50y_cloud_app.py` & `tools/f50y_cloudd.c` | Builds `F50YCloud.apk` & self-hosted Wi-Fi HTTP/JPEG/`uinput` Cloud Cast daemon (`f50y_cloudd` @ `:8080`) |
| `tools/f50y_keyd.c` | Native ARMv7 `evdev`/`uinput` daemon for smart Red key, Soft-R Recents, Soft-L StatusBar, and `#` Mouse Mode |
| `tools/f50y_sfhook.c` | PIC Thumb-2 SurfaceFlinger hook enabling `RGBA_8888` VirtualDisplay (`scrcpy` / `screenrecord`) alongside RGB565 LCD |
| `tools/f50y_vinput.c` | Native ARMv7 `uinput` pointer/touch/key bridge for F50Y Web Cast |
| `tools/f50y_edl.py` | Pure-Python Sahara + Firehose EDL 9008 GPT inspector, partition dumper, and SHA-256 verified flasher |
| `tools/f50y_boot_builder.py` | Pure-Python `boot.img` + `070701` CPIO unpack/patch/repack (`fstab`, SELinux permissive, root `adbd`) |
| `tools/f50y_ext4.py` | Pure-Python read-only EXT4 image inspector/extractor |
| `tools/f50y_web.py` & `tools/f50y_gui.py` | Live USB `9008`/`900E`/`ADB` web monitor (`127.0.0.1:8765/edl`) with auto-resume flashing |
| `tools/f50y_cast.py` | Low-latency browser screen cast (`127.0.0.1:8765/`) with touch, virtual keypad & joystick mouse |
| `tools/f50y_rom_builder.py` & `tools/f50y_droidos_builder.py` | Legacy KaiOS / `F50Y DroidOS 1.0` + Alpine Linux `3.20` builders |
| `tools/f50y_diag.py` | Pure-Python Qualcomm Diag (`05C6:901D`) NV reader & EFS sync helper |

---

## Quick Start (Build & Flash Android 6.0.1 ROM)

> **Prerequisites:** Place your own F50Y backups (`boot.img`, `system.img`) in `backup/`, compatible MSM8909 Firehose programmer `.bin` in `firmware/`, and donor `armeabi-v7a` CM13 `boot.img` + `jalebi_system.img` in `custom/donors/jalebi_unpacked/`. Always back up `modemst1`, `modemst2`, `fsg`, `persist`, and `aboot` first.

1. **Back up stock partitions in EDL `9008`:**
   ```bash
   python tools/f50y_edl.py --wait 60 dump CORE
   ```
2. **Fetch open-source Browser & Store APKs and build `boot_android.img` + `android_system.tar`:**
   ```bash
   python tools/f50y_android_port.py --fetch-apps --build-only
   ```
3. **Pack Linux-verified ext4 `system_android.img` (using F50Y Alpine loop mount) and flash over EDL `9008`:**
   ```bash
   python tools/f50y_android_port.py --pack-on-phone --flash
   ```
4. **Launch F50Y Web Monitor & Live Screen Cast (`http://127.0.0.1:8765/`):**
   ```bash
   python tools/f50y_web.py
   ```

---

## Key Hardware & Reverse-Engineering Notes

- **Fastboot Lockdown (`aboot`):** JioPhone `aboot` exposes only `getvar:` and `download:` — `flash` and `boot` return `unknown command`. **Qualcomm EDL `9008`** is required for partition flashing (`is_unlocked=1` in `devinfo` lets modified `boot.img` boot cleanly).
- **EDL Firehose ZLP Rule (`qcser.sys`):** When `<configure ... ZlpAwareHost="1" />` is active on Windows, each `256 KB` `<program>` chunk must be transmitted in one contiguous `ser.write()` to prevent flash corruption around `0x4000`.
- **`adbd` Root & Auth:** Stock `/sbin/adbd` drops privileges at `VA 0x08dda` and enforces challenge auth; patched `adbd` preserves `uid=0(root)` over USB and TCP `:5555`.

## Credits & Attributions

- **Convx Music (`tools/f50y_convx_app.py` / `ConvxMusic.apk`):** Based on and adapted from the open-source **[Convx](https://github.com/cosmictaserdev-creator/Convx)** music project by `@cosmictaserdev-creator`, re-engineered in pure Java (`API 23`, D-pad + T9 keypad optimized) for the `240x320` F50Y screen and lightweight devices.
- **Lightning Browser & Aurora Store:** F-Droid open-source APKs ([acr.browser.lightning](https://f-droid.org/packages/acr.browser.lightning/), [com.aurora.store](https://f-droid.org/packages/com.aurora.store/)).
- **CyanogenMod 13 (`cm-13.0`):** Base Android 6.0.1 runtime, frameworks, `Snap` camera, and `Gallery2`.

## Disclaimer

For educational and device-ownership research on your own hardware. Keep clean backups of `modemst1`, `modemst2`, `fsg`, `persist`, and `aboot`, and never flash unverified images over critical partitions.
