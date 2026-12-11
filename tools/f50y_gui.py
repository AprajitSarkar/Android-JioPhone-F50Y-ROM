#!/usr/bin/env python3
"""
LYF JioPhone F50Y Live USB / EDL 9008 Monitor & Backup GUI.
Detects 9008, 900E, Fastboot, Recovery ADB, and loose-cable Descriptor Failures in <10 ms
using Windows SetupAPI + cfgmgr32 (no polling subprocesses, no third-party installs).
"""

import ctypes
from ctypes import wintypes
import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import scrolledtext

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKUP_DIR = os.path.join(ROOT_DIR, "backup")
EDL_SCRIPT = os.path.join(ROOT_DIR, "tools", "f50y_edl.py")

setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
cfgmgr32 = ctypes.WinDLL("cfgmgr32", use_last_error=True)

DIGCF_PRESENT = 0x02
DIGCF_ALLCLASSES = 0x04
SPDRP_DEVICEDESC = 0x00000000
SPDRP_FRIENDLYNAME = 0x0000000C
DN_HAS_PROBLEM = 0x00000400
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class SP_DEVINFO_DATA(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("ClassGuid", ctypes.c_ubyte * 16),
        ("DevInst", wintypes.DWORD),
        ("Reserved", ctypes.c_void_p),
    ]


setupapi.SetupDiGetClassDevsW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, wintypes.HWND, wintypes.DWORD]
setupapi.SetupDiGetClassDevsW.restype = ctypes.c_void_p
setupapi.SetupDiEnumDeviceInfo.argtypes = [ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(SP_DEVINFO_DATA)]
setupapi.SetupDiEnumDeviceInfo.restype = wintypes.BOOL
setupapi.SetupDiGetDeviceInstanceIdW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.LPWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
setupapi.SetupDiGetDeviceInstanceIdW.restype = wintypes.BOOL
setupapi.SetupDiGetDeviceRegistryPropertyW.argtypes = [ctypes.c_void_p, ctypes.POINTER(SP_DEVINFO_DATA), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
setupapi.SetupDiGetDeviceRegistryPropertyW.restype = wintypes.BOOL
setupapi.SetupDiDestroyDeviceInfoList.argtypes = [ctypes.c_void_p]
setupapi.SetupDiDestroyDeviceInfoList.restype = wintypes.BOOL
cfgmgr32.CM_Get_DevNode_Status.argtypes = [ctypes.POINTER(wintypes.ULONG), ctypes.POINTER(wintypes.ULONG), wintypes.DWORD, wintypes.ULONG]
cfgmgr32.CM_Get_DevNode_Status.restype = wintypes.DWORD


def _get_prop(hdev, devinfo, prop_id: int) -> str:
    buf = ctypes.create_unicode_buffer(256)
    if setupapi.SetupDiGetDeviceRegistryPropertyW(hdev, ctypes.byref(devinfo), prop_id, None, buf, ctypes.sizeof(buf), None):
        return buf.value
    return ""


def scan_f50y_usb() -> tuple[str, str, str, str | None]:
    """Return (state, title, subtitle, com_port) in ~5ms."""
    hdev = setupapi.SetupDiGetClassDevsW(None, "USB", None, DIGCF_PRESENT | DIGCF_ALLCLASSES)
    if hdev == INVALID_HANDLE_VALUE:
        return ("ERR", "USB SCAN ERROR", "SetupDiGetClassDevsW failed", None)

    found_9008 = None
    found_900e = None
    found_fb = None
    found_adb = None
    found_bad = None
    other_usb = []

    try:
        idx = 0
        id_buf = ctypes.create_unicode_buffer(512)
        while True:
            di = SP_DEVINFO_DATA()
            di.cbSize = ctypes.sizeof(SP_DEVINFO_DATA)
            if not setupapi.SetupDiEnumDeviceInfo(hdev, idx, ctypes.byref(di)):
                break
            idx += 1
            if not setupapi.SetupDiGetDeviceInstanceIdW(hdev, ctypes.byref(di), id_buf, 512, None):
                continue
            iid = id_buf.value.upper()
            name = _get_prop(hdev, di, SPDRP_FRIENDLYNAME) or _get_prop(hdev, di, SPDRP_DEVICEDESC)
            status = wintypes.ULONG(0)
            prob = wintypes.ULONG(0)
            has_prob = False
            if cfgmgr32.CM_Get_DevNode_Status(ctypes.byref(status), ctypes.byref(prob), di.DevInst, 0) == 0:
                has_prob = bool(status.value & DN_HAS_PROBLEM) or (prob.value != 0)

            if "VID_05C6&PID_9008" in iid:
                import re
                m = re.search(r"\((COM\d+)\)", name.upper())
                com = m.group(1) if m else None
                found_9008 = (name, iid, com, has_prob, prob.value)
            elif "VID_05C6&PID_900E" in iid:
                found_900e = (name, iid)
            elif "VID_18D1&PID_D00D" in iid:
                found_fb = (name, iid)
            elif "VID_18D1&PID_D001" in iid or ("VID_18D1&PID_4EE7" in iid and "1D75A6AF" in iid) or ("VID_05C6&PID_9039&MI_01" in iid):
                found_adb = (name, iid)
            elif "VID_0000&PID_0002" in iid or (has_prob and "USB\\" in iid):
                found_bad = (name or "Unknown USB Device", iid, prob.value)
            elif "VID_05C6" in iid or "PID_9039" in iid:
                other_usb.append(f"{name} [{iid}]")
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)

    if found_9008:
        name, iid, com, has_prob, pcode = found_9008
        if has_prob:
            return ("WARN", f"9008 DRIVER ISSUE (Code {pcode})", f"{name}\n{iid}", com)
        return ("9008", f"CONNECTED: EDL 9008 ({com or 'COM?'})", f"{name}\nHold cable steady!", com)
    if found_900e:
        return ("900E", "900E CRASH/DIAG MODE", f"{found_900e[0]}\nUnplug USB + pull battery 5s to reset to 9008", None)
    if found_fb:
        return ("FB", "FASTBOOT MODE CONNECTED", f"{found_fb[0]} ({found_fb[1]})", None)
    if found_adb:
        if "PID_D001" in found_adb[1]:
            return ("ADB", "RECOVERY ADB CONNECTED", f"{found_adb[0]} ({found_adb[1]})", None)
        return ("ADB", "ANDROID ADB CONNECTED", f"{found_adb[0]} ({found_adb[1]})", None)
    if found_bad:
        return ("BAD", "LOOSE CABLE / DESCRIPTOR FAILED", f"{found_bad[0]} (Code {found_bad[2]})\nAdjust/reseat micro-USB cable & pull battery 5s", None)
    if other_usb:
        return ("OTHER", "QUALCOMM / F50Y PORT SEEN", "\n".join(other_usb), None)
    return ("NONE", "DISCONNECTED (NO F50Y ON USB)", "Check cable / pull battery 5s / hold Up+Down & plug in", None)


KEY_BACKUP_FILES = [
    ("aboot.img", 1048576),
    ("devinfo.img", 1048576),
    ("boot.img", 33554432),
    ("recovery.img", 33554432),
    ("modemst1.img", 1572864),
    ("modemst2.img", 1572864),
    ("fsg.img", 1572864),
    ("config.img", 524288),
    ("persist.img", 33554432),
    ("splash.img", 10485760),
    ("oem.img", 67108864),
    ("system.img", 838860800),
]


class F50YMonitorApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("LYF F50Y Live USB & EDL Monitor")
        self.root.geometry("680x560")
        self.root.configure(bg="#14161a")
        self.root.attributes("-topmost", False)

        self.last_state = None
        self.dump_proc = None
        self.dumped_this_conn = False

        self.banner = tk.Frame(root, bg="#3a3f4b", padx=16, pady=14)
        self.banner.pack(fill="x", padx=12, pady=(12, 8))
        self.lbl_state = tk.Label(self.banner, text="SCANNING USB...", font=("Segoe UI", 18, "bold"), fg="#ffffff", bg="#3a3f4b")
        self.lbl_state.pack(anchor="w")
        self.lbl_sub = tk.Label(self.banner, text="", font=("Consolas", 10), fg="#e8eaed", bg="#3a3f4b", justify="left")
        self.lbl_sub.pack(anchor="w", pady=(4, 0))

        ctrl = tk.Frame(root, bg="#14161a")
        ctrl.pack(fill="x", padx=12, pady=4)
        self.auto_var = tk.BooleanVar(value=False)
        self.chk_auto = tk.Checkbutton(
            ctrl, text="Auto-Dump CORE backup on 9008 connect", variable=self.auto_var,
            fg="#e8eaed", bg="#14161a", selectcolor="#23272e", activebackground="#14161a", activeforeground="#ffffff",
            font=("Segoe UI", 10, "bold")
        )
        self.chk_auto.pack(side="left")

        self.sys_var = tk.BooleanVar(value=False)
        self.chk_sys = tk.Checkbutton(
            ctrl, text="Include 800MB system.img", variable=self.sys_var,
            fg="#b0b8c4", bg="#14161a", selectcolor="#23272e", activebackground="#14161a", activeforeground="#ffffff",
            font=("Segoe UI", 10)
        )
        self.chk_sys.pack(side="left", padx=(14, 0))

        self.btn_dump = tk.Button(
            ctrl, text="Dump Now", command=self.start_dump,
            bg="#1f6feb", fg="#ffffff", font=("Segoe UI", 10, "bold"), relief="flat", padx=12, pady=4
        )
        self.btn_dump.pack(side="right")

        self.backup_frame = tk.LabelFrame(root, text=f"Backup Status ({BACKUP_DIR})", fg="#9aa4b2", bg="#14161a", font=("Segoe UI", 9, "bold"))
        self.backup_frame.pack(fill="x", padx=12, pady=6)
        self.backup_labels = {}
        for i, (fname, expected) in enumerate(KEY_BACKUP_FILES):
            r, c = divmod(i, 4)
            lbl = tk.Label(self.backup_frame, text=fname, font=("Consolas", 9), fg="#7d8590", bg="#1c2026", padx=6, pady=3, width=18, anchor="w")
            lbl.grid(row=r, column=c, padx=4, pady=3, sticky="ew")
            self.backup_labels[fname] = (lbl, expected)
        for c in range(4):
            self.backup_frame.grid_columnconfigure(c, weight=1)

        self.log = scrolledtext.ScrolledText(root, height=14, bg="#0d1117", fg="#c9d1d9", font=("Consolas", 9), insertbackground="#ffffff")
        self.log.pack(fill="both", expand=True, padx=12, pady=(4, 12))
        self.append_log("F50Y Live Monitor ready. Watch the top banner while adjusting your cable.")

        self.tick()

    def append_log(self, msg: str):
        ts = time.strftime("%H:%M:%S")
        self.log.insert("end", f"[{ts}] {msg}\n")
        self.log.see("end")

    def refresh_backup_grid(self):
        for fname, (lbl, expected) in self.backup_labels.items():
            p = os.path.join(BACKUP_DIR, fname)
            if os.path.exists(p):
                sz = os.path.getsize(p)
                if sz == expected:
                    lbl.config(text=f"OK {fname}", fg="#3fb950", bg="#132a1c")
                else:
                    pct = (sz * 100) // expected if expected else 0
                    lbl.config(text=f"{pct:2d}% {fname}", fg="#d29922", bg="#2b2312")
            else:
                lbl.config(text=f"-- {fname}", fg="#7d8590", bg="#1c2026")

    def start_dump(self, port=None):
        if self.dump_proc is not None and self.dump_proc.poll() is None:
            self.append_log("Dump already running.")
            return
        mode = "ALL_OS" if self.sys_var.get() else "CORE"
        cmd = [sys.executable, "-u", EDL_SCRIPT]
        if port:
            cmd += ["--port", port]
        cmd += ["dump", mode]
        self.append_log(f"Starting: {' '.join(cmd)}")
        self.dumped_this_conn = True

        def _worker():
            try:
                p = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, bufsize=1, creationflags=0x08000000
                )
                self.dump_proc = p
                for line in p.stdout:
                    self.root.after(0, self.append_log, line.rstrip("\r\n"))
                rc = p.wait()
                msg = "=== BACKUP COMPLETE (code=0) ===" if rc == 0 else f"=== Backup stopped (code={rc}) ==="
                self.root.after(0, self.append_log, msg)
            except Exception as e:
                self.root.after(0, self.append_log, f"ERROR launching dump: {e}")

        threading.Thread(target=_worker, daemon=True).start()

    def tick(self):
        state, title, sub, com = scan_f50y_usb()
        colors = {
            "9008": "#1b7f37",
            "900E": "#b85d00",
            "FB":   "#1f6feb",
            "ADB":  "#0f766e",
            "BAD":  "#b42318",
            "WARN": "#9e6a03",
            "OTHER":"#4b5563",
            "NONE": "#262b33",
            "ERR":  "#7f1d1d",
        }
        bg = colors.get(state, "#262b33")
        self.banner.config(bg=bg)
        self.lbl_state.config(text=title, bg=bg)
        self.lbl_sub.config(text=sub, bg=bg)

        if state != self.last_state or (state == "9008" and com and self.auto_var.get() and not self.dumped_this_conn):
            if state != self.last_state:
                self.append_log(f"USB STATE -> {title}")
                self.last_state = state
            if state != "9008":
                self.dumped_this_conn = False
            elif com and self.auto_var.get() and not self.dumped_this_conn:
                self.start_dump(port=com)

        self.refresh_backup_grid()
        self.root.after(350, self.tick)


def main():
    if "--check-once" in sys.argv:
        print(scan_f50y_usb())
        return
    root = tk.Tk()
    F50YMonitorApp(root)
    root.update_idletasks()
    root.deiconify()
    try:
        hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
        ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        ctypes.windll.user32.SetForegroundWindow(hwnd)
    except Exception:
        pass
    root.mainloop()


if __name__ == "__main__":
    main()
