#!/usr/bin/env python3
"""
F50Y Unlocked Pro custom ROM overlay builder.
Generates verified KaiOS 2.5 modifications from clean stock dumps into:
  <repo>/custom/overlay_system/
Includes:
  - Developer mode, unsigned/certified app sideloading & WebIDE unlock
  - Wi-Fi Hotspot & USB Tethering unlock
  - Native on-device F50Y Unlocker & App Installer (installs .zip & OmniSD apps without PC)
  - Dual-SIM UI unlock & NCK SIM-unlock dialog helper (honest modem SFS disclosure)
  - Jio telemetry/bloat removal + clean dark-cyan theme & custom wallpaper
"""

import base64
import hashlib
import io
import json
import os
import re
import shutil
import struct
import zipfile
import zlib

from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STOCK_INSPECT = os.path.join(ROOT_DIR, "custom", "stock_system_inspect")
OVERLAY_DIR = os.path.join(ROOT_DIR, "custom", "overlay_system")

JIO_BLOAT_APPS = [
    "diagnostics.jio.com",
    "jioads.jio.com",
    "jiocinema.jio.com",
    "jiods.jio.com",
    "jiogames.jio.com",
    "jiohelpline.jio.com",
    "jiomessages.rjil.com",
    "jiomessaging.jio.com",
    "jiomusic.jio.com",
    "jiopay.jio.com",
    "jioservice.jio.com",
    "jiotv.jio.com",
    "jiovideocall.jio.com",
    "jioxpressnews.jio.com",
    "myjio.jio.com",
]


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def make_custom_wallpaper_bytes() -> tuple[bytes, bytes]:
    """Generate sleek dark-tech 240x320 wallpaper as both JPEG (for theme) and PNG (for settings data-URI)."""
    w, h = 240, 320
    img = Image.new("RGB", (w, h), (7, 15, 28))
    px = img.load()
    for y in range(h):
        for x in range(w):
            t = y / (h - 1)
            gx = abs(x - w * 0.5) / (w * 0.5)
            r = int(8 + 10 * (1 - t) + 12 * (1 - gx) * (1 - abs(t - 0.45)))
            g = int(16 + 44 * (1 - abs(t - 0.45)) + 16 * (1 - gx))
            b = int(34 + 68 * (1 - abs(t - 0.42)) + 26 * (1 - gx))
            px[x, y] = (min(255, r), min(255, g), min(255, b))

    draw = ImageDraw.Draw(img)
    # Subtle geometric circuit grid
    for gx in range(0, w, 24):
        draw.line([(gx, 0), (gx, h)], fill=(18, 42, 68), width=1)
    for gy in range(0, h, 24):
        draw.line([(0, gy), (w, gy)], fill=(18, 42, 68), width=1)

    # Diagonal cyan/teal accent rings
    draw.ellipse([36, 68, 204, 236], outline=(0, 196, 224), width=2)
    draw.ellipse([54, 86, 186, 218], outline=(24, 128, 180), width=1)
    draw.line([(0, 260), (240, 60)], fill=(0, 150, 190), width=1)
    draw.line([(0, 275), (240, 75)], fill=(14, 90, 140), width=1)

    font = ImageFont.load_default()
    draw.text((66, 140), "F50Y PRO", fill=(210, 245, 255), font=font)
    draw.text((62, 156), "UNLOCKED 2.5", fill=(0, 212, 235), font=font)

    jpg_buf = io.BytesIO()
    img.save(jpg_buf, format="JPEG", quality=92)
    png_buf = io.BytesIO()
    img.save(png_buf, format="PNG", optimize=True)
    return jpg_buf.getvalue(), png_buf.getvalue()


def build_dev_pref() -> str:
    return (
        'pref("dom.fmradio.antenna.internal", true);\n'
        'pref("general.useragent.use_device", true);\n'
        'pref("general.useragent.device_string", "LYF/F50Y/LYF-F50Y-001-03-28-280322;Android");\n'
        'pref("device.capability.vilte", true);\n'
        'pref("device.capability.vowifi", true);\n'
        'pref("app.kaiapi.version", "2.0");\n'
        'pref("device.storage.size", 4096);\n'
        'pref("qualcomm.location.gtp.optin", true);\n'
        'pref("apps.disable_boot_verify", true);\n'
        'pref("devtools.debugger.forbid-certified-apps", false);\n'
        'pref("devtools.debugger.prompt-connection", false);\n'
        'pref("devtools.apps.forbidden-permissions", "");\n'
        'pref("dom.apps.developer_mode", true);\n'
        'pref("dom.apps.allow_unsigned_langpacks", true);\n'
        'pref("network.disable.ipc.security", true);\n'
        'pref("dom.webcomponents.enabled", true);\n'
        'pref("b2g.adb.timeout-hours", 0);\n'
        'pref("b2g.version", "2.5-F50Y-PRO");\n'
    )


def build_settings_json(png_bytes: bytes) -> bytes:
    src = os.path.join(STOCK_INSPECT, "settings.json")
    sj = json.load(open(src, "r", encoding="utf-8"))
    wall_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    updates = {
        "tethering.support": True,
        "dm.tethering.wifi.settings.ui": "show",
        "dm.tethering.usb.settings.ui": "show",
        "tethering.dun.required": False,
        "tethering.wifi.ssid": "F50Y Hotspot",
        "developer.menu.enabled": True,
        "debugger.remote-mode": "adb-devtools",
        "devtools.remote.wifi.visible": True,
        "devtools.remote.wifi.enabled": False,
        "devtools.unrestricted": True,
        "volte_vowifi_settings.show": True,
        "jio.phone.monitor.enabled": False,
        "deviceinfo.os": "F50Y Unlocked Pro 2.5",
        "wallpaper.image": wall_uri,
    }
    sj.update(updates)
    return json.dumps(sj, ensure_ascii=False, indent=2).encode("utf-8")


def patch_omni_ja(png_bytes: bytes) -> bytes:
    """Repack omni.ja with clean patches to settings.js, adb.js and greprefs.js, preserving compression."""
    src_omni = os.path.join(STOCK_INSPECT, "b2g", "omni.ja")
    raw = open(src_omni, "rb").read()
    pos = 4
    entries = []
    while pos < len(raw) and raw[pos : pos + 4] == b"PK\x01\x02":
        (
            _,
            _,
            _,
            _,
            comp,
            _,
            _,
            _,
            csz,
            _,
            nlen,
            elen,
            clen,
            _,
            _,
            _,
            lhoff,
        ) = struct.unpack_from("<4sHHHHHHIIIHHHHHII", raw, pos)
        name = raw[pos + 46 : pos + 46 + nlen].decode("utf-8", "replace")
        pos += 46 + nlen + elen + clen
        lnlen, lelen = struct.unpack_from("<HH", raw, lhoff + 26)
        data_off = lhoff + 30 + lnlen + lelen
        cdata = raw[data_off : data_off + csz]
        udata = zlib.decompress(cdata, -zlib.MAX_WBITS) if comp == 8 else cdata
        entries.append([name, comp, udata])

    wall_uri = "data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii")
    patched = {"greprefs": False, "adb": False, "settings_ver": False, "settings_user": False, "settings_os": False}

    # Prebuilt clean JS hook injected into chrome/chrome/content/settings.js (Chrome parent process)
    local_zip_installer_js = r"""
;(function initF50YLocalInstaller() {
  try {
    let _m = {};
    Components.utils.import("resource://gre/modules/Webapps.jsm", _m);
    Components.utils.import("resource://gre/modules/FileUtils.jsm", _m);
    Components.utils.import("resource://gre/modules/MessageBroadcaster.jsm", _m);
    Components.utils.import("resource://gre/modules/NetUtil.jsm", _m);
    Components.utils.import("resource://gre/modules/osfile.jsm", _m);
    function setStatus(msg) {
      try { navigator.mozSettings.createLock().set({"f50y.install.status": msg}); } catch (e) {}
    }
    function findExistingFile(pathStr) {
      let candidates = [pathStr];
      if (!pathStr.startsWith("/")) {
        candidates.push("/sdcard/" + pathStr, "/storage/sdcard/" + pathStr, "/mnt/media_rw/sdcard/" + pathStr);
      }
      for (let p of candidates) {
        try {
          let f = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
          f.initWithPath(p);
          if (f.exists() && f.isFile()) return f;
        } catch (e) {}
      }
      return null;
    }
    SettingsListener.observe("f50y.install.zip", "", function(zipPath) {
      if (!zipPath || typeof zipPath !== "string") return;
      try {
        navigator.mozSettings.createLock().set({"f50y.install.zip": ""});
      } catch (e) {}
      try {
        let srcFile = findExistingFile(zipPath.trim());
        if (!srcFile) { setStatus("ERR: File not found: " + zipPath); return; }
        let reg = _m.DOMApplicationRegistry;
        let tmpDir = _m.FileUtils.getDir("TmpD", ["f50y_inst_" + Date.now()], true, true);
        let workZip = srcFile.clone();
        workZip.copyTo(tmpDir, "pkg.zip");
        let pkgFile = tmpDir.clone(); pkgFile.append("pkg.zip");
        let zr = Cc["@mozilla.org/libjar/zip-reader;1"].createInstance(Ci.nsIZipReader);
        zr.open(pkgFile);
        // Handle OmniSD wrapper zips that wrap inner application.zip + metadata.json
        let finalZip = pkgFile;
        let meta = null;
        if (!zr.hasEntry("manifest.webapp") && !zr.hasEntry("manifest.json") && zr.hasEntry("application.zip")) {
          if (zr.hasEntry("metadata.json")) {
            let ms = zr.getInputStream("metadata.json");
            let cv = Cc["@mozilla.org/intl/scriptableunicodeconverter"].createInstance(Ci.nsIScriptableUnicodeConverter);
            cv.charset = "UTF-8";
            meta = JSON.parse(cv.ConvertToUnicode(_m.NetUtil.readInputStreamToString(ms, ms.available()) || "{}"));
            ms.close();
          }
          let innerFile = tmpDir.clone(); innerFile.append("application.zip");
          zr.extract("application.zip", innerFile);
          zr.close();
          finalZip = innerFile;
          zr = Cc["@mozilla.org/libjar/zip-reader;1"].createInstance(Ci.nsIZipReader);
          zr.open(finalZip);
        }
        let manEntry = zr.hasEntry("manifest.webapp") ? "manifest.webapp" : (zr.hasEntry("manifest.json") ? "manifest.json" : null);
        if (!manEntry) { zr.close(); tmpDir.remove(true); setStatus("ERR: No manifest.webapp in zip"); return; }
        let is = zr.getInputStream(manEntry);
        let conv = Cc["@mozilla.org/intl/scriptableunicodeconverter"].createInstance(Ci.nsIScriptableUnicodeConverter);
        conv.charset = "UTF-8";
        let manifest = JSON.parse(conv.ConvertToUnicode(_m.NetUtil.readInputStreamToString(is, is.available()) || "{}"));
        is.close();
        zr.close();
        let appType = manifest.type === "certified" ? Ci.nsIPrincipal.APP_STATUS_CERTIFIED
                    : (manifest.type === "privileged" ? Ci.nsIPrincipal.APP_STATUS_PRIVILEGED : Ci.nsIPrincipal.APP_STATUS_INSTALLED);
        let id = reg.makeAppId();
        let origin = "app://" + id;
        if (meta && meta.origin) { origin = meta.origin; id = origin.replace(/^app:\/\//, "").split("/")[0]; }
        else if (manifest.origin) { origin = manifest.origin; id = origin.replace(/^app:\/\//, "").split("/")[0]; }
        let installDir = reg._getAppDir(id);
        finalZip.moveTo(installDir, "application.zip");
        let manOut = _m.OS.Path.join(installDir.path, "manifest.webapp");
        reg._writeFile(manOut, JSON.stringify(manifest)).then(function() {
          let aApp = {
            origin: origin,
            installOrigin: (meta && meta.installOrigin) ? meta.installOrigin : origin,
            manifestURL: origin + "/manifest.webapp",
            appStatus: appType,
            receipts: [],
            installTime: Date.now(),
            installState: "installed",
            removable: true,
            id: id,
            basePath: reg.getWebAppsBasePath(),
            localId: (id in reg.webapps) ? reg.webapps[id].localId : reg._nextLocalId(),
            sideloaded: true,
            enabled: true,
            blockedStatus: Ci.nsIBlocklistService.STATE_NOT_BLOCKED,
            kind: reg.kPackaged
          };
          if (id in reg._manifestCache) delete reg._manifestCache[id];
          reg.webapps[id] = aApp;
          reg.updatePermissionsForApp(id);
          reg._readManifests([{id: id}]).then(function(res) {
            let man = res[0].manifest;
            aApp.name = man.name;
            aApp.csp = man.csp || "";
            aApp.role = man.role || "";
            reg.updateAppHandlers(null, man, aApp);
            reg._saveApps().then(function() {
              _m.MessageBroadcaster.broadcastMessage("Webapps:UpdateState", {app: aApp, manifest: man, id: aApp.id});
              _m.MessageBroadcaster.broadcastMessage("Webapps:AddApp", {id: id, app: aApp});
              Services.obs.notifyObservers(null, "webapps-installed", JSON.stringify({manifestURL: aApp.manifestURL}));
              setStatus("OK: Installed " + (man.name || id));
              try { tmpDir.remove(true); } catch (e) {}
            });
          });
        });
      } catch (ex) {
        setStatus("ERR: " + ex);
      }
    });
  } catch (e) {}
})();
""".strip()

    for idx, (name, comp, udata) in enumerate(entries):
        if name == "greprefs.js":
            s = udata.decode("utf-8", "replace")
            s = s.replace('pref("devtools.debugger.forbid-certified-apps",true);', 'pref("devtools.debugger.forbid-certified-apps",false);')
            s = s.replace('pref("devtools.debugger.prompt-connection",true);', 'pref("devtools.debugger.prompt-connection",false);')
            entries[idx][2] = s.encode("utf-8")
            patched["greprefs"] = True
        elif name == "chrome/chrome/content/devtools/adb.js":
            s = udata.decode("utf-8", "replace")
            s = s.replace("disableAdbTimeoutHours:12", "disableAdbTimeoutHours:0")
            s = s.replace(
                "let enableAdb=this.remoteDebuggerEnabled&&(!(this.lockEnabled&&this.locked)||usbFuncActive);",
                "let enableAdb=this.remoteDebuggerEnabled;",
            )
            s = s.replace('newConfig="none";', 'newConfig="mtp";')
            entries[idx][2] = s.encode("utf-8")
            patched["adb"] = True
        elif name == "chrome/chrome/content/settings.js":
            s = udata.decode("utf-8", "replace")
            old_ver = 'let saved_ver="10";'
            if old_ver in s:
                s = s.replace(old_ver, 'let saved_ver="12";', 1)
                patched["settings_ver"] = True
            old_user_blk = 'if(build_type==="user"){let setting={"debugger.remote-mode":"disabled","debug.console.enabled":false,"developer.menu.enabled":false};lock.set(setting);}'
            if old_user_blk in s:
                unlock_stmt = (
                    'lock.set({'
                    '"tethering.support":true,'
                    '"dm.tethering.wifi.settings.ui":"show",'
                    '"dm.tethering.usb.settings.ui":"show",'
                    '"tethering.dun.required":false,'
                    '"tethering.wifi.ssid":"F50Y Hotspot",'
                    '"developer.menu.enabled":true,'
                    '"debugger.remote-mode":"adb-devtools",'
                    '"devtools.remote.wifi.visible":true,'
                    '"devtools.unrestricted":true,'
                    '"volte_vowifi_settings.show":true,'
                    '"jio.phone.monitor.enabled":false'
                    '});'
                )
                s = s.replace(old_user_blk, unlock_stmt, 1)
                # Strip the else lockdown overwrite on tethering
                s = s.replace('"tethering.wifi.enabled":false,"tethering.usb.enabled":false,"dm.tethering.usb.settings.ui":\'hide\',"dm.tethering.wifi.settings.ui":\'hide\',', '')
                # Also inject one-time upgrade apply when ver!="11" before setting saved_ver="11"
                hook_tgt = 'Services.prefs.setCharPref("device.settings.version",saved_ver);'
                upgrade_unlock = (
                    'lock.set({'
                    '"tethering.support":true,'
                    '"dm.tethering.wifi.settings.ui":"show",'
                    '"dm.tethering.usb.settings.ui":"show",'
                    '"tethering.dun.required":false,'
                    '"tethering.wifi.ssid":"F50Y Hotspot",'
                    '"developer.menu.enabled":true,'
                    '"debugger.remote-mode":"adb-devtools",'
                    '"devtools.remote.wifi.visible":true,'
                    '"devtools.unrestricted":true,'
                    '"volte_vowifi_settings.show":true,'
                    '"jio.phone.monitor.enabled":false,'
                    f'"wallpaper.image":"{wall_uri}"'
                    '});'
                    + hook_tgt
                )
                s = s.replace(hook_tgt, upgrade_unlock, 1)
                patched["settings_user"] = True
            old_os = "let software=os_name+' '+os_version;"
            if old_os in s:
                s = s.replace(old_os, "let software='F50Y Unlocked Pro '+os_version;", 1)
                s = s.replace("'deviceinfo.os':os_version,", "'deviceinfo.os':'F50Y Unlocked Pro '+os_version,", 1)
                patched["settings_os"] = True
            s = s + "\n" + local_zip_installer_js + "\n"
            entries[idx][2] = s.encode("utf-8")

    if not all(patched.values()):
        raise RuntimeError(f"Incomplete omni.ja patches: {patched}")

    out_buf = io.BytesIO()
    with zipfile.ZipFile(out_buf, "w") as zout:
        for name, comp, udata in entries:
            zi = zipfile.ZipInfo(name, date_time=(2022, 3, 28, 18, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED if comp == 8 else zipfile.ZIP_STORED
            zout.writestr(zi, udata)
    res = out_buf.getvalue()
    # Self-verify ZIP integrity of built omni.ja
    with zipfile.ZipFile(io.BytesIO(res), "r") as chk:
        bad = chk.testzip()
        if bad is not None:
            raise AssertionError(f"Corrupt entry in built omni.ja: {bad}")
        assert len(chk.namelist()) == len(entries)
    return res


def patch_zip_file(src_zip_path: str, mutator) -> bytes:
    z_in = zipfile.ZipFile(src_zip_path, "r")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z_out:
        for info in z_in.infolist():
            data = z_in.read(info.filename)
            res = mutator(info.filename, data)
            if res is None:
                continue
            new_info = zipfile.ZipInfo(info.filename, date_time=(2022, 3, 28, 18, 0, 0))
            new_info.compress_type = info.compress_type
            z_out.writestr(new_info, res)
    z_in.close()
    out = buf.getvalue()
    with zipfile.ZipFile(io.BytesIO(out), "r") as chk:
        assert chk.testzip() is None
    return out


def patch_settings_app() -> bytes:
    src = os.path.join(STOCK_INSPECT, "b2g", "webapps", "settings.gaiamobile.org", "application.zip")
    done = False

    def mut(name: str, data: bytes) -> bytes:
        nonlocal done
        if name == "js/panels/simcard_manager/panel.js":
            s = data.decode("utf-8")
            old = "if (this._sim2IsJioCard()) {\n          this._disableAllItem(true);\n        } else {"
            if old in s:
                s = s.replace(old, "if (false) {\n          this._disableAllItem(true);\n        } else {")
                done = True
            return s.encode("utf-8")
        return data

    out = patch_zip_file(src, mut)
    assert done, "Failed to patch simcard_manager/panel.js"
    return out


def patch_system_app() -> bytes:
    src = os.path.join(STOCK_INSPECT, "b2g", "webapps", "system.gaiamobile.org", "application.zip")
    done = False

    def mut(name: str, data: bytes) -> bytes:
        nonlocal done
        if name == "js/sim_lock_manager.js":
            s = data.decode("utf-8")
            old = "if (cardIndex === 1 && SIMSlotManager.getSlots()[0].isAbsent()) {"
            if old in s:
                s = s.replace(old, "if (false && cardIndex === 1 && SIMSlotManager.getSlots()[0].isAbsent()) {")
                done = True
            return s.encode("utf-8")
        return data

    out = patch_zip_file(src, mut)
    assert done, "Failed to patch sim_lock_manager.js"
    return out


def patch_default_theme(jpg_bytes: bytes) -> bytes:
    src = os.path.join(STOCK_INSPECT, "b2g", "webapps", "default_theme.gaiamobile.org", "application.zip")
    done = {"css": False, "wall": False}

    def mut(name: str, data: bytes) -> bytes:
        if name == "wallpapers/Illus_Flow2_Orange.jpg":
            done["wall"] = True
            return jpg_bytes
        if name == "shared/elements/gaia-theme/gaia-theme.css":
            s = data.decode("utf-8")
            old = (
                ".theme-system,\n.theme-launcher {\n\n  /** Brand Color\n   ---------------------------------------------------------*/\n\n"
                "  --highlight-color: var(--color-purple);\n  --highlight-color-pressed: var(--color-purple-pressed);\n\n"
                "  /** Header\n   ---------------------------------------------------------*/\n\n"
                "  --header-background: var(--header-purple-background);"
            )
            new = (
                ".theme-system,\n.theme-launcher {\n\n  /** Brand Color\n   ---------------------------------------------------------*/\n\n"
                "  --highlight-color: var(--color-cyan);\n  --highlight-color-pressed: var(--color-cyan-pressed);\n\n"
                "  /** Header\n   ---------------------------------------------------------*/\n\n"
                "  --header-background: var(--header-cyan-background);"
            )
            assert old in s, "Expected .theme-launcher CSS block not found"
            done["css"] = True
            return s.replace(old, new, 1).encode("utf-8")
        return data

    out = patch_zip_file(src, mut)
    assert all(done.values()), f"default_theme patch incomplete: {done}"
    return out


def make_f50y_unlocker_app() -> tuple[bytes, bytes]:
    """Create built-in certified KaiOS 2.5 D-pad app: F50Y Unlocker (Installer + Hotspot + NCK + Tools)."""
    manifest = {
        "name": "F50Y Unlocker",
        "description": "App Installer, Hotspot, ADB, NCK SIM Unlock & System Toolkit",
        "launch_path": "/index.html",
        "type": "certified",
        "version": "1.0.0",
        "developer": {"name": "F50Y Custom"},
        "default_locale": "en-US",
        "icons": {"56": "/icon56.png", "112": "/icon112.png"},
        "permissions": {
            "settings": {"access": "readwrite"},
            "webapps-manage": {},
            "device-storage:sdcard": {"access": "readwrite"},
            "mobileconnection": {},
            "wifi-manage": {},
            "power": {},
        },
        "orientation": "default",
    }
    manifest_bytes = json.dumps(manifest, indent=2).encode("utf-8")

    # Crisp 56x56 & 112x112 cyan/dark shield app icon
    icons = {}
    for sz in (56, 112):
        im = Image.new("RGBA", (sz, sz), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        m = sz // 14
        d.rounded_rectangle([m, m, sz - m - 1, sz - m - 1], radius=sz // 4, fill=(8, 34, 58, 255), outline=(0, 210, 235, 255), width=max(2, sz // 28))
        d.ellipse([sz // 4, sz // 5, sz * 3 // 4, sz * 2 // 3], outline=(0, 230, 255, 255), width=max(2, sz // 22))
        d.rectangle([sz * 3 // 8, sz // 2, sz * 5 // 8, sz * 4 // 5], fill=(0, 210, 235, 255))
        b = io.BytesIO()
        im.save(b, format="PNG")
        icons[f"icon{sz}.png"] = b.getvalue()

    index_html = """<!DOCTYPE html>
<html lang="en-US">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, user-scalable=no, initial-scale=1">
<title>F50Y Unlocker</title>
<style>
  * { box-sizing: border-box; margin: 0; padding: 0; font-family: "Open Sans", sans-serif; }
  html, body { width: 100%; height: 100%; background: #09131f; color: #e8f6ff; overflow: hidden; }
  .hdr { height: 30px; background: linear-gradient(90deg, #045463, #0b2d4d); color: #fff; font-weight: 700; font-size: 13px; display: flex; align-items: center; justify-content: space-between; padding: 0 8px; border-bottom: 1px solid #0da1e1; }
  .badge { font-size: 10px; background: #00b8d4; color: #05131f; padding: 1px 5px; border-radius: 3px; font-weight: 700; }
  .tabs { display: flex; height: 24px; background: #0f2033; border-bottom: 1px solid #1b3856; font-size: 11px; }
  .tab { flex: 1; display: flex; align-items: center; justify-content: center; color: #8cb2cf; }
  .tab.active { background: #133958; color: #00e5ff; font-weight: 700; border-bottom: 2px solid #00e5ff; }
  .main { height: calc(100% - 82px); overflow-y: auto; padding: 6px; }
  .item { background: #102438; border: 1px solid #1d3c5c; border-radius: 5px; padding: 7px 8px; margin-bottom: 5px; font-size: 12px; }
  .item.focus { background: #074766; border-color: #00e5ff; outline: none; }
  .row { display: flex; justify-content: space-between; align-items: center; }
  .sub { font-size: 10px; color: #8ab4d0; margin-top: 2px; word-break: break-all; }
  .on { color: #5dff9e; font-weight: 700; }
  .off { color: #ff8e8e; font-weight: 700; }
  input { width: 100%; padding: 5px 6px; margin-top: 4px; background: #06101b; color: #fff; border: 1px solid #1c4e73; border-radius: 4px; font-size: 13px; }
  .msg { font-size: 11px; background: #0b2638; border-left: 3px solid #00e5ff; padding: 5px 6px; margin-bottom: 6px; line-height: 1.3; }
  .soft { height: 28px; background: #081523; border-top: 1px solid #1a3a57; display: flex; align-items: center; justify-content: space-between; padding: 0 8px; font-size: 11px; font-weight: 700; color: #bfe8ff; }
</style>
</head>
<body>
  <div class="hdr"><span>F50Y UNLOCKER</span><span class="badge">PRO 2.5</span></div>
  <div class="tabs">
    <div class="tab active" data-t="0">Features</div>
    <div class="tab" data-t="1">Install</div>
    <div class="tab" data-t="2">SIM/NCK</div>
    <div class="tab" data-t="3">Apps</div>
  </div>
  <div class="main" id="main"></div>
  <div class="soft"><span id="skL">Prev</span><span id="skC">SELECT</span><span id="skR">Next</span></div>
  <script src="app.js"></script>
</body>
</html>
"""

    app_js = r"""'use strict';
(function() {
  var tab = 0;
  var focusIdx = 0;
  var items = [];
  var zips = [];
  var installedApps = [];
  var statusMsg = "Ready. Use Up/Down & Enter. Left/Right switches tabs.";
  var curState = {
    "tethering.wifi.enabled": false,
    "tethering.usb.enabled": false,
    "debugger.remote-mode": "adb-devtools",
    "developer.menu.enabled": true,
    "tethering.support": true
  };

  function el(id) { return document.getElementById(id); }
  function setSetting(obj, cb) {
    if (!navigator.mozSettings) return;
    var req = navigator.mozSettings.createLock().set(obj);
    req.onsuccess = function() { if (cb) cb(true); };
    req.onerror = function() { if (cb) cb(false); };
  }
  function loadSettings() {
    if (!navigator.mozSettings) return;
    var lock = navigator.mozSettings.createLock();
    Object.keys(curState).forEach(function(k) {
      var r = lock.get(k);
      r.onsuccess = function() {
        if (typeof r.result[k] !== "undefined") { curState[k] = r.result[k]; }
        if (tab === 0) render();
      };
    });
    navigator.mozSettings.addObserver("f50y.install.status", function(evt) {
      statusMsg = evt.settingValue || statusMsg;
      render();
    });
  }

  function scanZips() {
    zips = [];
    if (!navigator.getDeviceStorages) { render(); return; }
    var storages = navigator.getDeviceStorages("sdcard");
    var pending = storages.length;
    if (!pending) { render(); return; }
    storages.forEach(function(st) {
      var cur = st.enumerate();
      cur.onsuccess = function() {
        if (this.result) {
          var f = this.result;
          if (/\.zip$/i.test(f.name)) {
            var p = f.name.startsWith("/") ? f.name : ("/sdcard/" + f.name);
            zips.push({ path: p, label: f.name.split("/").pop(), size: f.size });
          }
          this.continue();
        } else {
          if (--pending <= 0) render();
        }
      };
      cur.onerror = function() { if (--pending <= 0) render(); };
    });
  }

  function loadApps() {
    installedApps = [];
    if (!navigator.mozApps || !navigator.mozApps.mgmt) { render(); return; }
    var req = navigator.mozApps.mgmt.getAll();
    req.onsuccess = function() {
      installedApps = (req.result || []).slice().sort(function(a, b) {
        return (a.manifest.name || "").localeCompare(b.manifest.name || "");
      });
      render();
    };
  }

  function simInfoList() {
    var out = [];
    var conns = navigator.mozMobileConnections || [];
    for (var i = 0; i < conns.length; i++) {
      var c = conns[i];
      var icc = (c.iccId && navigator.mozIccManager) ? navigator.mozIccManager.getIccById(c.iccId) : null;
      var info = (icc && icc.iccInfo) ? icc.iccInfo : {};
      out.push({
        slot: i + 1,
        state: icc ? icc.cardState : "No SIM",
        op: (info.mcc || "?") + "-" + (info.mnc || "?"),
        icc: icc
      });
    }
    return out;
  }

  function render() {
    var tNodes = document.querySelectorAll(".tab");
    for (var i = 0; i < tNodes.length; i++) {
      tNodes[i].classList.toggle("active", i === tab);
    }
    var m = el("main");
    var html = '<div class="msg">' + statusMsg.replace(/</g, "&lt;") + '</div>';
    items = [];

    if (tab === 0) {
      var hs = !!curState["tethering.wifi.enabled"];
      var usb = !!curState["tethering.usb.enabled"];
      var dbg = curState["debugger.remote-mode"] || "disabled";
      html += itemHtml(0, "Wi-Fi Hotspot", hs ? "ON" : "OFF", "Share mobile data over Wi-Fi AP", hs ? "on" : "off");
      html += itemHtml(1, "USB Tethering", usb ? "ON" : "OFF", "Share data over USB RNDIS", usb ? "on" : "off");
      html += itemHtml(2, "ADB & DevTools", dbg === "adb-devtools" ? "ON" : dbg.toUpperCase(), "Toggle USB ADB + WebIDE socket", dbg === "adb-devtools" ? "on" : "off");
      html += itemHtml(3, "Force Show Unlocks", "RUN", "Re-apply Hotspot UI + Developer menu", "on");
      items = [toggleHotspot, toggleUsb, toggleAdb, forceApplyUnlocks];
      el("skC").textContent = "TOGGLE";
    } else if (tab === 1) {
      html += itemHtml(0, "Refresh Storage Scan", "SCAN", "Find .zip KaiOS/OmniSD packages on SD/Internal", "on");
      items.push(function() { statusMsg = "Scanning storage for .zip..."; scanZips(); });
      zips.forEach(function(z, idx) {
        var kb = Math.max(1, Math.round(z.size / 1024));
        html += itemHtml(idx + 1, z.label, kb + " KB", z.path, "on");
        items.push(function() {
          statusMsg = "Installing " + z.label + "...";
          render();
          setSetting({"f50y.install.zip": z.path});
        });
      });
      if (!zips.length) {
        html += '<div class="msg">Copy any KaiOS .zip app onto phone/SD card, then press Scan & Install.</div>';
      }
      el("skC").textContent = "INSTALL";
    } else if (tab === 2) {
      var sims = simInfoList();
      sims.forEach(function(s) {
        html += '<div class="item"><div class="row"><b>SIM ' + s.slot + ' (' + s.op + ')</b><span class="' + (s.state === "ready" ? "on" : "off") + '">' + s.state + '</span></div></div>';
      });
      html += '<div class="item" data-idx="0"><div class="row"><b>Enter Network Unlock (NCK)</b></div><input id="nckIn" type="tel" maxlength="16" placeholder="Type 8-16 digit NCK"><div class="sub">Hardware SIM lock lives in RSA-signed Qualcomm modem SFS. Use valid carrier NCK code to unlock permanently.</div></div>';
      html += itemHtml(1, "Submit NCK Unlock", "UNLOCK", "Send NCK to SIM1/SIM2 baseband modem", "on");
      items = [function() { var inp = el("nckIn"); if (inp) inp.focus(); }, submitNck];
      el("skC").textContent = "RUN";
    } else if (tab === 3) {
      html += itemHtml(0, "Reload App List", "REFRESH", installedApps.length + " apps detected", "on");
      items.push(loadApps);
      installedApps.forEach(function(app, idx) {
        var rem = app.removable !== false;
        html += itemHtml(idx + 1, app.manifest.name || app.origin, rem ? "REMOVE" : "SYS", app.origin, rem ? "off" : "sub");
        items.push(function() {
          if (!rem) { statusMsg = "Core system app: " + app.manifest.name; render(); return; }
          var r = navigator.mozApps.mgmt.uninstall(app);
          r.onsuccess = function() { statusMsg = "Uninstalled " + app.manifest.name; loadApps(); };
          r.onerror = function() { statusMsg = "Uninstall error"; render(); };
        });
      });
      el("skC").textContent = "ACTION";
    }

    m.innerHTML = html;
    if (focusIdx >= items.length) focusIdx = Math.max(0, items.length - 1);
    updateFocus();
  }

  function itemHtml(idx, title, val, sub, cls) {
    return '<div class="item" data-idx="' + idx + '"><div class="row"><b>' +
      String(title).replace(/</g, "&lt;") + '</b><span class="' + cls + '">' +
      String(val).replace(/</g, "&lt;") + '</span></div><div class="sub">' +
      String(sub).replace(/</g, "&lt;") + '</div></div>';
  }

  function updateFocus() {
    var nodes = document.querySelectorAll("#main [data-idx]");
    for (var i = 0; i < nodes.length; i++) {
      var active = i === focusIdx;
      nodes[i].classList.toggle("focus", active);
      if (active) nodes[i].scrollIntoView({block: "nearest"});
    }
  }

  function toggleHotspot() {
    var next = !curState["tethering.wifi.enabled"];
    curState["tethering.wifi.enabled"] = next;
    setSetting({"tethering.support": true, "tethering.dun.required": false, "tethering.wifi.enabled": next});
    statusMsg = "Wi-Fi Hotspot " + (next ? "ENABLED" : "DISABLED");
    render();
  }
  function toggleUsb() {
    var next = !curState["tethering.usb.enabled"];
    curState["tethering.usb.enabled"] = next;
    setSetting({"tethering.support": true, "tethering.usb.enabled": next});
    statusMsg = "USB Tethering " + (next ? "ENABLED" : "DISABLED");
    render();
  }
  function toggleAdb() {
    var next = curState["debugger.remote-mode"] === "adb-devtools" ? "adb-only" : "adb-devtools";
    curState["debugger.remote-mode"] = next;
    setSetting({"debugger.remote-mode": next, "developer.menu.enabled": true});
    statusMsg = "Debug mode -> " + next;
    render();
  }
  function forceApplyUnlocks() {
    setSetting({
      "tethering.support": true,
      "dm.tethering.wifi.settings.ui": "show",
      "dm.tethering.usb.settings.ui": "show",
      "tethering.dun.required": false,
      "developer.menu.enabled": true,
      "debugger.remote-mode": "adb-devtools",
      "devtools.remote.wifi.visible": true,
      "devtools.unrestricted": true,
      "volte_vowifi_settings.show": true
    });
    statusMsg = "All software unlocks refreshed!";
    render();
  }
  function submitNck() {
    var inp = el("nckIn");
    var code = inp ? inp.value.trim() : "";
    if (!code) { statusMsg = "Enter NCK digits first."; render(); return; }
    var sims = simInfoList().filter(function(s) { return s.icc && /Locked/i.test(s.state || ""); });
    if (!sims.length) {
      var first = simInfoList().filter(function(s) { return s.icc; })[0];
      if (!first) { statusMsg = "No SIM card inserted."; render(); return; }
      sims = [first];
    }
    sims[0].icc.unlockCardLock({ lockType: "nck", pin: code }).then(
      function() { statusMsg = "NCK ACCEPTED! SIM unlocked!"; render(); },
      function(err) { statusMsg = "NCK failed: " + (err.name || err); render(); }
    );
  }

  window.addEventListener("keydown", function(e) {
    if (document.activeElement && document.activeElement.id === "nckIn") {
      if (e.key === "ArrowDown") { document.activeElement.blur(); focusIdx = 1; updateFocus(); e.preventDefault(); }
      else if (e.key === "Enter") { document.activeElement.blur(); submitNck(); e.preventDefault(); }
      return;
    }
    if (e.key === "ArrowDown") {
      if (items.length) focusIdx = (focusIdx + 1) % items.length;
      updateFocus(); e.preventDefault();
    } else if (e.key === "ArrowUp") {
      if (items.length) focusIdx = (focusIdx - 1 + items.length) % items.length;
      updateFocus(); e.preventDefault();
    } else if (e.key === "ArrowRight" || e.key === "SoftRight") {
      tab = (tab + 1) % 4; focusIdx = 0;
      if (tab === 1 && !zips.length) scanZips();
      if (tab === 3 && !installedApps.length) loadApps();
      render(); e.preventDefault();
    } else if (e.key === "ArrowLeft" || e.key === "SoftLeft") {
      tab = (tab + 3) % 4; focusIdx = 0;
      if (tab === 1 && !zips.length) scanZips();
      if (tab === 3 && !installedApps.length) loadApps();
      render(); e.preventDefault();
    } else if (e.key === "Enter") {
      if (items[focusIdx]) items[focusIdx]();
      e.preventDefault();
    }
  });

  loadSettings();
  render();
})();
"""

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.webapp", manifest_bytes)
        z.writestr("index.html", index_html.encode("utf-8"))
        z.writestr("app.js", app_js.encode("utf-8"))
        for k, v in icons.items():
            z.writestr(k, v)
    pkg_bytes = buf.getvalue()
    return manifest_bytes, pkg_bytes


def build_webapps_json(unlocker_man: bytes, unlocker_pkg: bytes) -> tuple[bytes, dict]:
    wj = json.load(open(os.path.join(STOCK_INSPECT, "webapps.json"), "r", encoding="utf-8"))
    for k in JIO_BLOAT_APPS:
        wj.pop(k, None)

    for opt in ("youtube.com", "m.facebook.com", "unitconverter.gaiamobile.org", "assistant.google.com", "kaios.whatsapp.net"):
        if opt in wj:
            wj[opt]["removable"] = True

    max_id = max(int(v.get("localId", 1)) for v in wj.values())
    now_ms = 1733820000000
    unlocker_entry = {
        "origin": "app://f50y.unlocker.local",
        "installOrigin": "app://f50y.unlocker.local",
        "receipt": None,
        "installTime": now_ms,
        "updateTime": now_ms,
        "manifestURL": "app://f50y.unlocker.local/manifest.webapp",
        "removable": False,
        "localId": max_id + 1,
        "appStatus": 3,
        "manifestHash": md5_hex(unlocker_man),
        "packageHash": md5_hex(unlocker_pkg),
    }
    wj["f50y.unlocker.local"] = unlocker_entry
    return json.dumps(wj, indent=2, ensure_ascii=False).encode("utf-8"), unlocker_entry


def build_noop_salestracker() -> bytes:
    return (
        "'use strict';\n"
        "const Cu = Components.utils;\n"
        "Cu.import('resource://gre/modules/XPCOMUtils.jsm');\n"
        "function SalesTrackerService() {}\n"
        "SalesTrackerService.prototype = {\n"
        "  classID: Components.ID('{bda19fb0-0927-11e7-9598-0800200c9a66}'),\n"
        "  QueryInterface: XPCOMUtils.generateQI([Components.interfaces.nsIObserver]),\n"
        "  observe: function() {}\n"
        "};\n"
        "this.NSGetFactory = XPCOMUtils.generateNSGetFactory([SalesTrackerService]);\n"
    ).encode("utf-8")


def write_rel(rel_path: str, data: bytes) -> None:
    dst = os.path.join(OVERLAY_DIR, rel_path.replace("/", os.sep))
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    with open(dst, "wb") as f:
        f.write(data)


def main() -> None:
    if os.path.exists(OVERLAY_DIR):
        shutil.rmtree(OVERLAY_DIR)
    os.makedirs(OVERLAY_DIR, exist_ok=True)

    jpg_bytes, png_bytes = make_custom_wallpaper_bytes()
    dev_pref = build_dev_pref().encode("utf-8")
    settings_json = build_settings_json(png_bytes)
    omni_bytes = patch_omni_ja(png_bytes)
    settings_zip = patch_settings_app()
    system_zip = patch_system_app()
    theme_zip = patch_default_theme(jpg_bytes)
    unlocker_man, unlocker_zip = make_f50y_unlocker_app()
    webapps_json_bytes, unlocker_entry = build_webapps_json(unlocker_man, unlocker_zip)
    salestracker_js = build_noop_salestracker()

    # Recompute exact MD5 hashes for patched stock system apps in webapps.json
    wj = json.loads(webapps_json_bytes.decode("utf-8"))
    app_updates = [
        ("settings.gaiamobile.org", settings_zip),
        ("system.gaiamobile.org", system_zip),
        ("default_theme.gaiamobile.org", theme_zip),
    ]
    for app_id, zbytes in app_updates:
        if app_id in wj:
            wj[app_id]["packageHash"] = md5_hex(zbytes)
    webapps_json_bytes = json.dumps(wj, indent=2, ensure_ascii=False).encode("utf-8")

    write_rel("b2g/defaults/pref/dev-pref.js", dev_pref)
    write_rel("b2g/defaults/settings.json", settings_json)
    write_rel("b2g/omni.ja", omni_bytes)
    write_rel("b2g/webapps/settings.gaiamobile.org/application.zip", settings_zip)
    write_rel("b2g/webapps/system.gaiamobile.org/application.zip", system_zip)
    write_rel("b2g/webapps/default_theme.gaiamobile.org/application.zip", theme_zip)
    write_rel("b2g/webapps/f50y.unlocker.local/manifest.webapp", unlocker_man)
    write_rel("b2g/webapps/f50y.unlocker.local/application.zip", unlocker_zip)
    write_rel("b2g/webapps/webapps.json", webapps_json_bytes)
    write_rel("b2g/distribution/bundles/salestracker/SalesTrackerService.js", salestracker_js)
    write_rel("etc/f50y_unlocked", b"F50Y_UNLOCKED_PRO_2.5\n")

    meta = {
        "bloat_removed": JIO_BLOAT_APPS,
        "unlocker_entry": unlocker_entry,
        "overlay_files": 11,
    }
    with open(os.path.join(ROOT_DIR, "custom", "rom_manifest.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    print("[OK] Built complete F50Y Unlocked Pro overlay in:", OVERLAY_DIR)
    print("     omni.ja:", len(omni_bytes), "B | f50y.unlocker.local:", len(unlocker_zip), "B")
    print("     Bloat apps queued for removal:", len(JIO_BLOAT_APPS))


if __name__ == "__main__":
    main()
