#!/usr/bin/env python3
"""
F50Y DroidOS 1.0 Custom OS Builder & Live Flasher for LYF JioPhone F50Y (MSM8909).
Transforms KaiOS into an Android-inspired Material-Dark Feature-Phone OS + Native ARMv7 Alpine Linux 3.20:
  1. Custom 240x320 animated Android-emerald/cyan bootanimation.zip (/system/media/bootanimation.zip)
  2. Complete replacement OS Home Launcher, Dock, Quick Settings Shade, Dialpad & 3x3 App Drawer Grid
     (launcher.gaiamobile.org, keeping stock dial-activity.html & telephony hooks intact)
  3. Fresh DroidOS 1.0 wallpaper, default_theme update, and deviceinfo.os="F50Y DroidOS 1.0"
  4. Native ARMv7 Alpine Linux 3.20 (/data/alpine + /system/xbin/alpine) + on-device Chrome runner
  5. Preserves ALL hardware unlocks (root ADB, Hotspot, Tethering, Sideloading, 4G VoLTE, Camera, Keypad)
"""

import argparse
import base64
import hashlib
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import zipfile

from PIL import Image, ImageDraw, ImageFont

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, TOOLS_DIR)

import f50y_app_installer as ai
import f50y_rom_builder as rb

DROIDOS_OVERLAY = os.path.join(ROOT_DIR, "custom", "droidos_overlay")
STOCK_LAUNCHER_BAK = os.path.join(ROOT_DIR, "backup", "launcher_stock_application.zip")


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()


def make_droidos_wallpaper() -> tuple[bytes, bytes]:
    """Generate sleek 240x320 Android Material-Emerald/Slate wallpaper."""
    w, h = 240, 320
    img = Image.new("RGB", (w, h))
    px = img.load()
    for y in range(h):
        t = y / (h - 1)
        for x in range(w):
            gx = abs(x - w * 0.5) / (w * 0.5)
            r = int(10 + 12 * (1 - t) + 14 * (1 - gx) * math.exp(-((t - 0.35) ** 2) * 8))
            g = int(18 + 64 * math.exp(-((t - 0.38) ** 2) * 6) + 22 * (1 - gx))
            b = int(26 + 52 * math.exp(-((t - 0.42) ** 2) * 6) + 20 * (1 - gx))
            px[x, y] = (min(255, r), min(255, g), min(255, b))

    draw = ImageDraw.Draw(img)
    # Material diagonal waves & hex nodes
    for i in range(0, 360, 28):
        draw.line([(0, i), (240, i - 90)], fill=(18, 54, 48), width=1)
    cx, cy = 120, 125
    pts = []
    for k in range(6):
        ang = math.radians(60 * k - 30)
        pts.append((cx + 58 * math.cos(ang), cy + 58 * math.sin(ang)))
    draw.polygon(pts, outline=(16, 218, 146))
    pts2 = []
    for k in range(6):
        ang = math.radians(60 * k - 30)
        pts2.append((cx + 42 * math.cos(ang), cy + 42 * math.sin(ang)))
    draw.polygon(pts2, outline=(0, 200, 210))

    jpg_buf = io.BytesIO()
    img.save(jpg_buf, format="JPEG", quality=92)
    png_buf = io.BytesIO()
    img.save(png_buf, format="PNG", optimize=True)
    return jpg_buf.getvalue(), png_buf.getvalue()


def make_bootanimation_zip() -> bytes:
    """Build uncompressed ZIP_STORED Android bootanimation.zip (240x320 @ 20fps)."""
    w, h = 240, 320
    font = ImageFont.load_default()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        desc = "240 320 20\np 1 0 part0\np 0 0 part1\n"
        zf.writestr("desc.txt", desc.encode("ascii"))

        def render_frame(alpha_txt: float, angle_deg: float, ring_r: float) -> bytes:
            im = Image.new("RGB", (w, h), (7, 12, 16))
            d = ImageDraw.Draw(im)
            cx, cy = 120, 132

            # Outer subtle ring
            c_dim = (int(12 * alpha_txt), int(85 * alpha_txt), int(68 * alpha_txt))
            d.ellipse([cx - 56, cy - 56, cx + 56, cy + 56], outline=c_dim, width=2)

            # Rotating emerald hexagon
            pts = []
            for k in range(6):
                a = math.radians(angle_deg + 60 * k)
                pts.append((cx + ring_r * math.cos(a), cy + ring_r * math.sin(a)))
            c_hex = (int(24 * alpha_txt), int(230 * alpha_txt), int(152 * alpha_txt))
            d.polygon(pts, outline=c_hex)

            # Inner Droid-style core dot & visor arc
            d.arc([cx - 22, cy - 18, cx + 22, cy + 26], 180, 360, fill=(0, int(225 * alpha_txt), int(215 * alpha_txt)), width=3)
            d.ellipse([cx - 10, cy - 8, cx - 5, cy - 3], fill=c_hex)
            d.ellipse([cx + 5, cy - 8, cx + 10, cy - 3], fill=c_hex)
            d.rectangle([cx - 18, cy + 7, cx + 18, cy + 10], fill=c_hex)

            # Branding text
            c_w = (int(232 * alpha_txt), int(248 * alpha_txt), int(245 * alpha_txt))
            c_s = (int(110 * alpha_txt), int(220 * alpha_txt), int(185 * alpha_txt))
            d.text((64, 212), "F50Y DroidOS 1.0", fill=c_w, font=font)
            d.text((40, 232), "LINUX 3.10  +  ALPINE 3.20", fill=c_s, font=font)

            # Progress pill bar
            bw = 110
            bx = (w - bw) // 2
            d.rectangle([bx, 256, bx + bw, 261], outline=(24, 70, 62))
            prog_x = int((angle_deg % 360) / 360.0 * (bw - 24))
            d.rectangle([bx + 2 + prog_x, 257, bx + 24 + prog_x, 260], fill=(0, 230, 160))

            fb = io.BytesIO()
            im.save(fb, format="PNG", compress_level=6)
            return fb.getvalue()

        for i in range(20):
            t = (i + 1) / 20.0
            zf.writestr(f"part0/{i:04d}.png", render_frame(t, i * 9.0, 24.0 + 18.0 * t))
        for i in range(24):
            pulse = 42.0 + 3.0 * math.sin(i / 24.0 * 2.0 * math.pi)
            zf.writestr(f"part1/{i:04d}.png", render_frame(1.0, 180.0 + i * 15.0, pulse))

    raw = buf.getvalue()
    with zipfile.ZipFile(io.BytesIO(raw)) as chk:
        assert chk.testzip() is None
    return raw


def build_droidos_launcher_zip() -> bytes:
    """Replace stock KaiOS homescreen UI with F50Y DroidOS Android-style Home + Quick Settings + 3x3 App Drawer."""
    if not os.path.exists(STOCK_LAUNCHER_BAK):
        raise FileNotFoundError(f"Stock launcher backup not found: {STOCK_LAUNCHER_BAK}")

    index_html = r"""<!DOCTYPE html>
<html lang="en-US" dir="ltr">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=240, height=320, user-scalable=no, initial-scale=1">
  <meta name="theme-color" content="#071216">
  <title>F50Y DroidOS</title>
  <link rel="stylesheet" href="style/droidos_launcher.css">
  <script defer src="js/droidos_launcher.js"></script>
</head>
<body>
  <div id="os-root">
    <!-- Top Android Pill & Telemetry Strip -->
    <div id="top-bar">
      <span class="os-pill">DroidOS 1.0</span>
      <span id="net-chip" class="chip">LTE • ROOT</span>
      <span id="bat-chip" class="chip">--%</span>
    </div>

    <!-- HOME DESKTOP -->
    <section id="view-home" class="view active">
      <div class="hero-card">
        <div id="clock-big">12:00</div>
        <div id="date-line">Fri, Dec 11</div>
        <div class="sys-sub">ARMv7 Linux 3.10 &bull; Alpine 3.20</div>
      </div>

      <div class="hint-strip" id="home-hint">
        Dial <b>0-9</b> &bull; <b>Up</b> Quick Settings &bull; <b>Down/OK</b> Apps
      </div>

      <!-- Android 4-Icon Dock -->
      <div id="dock">
        <div class="dock-item" data-idx="0"><div class="d-ico d-green">&#9742;</div><div class="d-lbl">Phone</div></div>
        <div class="dock-item" data-idx="1"><div class="d-ico d-blue">&#9993;</div><div class="d-lbl">SMS</div></div>
        <div class="dock-item focused" data-idx="2"><div class="d-ico d-teal">&#9638;</div><div class="d-lbl">Apps</div></div>
        <div class="dock-item" data-idx="3"><div class="d-ico d-amber">&#9881;</div><div class="d-lbl">Unlocker</div></div>
      </div>
    </section>

    <!-- ANDROID 3x3 APP DRAWER -->
    <section id="view-drawer" class="view">
      <div class="drawer-hdr">
        <span id="drawer-title">All Apps</span>
        <span id="drawer-page">1/1</span>
      </div>
      <div id="app-grid"></div>
    </section>

    <!-- QUICK SETTINGS SHADE -->
    <section id="view-quick" class="view">
      <div class="drawer-hdr">
        <span>Quick Settings</span>
        <span style="color:#16da92">DroidOS</span>
      </div>
      <div id="qs-list"></div>
    </section>

    <!-- INSTANT T9 DIALER OVERLAY -->
    <section id="view-dial" class="view">
      <div class="dial-box">
        <div class="dial-hdr">Quick Dialer</div>
        <div id="dial-num"></div>
        <div class="dial-hint">Call / OK: Dial &bull; Back: Erase &bull; Right: Save</div>
      </div>
    </section>

    <!-- OPTIONS / ABOUT MODAL -->
    <section id="view-modal" class="view">
      <div class="modal-card">
        <div id="modal-title" class="modal-hdr">Options</div>
        <div id="modal-body"></div>
      </div>
    </section>

    <!-- ANDROID FEATURE-PHONE SOFTKEY BAR -->
    <div id="softkeys">
      <span id="sk-left">Quick</span>
      <span id="sk-center">APPS</span>
      <span id="sk-right">Options</span>
    </div>
  </div>
</body>
</html>
"""

    css_text = r"""* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  width: 240px; height: 320px; overflow: hidden;
  background: radial-gradient(circle at 50% 25%, #0e3836 0%, #071318 60%, #04090c 100%);
  color: #e9f5f2;
  font-family: "Open Sans", sans-serif;
  user-select: none;
}
#os-root {
  width: 240px; height: 320px;
  padding-top: 24px;
  display: flex; flex-direction: column;
  position: relative;
}
#top-bar {
  display: flex; align-items: center; justify-content: space-between;
  padding: 4px 8px 3px;
  border-bottom: 1px solid rgba(22, 218, 146, 0.22);
  background: rgba(6, 18, 22, 0.72);
}
.os-pill {
  background: linear-gradient(90deg, #0fa878, #00a3c4);
  color: #031214; font-weight: 800; font-size: 10px;
  padding: 1px 6px; border-radius: 8px; letter-spacing: 0.3px;
}
.chip { font-size: 10px; color: #9de4d0; font-weight: 600; }

.view { display: none; flex: 1; flex-direction: column; overflow: hidden; }
.view.active { display: flex; }

#view-home { justify-content: space-between; padding: 8px 8px 6px; }
.hero-card {
  background: rgba(12, 33, 38, 0.76);
  border: 1px solid rgba(22, 218, 146, 0.32);
  border-radius: 12px;
  padding: 12px 10px;
  text-align: center;
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.35);
}
#clock-big {
  font-size: 40px; font-weight: 700; line-height: 1.05;
  color: #ffffff; letter-spacing: 1px;
}
#date-line { font-size: 13px; color: #4de8b4; margin-top: 3px; font-weight: 600; }
.sys-sub { font-size: 10px; color: #90b4be; margin-top: 4px; }

.hint-strip {
  text-align: center; font-size: 10px; color: #9dc2ca;
  background: rgba(9, 25, 30, 0.72);
  border-radius: 8px; padding: 4px 6px;
}
.hint-strip b { color: #16da92; }

#dock {
  display: grid; grid-template-columns: repeat(4, 1fr); gap: 5px;
  background: rgba(8, 22, 27, 0.9);
  border: 1px solid rgba(255, 255, 255, 0.12);
  border-radius: 12px;
  padding: 6px 4px;
}
.dock-item {
  display: flex; flex-direction: column; align-items: center;
  padding: 4px 2px; border-radius: 9px; border: 1.5px solid transparent;
}
.dock-item.focused {
  background: rgba(22, 218, 146, 0.2);
  border-color: #16da92;
}
.d-ico {
  width: 28px; height: 28px; border-radius: 14px;
  display: flex; align-items: center; justify-content: center;
  font-size: 15px; font-weight: 700; color: #fff;
}
.d-green { background: #149e6b; }
.d-blue { background: #1e73be; }
.d-teal { background: #0097a7; }
.d-amber { background: #d98218; }
.d-lbl { font-size: 9px; margin-top: 2px; color: #d8eeea; white-space: nowrap; }

.drawer-hdr {
  display: flex; justify-content: space-between; align-items: center;
  padding: 4px 9px; font-size: 11px; font-weight: 700; color: #7ef0c7;
  background: rgba(7, 19, 24, 0.85);
}
#app-grid {
  flex: 1; padding: 6px 6px 4px;
  display: grid; grid-template-columns: repeat(3, 1fr); grid-template-rows: repeat(3, 1fr);
  gap: 5px;
}
.app-cell {
  background: rgba(16, 36, 42, 0.84);
  border: 1.5px solid rgba(255, 255, 255, 0.08);
  border-radius: 10px;
  display: flex; flex-direction: column; align-items: center; justify-content: center;
  padding: 4px 3px; overflow: hidden;
}
.app-cell.focused {
  background: rgba(22, 218, 146, 0.22);
  border-color: #16da92;
  box-shadow: 0 0 8px rgba(22, 218, 146, 0.45);
}
.app-icon {
  width: 34px; height: 34px; border-radius: 10px;
  object-fit: contain; background: rgba(0, 0, 0, 0.25);
}
.app-fallback {
  width: 34px; height: 34px; border-radius: 10px;
  background: linear-gradient(135deg, #0fa878, #007fa8);
  display: flex; align-items: center; justify-content: center;
  font-size: 15px; font-weight: 800; color: #fff;
}
.app-name {
  font-size: 10px; margin-top: 3px; text-align: center;
  width: 100%; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  color: #ecf7f5;
}

#qs-list, #modal-body {
  flex: 1; padding: 6px 8px; overflow-y: auto;
  display: flex; flex-direction: column; gap: 5px;
}
.qs-row, .m-row {
  display: flex; justify-content: space-between; align-items: center;
  padding: 7px 9px; border-radius: 8px;
  background: rgba(15, 36, 44, 0.9);
  border: 1.5px solid rgba(255, 255, 255, 0.09);
  font-size: 12px;
}
.qs-row.focused, .m-row.focused {
  border-color: #16da92;
  background: rgba(22, 218, 146, 0.22);
}
.qs-val { font-size: 11px; font-weight: 700; color: #16da92; }
.qs-val.off { color: #95adb3; }

#view-dial { justify-content: center; padding: 12px; background: rgba(4, 10, 14, 0.92); }
.dial-box {
  background: #0d2229; border: 1.5px solid #16da92; border-radius: 12px;
  padding: 12px; text-align: center;
}
.dial-hdr { font-size: 11px; color: #4de8b4; margin-bottom: 6px; font-weight: 700; }
#dial-num {
  font-size: 24px; font-weight: 700; color: #fff; min-height: 34px;
  word-break: break-all; letter-spacing: 1px;
  border-bottom: 1px solid rgba(22, 218, 146, 0.4); padding-bottom: 6px;
}
.dial-hint { font-size: 10px; color: #9cb9c0; margin-top: 8px; }

#view-modal { padding: 8px; background: rgba(4, 10, 14, 0.94); }
.modal-card {
  flex: 1; display: flex; flex-direction: column;
  background: #0b1c22; border: 1.5px solid #16da92; border-radius: 10px; overflow: hidden;
}
.modal-hdr {
  padding: 6px 9px; background: #102a33; font-size: 12px; font-weight: 700; color: #4de8b4;
}
.info-txt { font-size: 11px; line-height: 1.4; padding: 6px; color: #d6ebe6; white-space: pre-wrap; }

#softkeys {
  height: 26px; min-height: 26px;
  display: flex; align-items: center; justify-content: space-between;
  padding: 0 9px;
  background: #040d11;
  border-top: 1px solid rgba(22, 218, 146, 0.25);
  font-size: 11px; font-weight: 700; color: #cbe6df;
}
#sk-center { color: #16da92; font-size: 12px; }
"""

    js_text = r"""(function() {
  "use strict";
  try { window.performance.mark("navigationLoaded"); } catch (e) {}
  try { window.performance.mark("navigationInteractive"); } catch (e) {}

  var HIDDEN_ROLES = { system: 1, input: 1, theme: 1, homescreen: 1, invisible: 1 };
  var state = {
    view: "home",
    dockIdx: 2,
    apps: [],
    appIdx: 0,
    qsIdx: 0,
    modalIdx: 0,
    modalMode: "options",
    dialNum: "",
    settings: {},
    flashOn: false,
    flashlight: null
  };

  function el(id) { return document.getElementById(id); }

  function updateClock() {
    var d = new Date();
    var hh = String(d.getHours()).padStart ? String(d.getHours()).padStart(2, "0") : ("0" + d.getHours()).slice(-2);
    var mm = ("0" + d.getMinutes()).slice(-2);
    el("clock-big").textContent = hh + ":" + mm;
    var days = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
    var mons = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    el("date-line").textContent = days[d.getDay()] + ", " + d.getDate() + " " + mons[d.getMonth()];
  }

  function updateStatus() {
    try {
      var b = navigator.battery;
      if (b) {
        var pct = Math.round(b.level * 100);
        el("bat-chip").textContent = (b.charging ? "+" : "") + pct + "%";
      }
    } catch (e) {}
    try {
      var wf = navigator.mozWifiManager && navigator.mozWifiManager.enabled;
      var hs = state.settings["tethering.wifi.enabled"];
      var net = hs ? "AP+4G" : (wf ? "WiFi+ROOT" : "4G+ROOT");
      el("net-chip").textContent = net;
    } catch (e) {}
  }

  function bestIconSize(icons) {
    if (!icons) return 0;
    var keys = Object.keys(icons).map(Number).filter(Boolean);
    keys.sort(function(a, b) {
      if (a >= 56 && b >= 56) return a - b;
      if (a >= 56) return -1;
      if (b >= 56) return 1;
      return b - a;
    });
    return keys[0] || 0;
  }

  function addAppRecord(mozApp, manifest, entry) {
    var role = manifest.role || "";
    if (!mozApp.enabled || HIDDEN_ROLES[role] || entry === "dialer") return;
    var name = manifest.name || mozApp.origin;
    if (entry && manifest.entry_points && manifest.entry_points[entry]) {
      name = manifest.entry_points[entry].name || name;
    }
    var rec = {
      mozApp: mozApp,
      manifest: manifest,
      entry: entry || null,
      name: name,
      origin: mozApp.origin,
      removable: !!mozApp.removable,
      iconUrl: ""
    };
    state.apps.push(rec);
    try {
      var icons = (entry && manifest.entry_points && manifest.entry_points[entry] && manifest.entry_points[entry].icons) || manifest.icons;
      var sz = bestIconSize(icons);
      if (sz && navigator.mozApps && navigator.mozApps.mgmt && navigator.mozApps.mgmt.getIcon) {
        navigator.mozApps.mgmt.getIcon(mozApp, sz, entry || undefined).then(function(blob) {
          rec.iconUrl = URL.createObjectURL(blob);
          if (state.view === "drawer") renderDrawer();
        }, function() {});
      }
    } catch (e) {}
  }

  function loadApps() {
    if (!navigator.mozApps || !navigator.mozApps.mgmt) return;
    navigator.mozApps.mgmt.getAll().onsuccess = function(ev) {
      var list = ev.target.result || [];
      state.apps = [];
      for (var i = 0; i < list.length; i++) {
        var a = list[i];
        if (!a || a.installState === "pending") continue;
        var m = a.manifest || {};
        if (a.manifestURL === "app://communications.gaiamobile.org/manifest.webapp" && m.entry_points) {
          for (var ep in m.entry_points) {
            if (Object.prototype.hasOwnProperty.call(m.entry_points, ep)) {
              addAppRecord(a, m, ep);
            }
          }
        } else {
          addAppRecord(a, m, null);
        }
      }
      var priority = {
        "app://f50y.unlocker.local": 1,
        "app://settings.gaiamobile.org": 2,
        "app://contact.gaiamobile.org": 3,
        "app://sms.gaiamobile.org": 4,
        "app://camera.gaiamobile.org": 5,
        "app://search.gaiamobile.org": 6,
        "app://wallace-toolbox.bananahackers.net": 7
      };
      state.apps.sort(function(x, y) {
        var px = priority[x.origin] || 50;
        var py = priority[y.origin] || 50;
        if (px !== py) return px - py;
        return String(x.name).localeCompare(String(y.name));
      });
      if (state.appIdx >= state.apps.length) state.appIdx = Math.max(0, state.apps.length - 1);
      if (state.view === "drawer") renderDrawer();
    };
  }

  function setSoftkeys(l, c, r) {
    el("sk-left").textContent = l || "";
    el("sk-center").textContent = c || "";
    el("sk-right").textContent = r || "";
  }

  function switchView(name) {
    state.view = name;
    var ids = ["view-home", "view-drawer", "view-quick", "view-dial", "view-modal"];
    for (var i = 0; i < ids.length; i++) {
      el(ids[i]).className = ("view" + (ids[i] === "view-" + name ? " active" : ""));
    }
    if (name === "home") {
      renderDock();
      setSoftkeys("Quick", "OPEN", "Apps");
    } else if (name === "drawer") {
      renderDrawer();
      setSoftkeys("Home", "LAUNCH", "Options");
    } else if (name === "quick") {
      renderQuick();
      setSoftkeys("Back", "TOGGLE", "Settings");
    } else if (name === "dial") {
      el("dial-num").textContent = state.dialNum;
      setSoftkeys("Back", "CALL", "Save");
    }
  }

  function renderDock() {
    var nodes = el("dock").children;
    for (var i = 0; i < nodes.length; i++) {
      nodes[i].className = "dock-item" + (i === state.dockIdx ? " focused" : "");
    }
  }

  function renderDrawer() {
    var grid = el("app-grid");
    grid.innerHTML = "";
    var page = Math.floor(state.appIdx / 9);
    var totalPages = Math.max(1, Math.ceil(state.apps.length / 9));
    el("drawer-page").textContent = (page + 1) + "/" + totalPages;
    var start = page * 9;
    var end = Math.min(state.apps.length, start + 9);
    for (var i = start; i < end; i++) {
      var app = state.apps[i];
      var cell = document.createElement("div");
      cell.className = "app-cell" + (i === state.appIdx ? " focused" : "");
      if (app.iconUrl) {
        var im = document.createElement("img");
        im.className = "app-icon";
        im.src = app.iconUrl;
        cell.appendChild(im);
      } else {
        var fb = document.createElement("div");
        fb.className = "app-fallback";
        fb.textContent = (app.name || "?").charAt(0).toUpperCase();
        cell.appendChild(fb);
      }
      var nm = document.createElement("div");
      nm.className = "app-name";
      nm.textContent = app.name;
      cell.appendChild(nm);
      grid.appendChild(cell);
    }
  }

  function launchByOrigin(origin, entry) {
    for (var i = 0; i < state.apps.length; i++) {
      if (state.apps[i].origin === origin) {
        state.apps[i].mozApp.launch(entry || state.apps[i].entry || undefined);
        return true;
      }
    }
    navigator.mozApps.mgmt.getAll().onsuccess = function(ev) {
      var all = ev.target.result || [];
      for (var j = 0; j < all.length; j++) {
        if (all[j].origin === origin) {
          all[j].launch(entry || undefined);
          return;
        }
      }
    };
    return false;
  }

  function activateDock() {
    if (state.dockIdx === 0) {
      try { new MozActivity({ name: "call-log" }); } catch (e) { launchByOrigin("app://communications.gaiamobile.org", "dialer"); }
    } else if (state.dockIdx === 1) {
      launchByOrigin("app://sms.gaiamobile.org");
    } else if (state.dockIdx === 2) {
      switchView("drawer");
    } else if (state.dockIdx === 3) {
      launchByOrigin("app://f50y.unlocker.local");
    }
  }

  var QS_KEYS = ["wifi.enabled", "tethering.wifi.enabled", "ril.data.enabled", "bluetooth.enabled", "flashlight", "f50y.wifiadb", "debugger.remote-mode", "open.settings"];
  function loadSettings() {
    if (!navigator.mozSettings) return;
    var lock = navigator.mozSettings.createLock();
    ["wifi.enabled", "tethering.wifi.enabled", "ril.data.enabled", "bluetooth.enabled", "f50y.wifiadb", "debugger.remote-mode", "deviceinfo.os"].forEach(function(k) {
      var r = lock.get(k);
      r.onsuccess = function() {
        state.settings[k] = r.result[k];
        updateStatus();
        if (state.view === "quick") renderQuick();
      };
    });
    navigator.mozSettings.onsettingchange = function(e) {
      state.settings[e.settingName] = e.settingValue;
      updateStatus();
      if (state.view === "quick") renderQuick();
    };
  }

  function setSetting(obj) {
    if (!navigator.mozSettings) return;
    navigator.mozSettings.createLock().set(obj);
    for (var k in obj) state.settings[k] = obj[k];
    updateStatus();
  }

  function toggleQuickItem() {
    var k = QS_KEYS[state.qsIdx];
    if (k === "open.settings") {
      launchByOrigin("app://settings.gaiamobile.org");
    } else if (k === "debugger.remote-mode") {
      var cur = state.settings[k] === "adb-devtools" ? "adb-only" : "adb-devtools";
      setSetting({ "debugger.remote-mode": cur });
    } else if (k === "flashlight") {
      if (navigator.getFeature) {
        navigator.getFeature("flashlight").then(function(fl) {
          if (fl) {
            state.flashOn = !state.flashOn;
            fl.enabled = state.flashOn;
          }
          renderQuick();
        }, function() {});
      }
    } else {
      var nextVal = !state.settings[k];
      var payload = {}; payload[k] = nextVal;
      if (k === "tethering.wifi.enabled") payload["tethering.support"] = true;
      setSetting(payload);
    }
    renderQuick();
  }

  function renderQuick() {
    var rows = [
      { label: "Wi-Fi", val: state.settings["wifi.enabled"] ? "ON" : "OFF", on: !!state.settings["wifi.enabled"] },
      { label: "Wi-Fi Hotspot", val: state.settings["tethering.wifi.enabled"] ? "ON" : "OFF", on: !!state.settings["tethering.wifi.enabled"] },
      { label: "Mobile Data", val: state.settings["ril.data.enabled"] ? "ON" : "OFF", on: !!state.settings["ril.data.enabled"] },
      { label: "Bluetooth", val: state.settings["bluetooth.enabled"] ? "ON" : "OFF", on: !!state.settings["bluetooth.enabled"] },
      { label: "Flashlight", val: state.flashOn ? "ON" : "OFF", on: state.flashOn },
      { label: "Wi-Fi ADB", val: state.settings["f50y.wifiadb"] ? "ON:5555" : "USB", on: !!state.settings["f50y.wifiadb"] },
      { label: "ADB DevTools", val: state.settings["debugger.remote-mode"] === "adb-devtools" ? "FULL" : "ADB", on: state.settings["debugger.remote-mode"] === "adb-devtools" },
      { label: "System Settings", val: "OPEN", on: true }
    ];
    var box = el("qs-list");
    box.innerHTML = "";
    for (var i = 0; i < rows.length; i++) {
      var d = document.createElement("div");
      d.className = "qs-row" + (i === state.qsIdx ? " focused" : "");
      d.innerHTML = "<span>" + rows[i].label + "</span><span class='qs-val" + (rows[i].on ? "" : " off") + "'>" + rows[i].val + "</span>";
      box.appendChild(d);
    }
    var curEl = box.children[state.qsIdx];
    if (curEl && curEl.scrollIntoView) curEl.scrollIntoView({ block: "nearest" });
  }

  function openOptionsModal() {
    var app = state.apps[state.appIdx];
    if (!app) return;
    state.modalMode = "options";
    state.modalIdx = 0;
    el("modal-title").textContent = app.name;
    renderOptionsModal();
    switchView("modal");
    setSoftkeys("Back", "SELECT", "");
  }

  function getOptionItems() {
    var app = state.apps[state.appIdx];
    var items = [
      { label: "Open App", fn: function() { switchView("drawer"); app.mozApp.launch(app.entry || undefined); } },
      { label: "Quick Toggles", fn: function() { switchView("quick"); } },
      { label: "App Info", fn: function() { showInfoModal(app.name, "Origin: " + app.origin + "\nVersion: " + (app.manifest.version || "1.0") + "\nType: " + (app.manifest.type || "web") + "\nRemovable: " + app.removable); } },
      { label: "About F50Y DroidOS", fn: function() { showInfoModal("F50Y DroidOS 1.0", "OS: " + (state.settings["deviceinfo.os"] || "F50Y DroidOS 1.0") + "\nKernel: Linux 3.10.49 armv7l\nLinux Env: Alpine 3.20 (/data/alpine)\nRAM: ~405 MB (MSM8909)\nADB: uid=0(root) + DevTools"); } }
    ];
    if (app && app.removable) {
      items.splice(2, 0, { label: "Uninstall App", fn: function() {
        navigator.mozApps.mgmt.uninstall(app.mozApp).onsuccess = function() {
          loadApps();
          switchView("drawer");
        };
      }});
    }
    return items;
  }

  function renderOptionsModal() {
    var items = getOptionItems();
    var box = el("modal-body");
    box.innerHTML = "";
    for (var i = 0; i < items.length; i++) {
      var d = document.createElement("div");
      d.className = "m-row" + (i === state.modalIdx ? " focused" : "");
      d.textContent = items[i].label;
      box.appendChild(d);
    }
  }

  function showInfoModal(title, text) {
    state.modalMode = "info";
    el("modal-title").textContent = title;
    el("modal-body").innerHTML = "<div class='info-txt'></div>";
    el("modal-body").firstChild.textContent = text;
    setSoftkeys("Back", "OK", "");
  }

  function placeCall(num) {
    if (!num) return;
    try {
      if (num.charAt(0) === "*" && num.charAt(num.length - 1) === "#" && navigator.mozMobileConnections && navigator.mozMobileConnections[0]) {
        navigator.mozMobileConnections[0].sendMMI(num);
        switchView("home");
        return;
      }
      if (navigator.mozTelephony) {
        navigator.mozTelephony.dial(num).then(function() {}, function() {
          navigator.mozTelephony.dialEmergency(num);
        });
        switchView("home");
        return;
      }
    } catch (e) {}
    try {
      new MozActivity({ name: "dial", data: { type: "webtelephony/number", number: num } });
    } catch (ex) {}
    switchView("home");
  }

  window.addEventListener("keydown", function(e) {
    var k = e.key;
    if (state.view === "home") {
      if (k === "ArrowLeft") { state.dockIdx = (state.dockIdx + 3) % 4; renderDock(); e.preventDefault(); }
      else if (k === "ArrowRight") { state.dockIdx = (state.dockIdx + 1) % 4; renderDock(); e.preventDefault(); }
      else if (k === "ArrowDown") { switchView("drawer"); e.preventDefault(); }
      else if (k === "ArrowUp" || k === "SoftLeft") { switchView("quick"); e.preventDefault(); }
      else if (k === "SoftRight") { switchView("drawer"); e.preventDefault(); }
      else if (k === "Enter") { activateDock(); e.preventDefault(); }
      else if (k === "Call") { try { new MozActivity({ name: "call-log" }); } catch (ex) {} e.preventDefault(); }
      else if (/^[0-9*#]$/.test(k)) { state.dialNum = k; switchView("dial"); e.preventDefault(); }
    } else if (state.view === "drawer") {
      var n = state.apps.length;
      if (k === "ArrowLeft" && n) { state.appIdx = (state.appIdx - 1 + n) % n; renderDrawer(); e.preventDefault(); }
      else if (k === "ArrowRight" && n) { state.appIdx = (state.appIdx + 1) % n; renderDrawer(); e.preventDefault(); }
      else if (k === "ArrowUp" && n) { state.appIdx = (state.appIdx - 3 + n) % n; renderDrawer(); e.preventDefault(); }
      else if (k === "ArrowDown" && n) { state.appIdx = (state.appIdx + 3) % n; renderDrawer(); e.preventDefault(); }
      else if (k === "Enter" && state.apps[state.appIdx]) { state.apps[state.appIdx].mozApp.launch(state.apps[state.appIdx].entry || undefined); e.preventDefault(); }
      else if (k === "SoftLeft" || k === "Backspace" || k === "BrowserBack" || k === "EndCall") { switchView("home"); e.preventDefault(); }
      else if (k === "SoftRight") { openOptionsModal(); e.preventDefault(); }
      else if (k === "Call") { try { new MozActivity({ name: "call-log" }); } catch (ex) {} e.preventDefault(); }
    } else if (state.view === "quick") {
      if (k === "ArrowUp") { state.qsIdx = (state.qsIdx - 1 + QS_KEYS.length) % QS_KEYS.length; renderQuick(); e.preventDefault(); }
      else if (k === "ArrowDown") { state.qsIdx = (state.qsIdx + 1) % QS_KEYS.length; renderQuick(); e.preventDefault(); }
      else if (k === "Enter") { toggleQuickItem(); e.preventDefault(); }
      else if (k === "SoftRight") { launchByOrigin("app://settings.gaiamobile.org"); e.preventDefault(); }
      else if (k === "SoftLeft" || k === "Backspace" || k === "BrowserBack" || k === "EndCall") { switchView("home"); e.preventDefault(); }
    } else if (state.view === "dial") {
      if (/^[0-9*#+]$/.test(k)) { state.dialNum += k; el("dial-num").textContent = state.dialNum; e.preventDefault(); }
      else if (k === "Backspace") {
        state.dialNum = state.dialNum.slice(0, -1);
        if (!state.dialNum) switchView("home"); else el("dial-num").textContent = state.dialNum;
        e.preventDefault();
      } else if (k === "SoftLeft" || k === "EndCall" || k === "BrowserBack") {
        state.dialNum = ""; switchView("home"); e.preventDefault();
      } else if (k === "Call" || k === "Enter") {
        placeCall(state.dialNum); e.preventDefault();
      } else if (k === "SoftRight") {
        try { new MozActivity({ name: "new", data: { type: "webcontacts/contact", params: { tel: state.dialNum } } }); } catch (ex) {}
        e.preventDefault();
      }
    } else if (state.view === "modal") {
      if (state.modalMode === "info") {
        if (k === "Enter" || k === "SoftLeft" || k === "Backspace" || k === "BrowserBack" || k === "EndCall") {
          switchView("drawer"); e.preventDefault();
        }
      } else {
        var opts = getOptionItems();
        if (k === "ArrowUp") { state.modalIdx = (state.modalIdx - 1 + opts.length) % opts.length; renderOptionsModal(); e.preventDefault(); }
        else if (k === "ArrowDown") { state.modalIdx = (state.modalIdx + 1) % opts.length; renderOptionsModal(); e.preventDefault(); }
        else if (k === "Enter" && opts[state.modalIdx]) { opts[state.modalIdx].fn(); e.preventDefault(); }
        else if (k === "SoftLeft" || k === "Backspace" || k === "BrowserBack" || k === "EndCall") { switchView("drawer"); e.preventDefault(); }
      }
    }
  });

  if (navigator.mozApps && navigator.mozApps.mgmt) {
    navigator.mozApps.mgmt.oninstall = loadApps;
    navigator.mozApps.mgmt.onuninstall = loadApps;
  }
  if (navigator.mozSetMessageHandler) {
    try {
      navigator.mozSetMessageHandler("ussd-received", function(msg) {
        if (msg && msg.message) showInfoModal("Carrier USSD", msg.message), switchView("modal");
      });
    } catch (e) {}
  }

  updateClock();
  window.setInterval(updateClock, 10000);
  loadSettings();
  loadApps();
  switchView("home");

  window.addEventListener("load", function() {
    try { window.performance.mark("visuallyLoaded"); } catch (e) {}
    try { window.performance.mark("contentInteractive"); } catch (e) {}
    try { window.performance.mark("fullyLoaded"); } catch (e) {}
  });
})();
"""

    # Validate launcher JS syntax before packing
    tmp_js = os.path.join(tempfile.gettempdir(), "droidos_launcher_chk.js")
    with open(tmp_js, "w", encoding="utf-8") as f:
        f.write(js_text)
    r = subprocess.run(["node", "--check", tmp_js], capture_output=True, text=True)
    os.remove(tmp_js)
    if r.returncode != 0:
        raise RuntimeError(f"droidos_launcher.js syntax check failed:\n{r.stderr}")

    buf = io.BytesIO()
    with zipfile.ZipFile(STOCK_LAUNCHER_BAK, "r") as src_zf, zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst_zf:
        for info in src_zf.infolist():
            if info.is_dir():
                continue
            if info.filename in ("index.html", "js/droidos_launcher.js", "style/droidos_launcher.css"):
                continue
            dst_zf.writestr(info.filename, src_zf.read(info.filename))
        dst_zf.writestr("index.html", index_html.encode("utf-8"))
        dst_zf.writestr("js/droidos_launcher.js", js_text.encode("utf-8"))
        dst_zf.writestr("style/droidos_launcher.css", css_text.encode("utf-8"))

    raw = buf.getvalue()
    with zipfile.ZipFile(io.BytesIO(raw)) as chk:
        assert chk.testzip() is None
    return raw


def build_droidos_overlay() -> dict:
    """Build complete F50Y DroidOS 1.0 overlay directory using existing unlock helpers + new OS shell."""
    import shutil
    if os.path.exists(DROIDOS_OVERLAY):
        shutil.rmtree(DROIDOS_OVERLAY)
    os.makedirs(DROIDOS_OVERLAY, exist_ok=True)

    jpg_bytes, png_bytes = make_droidos_wallpaper()
    bootanim_bytes = make_bootanimation_zip()
    launcher_zip = build_droidos_launcher_zip()

    # Reuse verified builders from f50y_rom_builder
    dev_pref_txt = rb.build_dev_pref().replace("2.5-F50Y-PRO", "F50Y-DroidOS-1.0")
    dev_pref_txt += (
        '\npref("captivedetect.canonicalURL", "http://detectportal.firefox.com/success.txt");\n'
        'pref("captivedetect.canonicalContent", "success");\n'
    )
    dev_pref = dev_pref_txt.encode("utf-8")
    settings_json_bytes = rb.build_settings_json(png_bytes)
    sj = json.loads(settings_json_bytes.decode("utf-8"))
    sj["deviceinfo.os"] = "F50Y DroidOS 1.0"
    settings_json_bytes = json.dumps(sj, ensure_ascii=False, indent=2).encode("utf-8")

    # Patch omni.ja: update branding to F50Y DroidOS 1.0 + bump saved_ver to "13" + add Alpine shell runner
    omni_raw = rb.patch_omni_ja(png_bytes)
    alpine_chrome_js = r"""
;(function initDroidOSAlpineRunner() {
  try {
    if (typeof SettingsListener === "undefined") return;
    SettingsListener.observe("f50y.alpine.cmd", "", function(cmd) {
      if (!cmd || typeof cmd !== "string" || !cmd.trim()) return;
      try {
        let f = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
        f.initWithPath("/system/xbin/alpine_run");
        if (!f.exists()) {
          navigator.mozSettings.createLock().set({"f50y.alpine.out": "ERR: /system/xbin/alpine_run missing", "f50y.alpine.cmd": ""});
          return;
        }
        let proc = Cc["@mozilla.org/process/util;1"].createInstance(Ci.nsIProcess);
        proc.init(f);
        proc.run(true, [cmd], 1);
        let outFile = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
        outFile.initWithPath("/data/local/tmp/alpine_out.txt");
        let text = "(no output)";
        if (outFile.exists()) {
          let fs = Cc["@mozilla.org/network/file-input-stream;1"].createInstance(Ci.nsIFileInputStream);
          let cs = Cc["@mozilla.org/intl/converter-input-stream;1"].createInstance(Ci.nsIConverterInputStream);
          fs.init(outFile, 0x01, 0, 0);
          cs.init(fs, "UTF-8", 0, 0);
          let s = {};
          cs.readString(-1, s);
          cs.close();
          fs.close();
          text = s.value || "(empty)";
        }
        navigator.mozSettings.createLock().set({"f50y.alpine.out": text.slice(0, 3500), "f50y.alpine.cmd": ""});
      } catch (err) {
        navigator.mozSettings.createLock().set({"f50y.alpine.out": "ERR: " + err, "f50y.alpine.cmd": ""});
      }
    });
  } catch (e) {}
})();

;(function initDroidOSCastServer() {
  try {
    if (window.__f50yCastSrv) return;
    let srv = Cc["@mozilla.org/network/server-socket;1"].createInstance(Ci.nsIServerSocket);
    srv.init(6046, true, 4);
    let canvas = null;
    let ctx = null;
    srv.asyncListen({
      onSocketAccepted: function(serv, transport) {
        let out = transport.openOutputStream(Ci.nsITransport.OPEN_BLOCKING, 0, 0);
        let inp = transport.openInputStream(0, 0, 0).QueryInterface(Ci.nsIAsyncInputStream);
        let tm = Cc["@mozilla.org/thread-manager;1"].getService(Ci.nsIThreadManager);
        function grabJpegBytes() {
          let win = Services.wm.getMostRecentWindow(null) || window;
          let w = win.innerWidth || 240;
          let h = win.innerHeight || 320;
          let dpr = win.devicePixelRatio || 1;
          let cw = Math.round(w * dpr), ch = Math.round(h * dpr);
          if (!canvas || canvas.width !== cw || canvas.height !== ch) {
            canvas = (win.document || document).createElementNS("http://www.w3.org/1999/xhtml", "canvas");
            canvas.width = cw;
            canvas.height = ch;
            ctx = canvas.getContext("2d");
          }
          ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
          let flags = ctx.DRAWWINDOW_DRAW_CARET | ctx.DRAWWINDOW_DRAW_VIEW | ctx.DRAWWINDOW_USE_WIDGET_LAYERS;
          ctx.drawWindow(win, 0, 0, w, h, "rgb(0,0,0)", flags);
          let url = canvas.toDataURL("image/jpeg", 0.65);
          let fnAtob = typeof atob === "function" ? atob : win.atob;
          let bin = fnAtob(url.split(",")[1]);
          let n = bin.length;
          let hdr = String.fromCharCode(n & 255, (n >> 8) & 255, (n >> 16) & 255, (n >> 24) & 255);
          return hdr + bin;
        }
        let listener = {
          onInputStreamReady: function(s) {
            try {
              let avail = 0;
              try { avail = s.available(); } catch (_) { avail = 0; }
              if (avail === 0) { inp.close(); out.close(); return; }
              let sin = Cc["@mozilla.org/scriptableinputstream;1"].createInstance(Ci.nsIScriptableInputStream);
              sin.init(s);
              sin.read(avail);
              let pkt = grabJpegBytes();
              out.write(pkt, pkt.length);
              out.flush();
              inp.asyncWait(listener, 0, 0, tm.mainThread);
            } catch (e) {
              try { inp.close(); out.close(); } catch (_) {}
            }
          }
        };
        inp.asyncWait(listener, 0, 0, tm.mainThread);
      },
      onStopListening: function() {}
    });
    window.__f50yCastSrv = srv;
  } catch (e) {}
})();

;(function initDroidOSWifiAdb() {
  try {
    if (typeof SettingsListener === "undefined") return;
    SettingsListener.observe("f50y.wifiadb", false, function(en) {
      try {
        let sh = Cc["@mozilla.org/file/local;1"].createInstance(Ci.nsIFile);
        sh.initWithPath("/system/bin/sh");
        let proc = Cc["@mozilla.org/process/util;1"].createInstance(Ci.nsIProcess);
        proc.init(sh);
        let cmd = en
          ? "setprop service.adb.tcp.port 5555; stop adbd; start adbd"
          : "setprop service.adb.tcp.port -1; stop adbd; start adbd";
        proc.run(false, ["-c", cmd], 2);
      } catch (e) {}
    });
  } catch (e) {}
})();
"""

    omni_out_buf = io.BytesIO()
    settings_patched = False
    with zipfile.ZipFile(io.BytesIO(omni_raw), "r") as zin, zipfile.ZipFile(omni_out_buf, "w") as zout:
        for info in zin.infolist():
            udata = zin.read(info.filename)
            if info.filename == "greprefs.js":
                gs = udata.decode("utf-8", "replace")
                gs = gs.replace(
                    "http://detectportal.kai.jiophone.net/success.txt",
                    "http://detectportal.firefox.com/success.txt",
                )
                udata = gs.encode("utf-8")
            if info.filename == "chrome/chrome/content/settings.js":
                s = udata.decode("utf-8", "replace")
                s = s.replace('let saved_ver="12";', 'let saved_ver="13";', 1)
                s = s.replace("'F50Y Unlocked Pro '+os_version", "'F50Y DroidOS 1.0'")
                s = s + "\n" + alpine_chrome_js + "\n"
                tmp_js = os.path.join(tempfile.gettempdir(), "droidos_settings_chk.js")
                open(tmp_js, "w", encoding="utf-8").write(s)
                r = subprocess.run(["node", "--check", tmp_js], capture_output=True, text=True)
                os.remove(tmp_js)
                if r.returncode != 0:
                    raise RuntimeError(f"DroidOS settings.js syntax error:\n{r.stderr}")
                udata = s.encode("utf-8")
                settings_patched = True
            zi = zipfile.ZipInfo(info.filename, date_time=(2022, 3, 28, 18, 0, 0))
            zi.compress_type = info.compress_type
            zout.writestr(zi, udata)
    if not settings_patched:
        raise RuntimeError("settings.js was missing from omni.ja")
    omni_bytes = omni_out_buf.getvalue()
    with zipfile.ZipFile(io.BytesIO(omni_bytes), "r") as chk:
        assert chk.testzip() is None
        assert len(omni_bytes) > 5_000_000

    settings_zip = rb.patch_settings_app()
    system_zip = rb.patch_system_app()
    theme_zip = rb.patch_default_theme(jpg_bytes)
    unlocker_man, unlocker_zip = rb.make_f50y_unlocker_app()
    webapps_json_bytes, unlocker_entry = rb.build_webapps_json(unlocker_man, unlocker_zip)
    salestracker_js = rb.build_noop_salestracker()

    wj = json.loads(webapps_json_bytes.decode("utf-8"))
    for app_id, zbytes in (
        ("settings.gaiamobile.org", settings_zip),
        ("system.gaiamobile.org", system_zip),
        ("default_theme.gaiamobile.org", theme_zip),
        ("launcher.gaiamobile.org", launcher_zip),
    ):
        if app_id in wj:
            wj[app_id]["packageHash"] = md5_hex(zbytes)
    webapps_json_bytes = json.dumps(wj, indent=2, ensure_ascii=False).encode("utf-8")

    alpine_sh = (
        "#!/system/bin/sh\n"
        "[ -e /data/alpine/proc/1 ] || mount -o bind /proc /data/alpine/proc\n"
        "[ -d /data/alpine/sys/kernel ] || mount -o bind /sys /data/alpine/sys\n"
        "[ -e /data/alpine/dev/null ] || mount -o bind /dev /data/alpine/dev\n"
        "export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
        "export HOME=/root\n"
        "if [ $# -eq 0 ]; then\n"
        "  exec /system/bin/chroot /data/alpine /bin/ash -l\n"
        "else\n"
        "  exec /system/bin/chroot /data/alpine /bin/ash -c \"$*\"\n"
        "fi\n"
    ).encode("utf-8")

    alpine_run_sh = (
        "#!/system/bin/sh\n"
        "/system/xbin/alpine \"$1\" > /data/local/tmp/alpine_out.txt 2>&1\n"
    ).encode("utf-8")

    files = {
        "b2g/defaults/pref/dev-pref.js": dev_pref,
        "b2g/defaults/settings.json": settings_json_bytes,
        "b2g/omni.ja": omni_bytes,
        "b2g/webapps/launcher.gaiamobile.org/application.zip": launcher_zip,
        "b2g/webapps/settings.gaiamobile.org/application.zip": settings_zip,
        "b2g/webapps/system.gaiamobile.org/application.zip": system_zip,
        "b2g/webapps/default_theme.gaiamobile.org/application.zip": theme_zip,
        "b2g/webapps/f50y.unlocker.local/manifest.webapp": unlocker_man,
        "b2g/webapps/f50y.unlocker.local/application.zip": unlocker_zip,
        "b2g/webapps/webapps.json": webapps_json_bytes,
        "b2g/distribution/bundles/salestracker/SalesTrackerService.js": salestracker_js,
        "media/bootanimation.zip": bootanim_bytes,
        "xbin/alpine": alpine_sh,
        "xbin/alpine_run": alpine_run_sh,
        "etc/f50y_unlocked": b"F50Y_UNLOCKED_PRO_2.5\n",
        "etc/f50y_droidos": b"F50Y_DROIDOS_1.0\n",
    }

    for rel, data in files.items():
        dst = os.path.join(DROIDOS_OVERLAY, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as f:
            f.write(data)

    print(
        f"[OK] Built F50Y DroidOS 1.0 overlay ({len(files)} files): "
        f"bootanimation={len(bootanim_bytes):,} B, launcher={len(launcher_zip):,} B, omni.ja={len(omni_bytes):,} B"
    )
    return {
        "launcher_hash": md5_hex(launcher_zip),
        "settings_hash": md5_hex(settings_zip),
        "system_hash": md5_hex(system_zip),
        "theme_hash": md5_hex(theme_zip),
        "unlocker_entry": unlocker_entry,
    }


def verify_live_droidos(serial: str | None = None, wait_s: float = 120.0) -> None:
    import f50y_customize_one_shot as one
    adb = ai.find_adb()
    if not serial:
        serial = one.wait_for_f50y_adb(adb, timeout_s=wait_s)

    print("Waiting for B2G + DevTools socket (/data/local/debugger-socket)...", flush=True)
    t0 = time.time()
    while time.time() - t0 < 120.0:
        if "debugger-socket" in subprocess.run([adb, "-s", serial, "shell", "ls /data/local/debugger-socket 2>/dev/null || true"], capture_output=True, text=True, timeout=5).stdout:
            break
        time.sleep(2.5)

    time.sleep(2.0)
    dt = None
    for attempt in range(4):
        try:
            _, _, dt = ai.connect_devtools(6035)
            break
        except Exception:
            if attempt >= 3:
                raise
            time.sleep(2.0)

    try:
        root = dt.get_root()
        print("=== LIVE F50Y DroidOS 1.0 VERIFICATION ===", flush=True)
        for k in ("deviceinfo.os", "tethering.support", "debugger.remote-mode", "developer.menu.enabled"):
            val = dt.send_cmd(root["settingsActor"], "getSetting", value=k).get("value")
            print(f"  {k:28s} = {json.dumps(val)}", flush=True)
        apps = dt.send_cmd(root["webappsActor"], "getAll").get("apps", [])
        names = {a.get("name") for a in apps}
        print(f"  Installed apps total         = {len(apps)}", flush=True)
        print(f"  DroidOS Launcher present     = {any(a.get('origin') == 'app://launcher.gaiamobile.org' for a in apps)}", flush=True)
        print(f"  Custom apps intact           = {sorted(n for n in ('F50Y Unlocker', 'Frogr', 'Pak-Man', 'Wallace Toolbox', 'users sudoku') if n in names)}", flush=True)

        sa = root["settingsActor"]
        dt.send_cmd(sa, "setSetting", name="f50y.alpine.out", value="PENDING")
        dt.send_cmd(sa, "setSetting", name="f50y.alpine.cmd", value="uname -mr; cat /etc/alpine-release; id")
        bridge_out = None
        for _ in range(10):
            time.sleep(0.5)
            bridge_out = dt.send_cmd(sa, "getSetting", value="f50y.alpine.out").get("value")
            if bridge_out and bridge_out != "PENDING":
                break
        dt.send_cmd(sa, "setSetting", name="f50y.alpine.cmd", value="")
        print(f"  Chrome -> Alpine bridge      = {json.dumps(bridge_out)}", flush=True)
    finally:
        dt.close()

    alpine_chk = subprocess.run([adb, "-s", serial, "shell", "/system/xbin/alpine 'uname -a; cat /etc/alpine-release; id'"], capture_output=True, text=True, timeout=10)
    print("=== LIVE ALPINE LINUX CHECK ===")
    print(alpine_chk.stdout.strip(), alpine_chk.stderr.strip())
    if alpine_chk.returncode != 0 or "3.20" not in alpine_chk.stdout:
        raise RuntimeError(f"Alpine check failed (rc={alpine_chk.returncode})")
    print("\n[SUCCESS] F50Y DroidOS 1.0 + Alpine Linux 3.20 live & verified!", flush=True)


def flash_and_verify_droidos(hashes: dict, wait_s: float = 1800.0) -> None:
    import f50y_customize_one_shot as one
    import f50y_edl as edl

    adb = ai.find_adb()
    deadline = time.time() + wait_s
    while True:
        rem = max(5.0, deadline - time.time())
        mode, ident = one.wait_for_any_f50y_mode(adb, rem)
        if mode == "edl":
            print("Phone is in EDL 9008; rebooting cleanly out of EDL into Normal ADB...", flush=True)
            try:
                edl.cmd_reboot(ident, 0.0, edl.DEFAULT_PROG)
            except Exception:
                pass
            time.sleep(2.0)
            continue
        serial = one.wait_for_f50y_adb(adb, timeout_s=min(60.0, rem))
        break

    def sh(cmd: str, check: bool = True) -> str:
        cp = subprocess.run([adb, "-s", serial, "shell", cmd], capture_output=True, text=True, timeout=30)
        if check and cp.returncode != 0:
            raise RuntimeError(f"adb shell '{cmd}' failed: {cp.stdout} {cp.stderr}")
        return cp.stdout.strip()

    uid = sh("id")
    if "uid=0" not in uid:
        raise RuntimeError(f"Expected uid=0(root), got: {uid}")
    print(f"[ADB ROOT] {serial}: {uid}", flush=True)

    # Push live data webapps.json backup reference without overwriting untouched backup
    cur_wj_path = os.path.join(ROOT_DIR, "custom", "userdata_webapps_droidos_pre.json")
    subprocess.run([adb, "-s", serial, "pull", "/data/local/webapps/webapps.json", cur_wj_path], check=True)
    wj = json.load(open(cur_wj_path, "r", encoding="utf-8"))
    for k, hkey in (
        ("launcher.gaiamobile.org", "launcher_hash"),
        ("settings.gaiamobile.org", "settings_hash"),
        ("system.gaiamobile.org", "system_hash"),
        ("default_theme.gaiamobile.org", "theme_hash"),
    ):
        if k in wj:
            wj[k]["packageHash"] = hashes[hkey]
    patched_wj = os.path.join(ROOT_DIR, "custom", "userdata_webapps_droidos_patched.json")
    open(patched_wj, "w", encoding="utf-8").write(json.dumps(wj, indent=2, ensure_ascii=False))

    sh("stop b2g", check=False)
    time.sleep(1.5)
    sh("mount -o rw,remount /system || mount -o rw,remount /dev/block/bootdevice/by-name/system /system")
    sh("touch /system/.rw_test && rm /system/.rw_test")

    for root_dir, _, fns in os.walk(DROIDOS_OVERLAY):
        for fn in fns:
            lp = os.path.join(root_dir, fn)
            rel = os.path.relpath(lp, DROIDOS_OVERLAY).replace("\\", "/")
            rp = f"/system/{rel}"
            sh(f"mkdir -p {os.path.dirname(rp).replace(chr(92), '/')}")
            subprocess.run([adb, "-s", serial, "push", lp, rp], check=True, timeout=60)
            mode = "0755" if rel.startswith("xbin/") else "0644"
            sh(f"chmod {mode} {rp}")
            print(f"  pushed {rp} ({os.path.getsize(lp):,} B, {mode})", flush=True)

    subprocess.run([adb, "-s", serial, "push", patched_wj, "/data/local/webapps/webapps.json"], check=True)
    sh("chmod 0644 /data/local/webapps/webapps.json")
    sh("rm -rf /data/b2g/mozilla/*.default/startupCache /data/b2g/mozilla/*.default/cache2", check=False)
    sh("sync")

    print("Rebooting F50Y into F50Y DroidOS 1.0 ...", flush=True)
    subprocess.run([adb, "-s", serial, "reboot"], check=False, timeout=10)
    time.sleep(10.0)
    verify_live_droidos(wait_s=120.0)


def main() -> None:
    ap = argparse.ArgumentParser(description="Build, flash, and verify F50Y DroidOS 1.0 + Alpine Linux")
    ap.add_argument("--build-only", action="store_true")
    ap.add_argument("--verify-only", action="store_true")
    ap.add_argument("--wait", type=float, default=1800.0, help="Seconds to wait for F50Y connection")
    args = ap.parse_args()
    if args.verify_only:
        verify_live_droidos(wait_s=args.wait)
        return
    hashes = build_droidos_overlay()
    if not args.build_only:
        flash_and_verify_droidos(hashes, wait_s=args.wait)


if __name__ == "__main__":
    main()
