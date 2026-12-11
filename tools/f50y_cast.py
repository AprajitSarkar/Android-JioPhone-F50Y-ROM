#!/usr/bin/env python3
"""
F50Y Cast: scrcpy-style live screen mirror & mouse/keyboard remote control for LYF F50Y.

Why stock scrcpy cannot run directly: F50Y's KaiOS/Gonk build omits Android's Java/ART VM
(app_process, SurfaceFlinger, framework.jar). F50Y Cast streams live 240x320 PNG frames over
Gecko DevTools (deviceActor.screenshotToDataURL) and injects low-latency Linux evdev hardware
keystrokes (/dev/input/event0..2) over a persistent root ADB shell pipe.
"""

import argparse
import base64
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import f50y_app_installer as ai

# Exact verified evdev routing from `getevent -p` + `/system/usr/keylayout/*.kl` on F50Y
KEYMAP: dict[str, tuple[str, int]] = {
    "1": ("event0", 2),
    "2": ("event0", 3),
    "3": ("event0", 4),
    "4": ("event0", 5),
    "5": ("event0", 6),
    "6": ("event0", 7),
    "7": ("event0", 8),
    "8": ("event0", 9),
    "9": ("event0", 10),
    "0": ("event0", 11),
    "SOFT_LEFT": ("event0", 139),
    "SOFT_RIGHT": ("event0", 158),
    "LEFT": ("event0", 105),
    "RIGHT": ("event0", 106),
    "OK": ("event0", 352),
    "CALL": ("event0", 231),
    "STAR": ("event0", 522),
    "POUND": ("event0", 523),
    "DOWN": ("event1", 108),
    "BACK": ("event1", 116),
    "POWER": ("event1", 116),
    "UP": ("event2", 103),
}
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VINPUT_LOCAL = os.path.join(ROOT_DIR, "custom", "f50y_vinput")
VINPUT_REMOTE = "/data/local/tmp/f50y_vinput"


class F50YCastSession:
    def __init__(self, local_port: int = 6045):
        self.local_port = local_port
        self._lock = threading.Lock()
        self._input_lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._running = False
        self._thread: threading.Thread | None = None
        self._shell_proc: subprocess.Popen | None = None
        self._vinput_mode = False
        self._adb: str | None = None
        self._serial: str | None = None
        self._frame: bytes = b""
        self._mime: str = "image/jpeg"
        self._seq = 0
        self._fps = 0.0
        self._error: str = ""
        self._saved_timeout: int | float | None = None
        self._dt_lock = threading.Lock()
        self._dt: ai.DevToolsClient | None = None
        self._root: dict | None = None
        self._volume: int | None = None
        self._last_viewer = time.time()
        self._stream_mode = "fast_jpeg"

    def set_error(self, msg: str) -> None:
        with self._lock:
            self._error = msg

    def touch_viewer(self) -> None:
        self._last_viewer = time.time()

    def status(self) -> dict:
        with self._lock:
            return {
                "casting": self._running,
                "serial": self._serial,
                "seq": self._seq,
                "fps": round(self._fps, 1),
                "mode": self._stream_mode,
                "vol": self._volume,
                "has_frame": bool(self._frame),
                "error": self._error,
            }

    def latest_frame(self) -> tuple[bytes, str]:
        self.touch_viewer()
        with self._lock:
            return self._frame, self._mime

    def wait_next_frame(self, last_seq: int, timeout: float = 2.0) -> tuple[int, bytes, str]:
        self.touch_viewer()
        with self._cond:
            if not self._running:
                return last_seq, b"", self._mime
            if self._seq == last_seq:
                self._cond.wait(timeout=timeout)
            return self._seq, self._frame, self._mime

    def _close_shell(self) -> None:
        p = self._shell_proc
        self._shell_proc = None
        self._vinput_mode = False
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.write(b"Q\n")
                    p.stdin.flush()
            except Exception:
                pass
            try:
                p.kill()
            except Exception:
                pass

    def _ensure_vinput_binary(self, adb: str, serial: str) -> str | None:
        try:
            chk = subprocess.run(
                [adb, "-s", serial, "shell", f"if [ -x /system/xbin/f50y_vinput ]; then echo SYS; elif [ -x {VINPUT_REMOTE} ]; then echo TMP; else echo MISS; fi"],
                capture_output=True, text=True, timeout=4
            ).stdout.strip()
            if "SYS" in chk:
                return "/system/xbin/f50y_vinput"
            if "TMP" in chk:
                return VINPUT_REMOTE
            if os.path.isfile(VINPUT_LOCAL):
                subprocess.run([adb, "-s", serial, "push", VINPUT_LOCAL, VINPUT_REMOTE], check=True, timeout=10)
                subprocess.run([adb, "-s", serial, "shell", f"chmod 0755 {VINPUT_REMOTE}"], check=True, timeout=5)
                return VINPUT_REMOTE
        except Exception:
            pass
        return None

    def _ensure_shell(self) -> subprocess.Popen:
        if self._shell_proc is not None and self._shell_proc.poll() is None and self._shell_proc.stdin:
            return self._shell_proc
        adb = self._adb or ai.find_adb()
        serial = self._serial or ai.find_f50y_adb_serial(adb)
        self._adb, self._serial = adb, serial

        vbin = self._ensure_vinput_binary(adb, serial)
        if vbin:
            p = subprocess.Popen(
                [adb, "-s", serial, "shell", f"killall f50y_vinput 2>/dev/null; exec {vbin}"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            ready = False
            assert p.stdout is not None
            for _ in range(8):
                line = p.stdout.readline().decode("utf-8", "replace").strip()
                if not line:
                    break
                if line.startswith("READY"):
                    ready = True
                    break
            if ready and p.poll() is None:
                def _drain(proc: subprocess.Popen):
                    try:
                        assert proc.stdout is not None
                        while proc.stdout.read(256):
                            pass
                    except Exception:
                        pass
                threading.Thread(target=_drain, args=(p,), daemon=True).start()
                self._shell_proc = p
                self._vinput_mode = True
                return p
            try:
                p.kill()
            except Exception:
                pass

        p = subprocess.Popen(
            [adb, "-s", serial, "shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        def _drain_sh(proc: subprocess.Popen):
            try:
                assert proc.stdout is not None
                while proc.stdout.read(256):
                    pass
            except Exception:
                pass
        threading.Thread(target=_drain_sh, args=(p,), daemon=True).start()
        assert p.stdin is not None
        p.stdin.write(
            b"stty -echo 2>/dev/null; "
            b"_kd(){ sendevent /dev/input/$1 1 $2 1; sendevent /dev/input/$1 0 0 0; }\n"
            b"_ku(){ sendevent /dev/input/$1 1 $2 0; sendevent /dev/input/$1 0 0 0; }\n"
        )
        p.stdin.flush()
        time.sleep(0.15)
        self._shell_proc = p
        self._vinput_mode = False
        return p

    def _write_lines(self, lines: bytes) -> None:
        with self._input_lock:
            for attempt in range(2):
                try:
                    p = self._ensure_shell()
                    assert p.stdin is not None
                    p.stdin.write(lines)
                    p.stdin.flush()
                    return
                except Exception:
                    self._close_shell()
                    self._serial = None
                    self._adb = None
                    if attempt == 1:
                        raise

    def send_key(self, name: str, action: str = "tap") -> None:
        key = name.upper().strip()
        if key not in KEYMAP:
            raise ValueError(f"Unknown key {name!r}")
        dev, code = KEYMAP[key]
        act = (action or "tap").lower().strip()
        idx = int(dev.replace("event", ""))
        with self._input_lock:
            p = self._ensure_shell()
            vmode = self._vinput_mode
        if vmode:
            if act == "down":
                payload = f"K {idx} {code} 1\n"
            elif act == "up":
                payload = f"K {idx} {code} 0\n"
            else:
                payload = f"K {idx} {code} 1\nK {idx} {code} 0\n"
        else:
            if act == "down":
                payload = f"_kd {dev} {code}\n"
            elif act == "up":
                payload = f"_ku {dev} {code}\n"
            else:
                payload = f"_kd {dev} {code}\n_ku {dev} {code}\n"
        self._write_lines(payload.encode("ascii"))

    def send_touch(self, x: int, y: int, action: str = "tap") -> None:
        cx = max(0, min(240, int(x)))
        cy = max(0, min(320, int(y)))
        act = (action or "tap").lower().strip()
        with self._input_lock:
            self._ensure_shell()
            if not self._vinput_mode:
                return
        if act == "down":
            self._write_lines(f"T {cx} {cy} 1\n".encode("ascii"))
        elif act == "move":
            self._write_lines(f"T {cx} {cy} 2\n".encode("ascii"))
        elif act == "up":
            self._write_lines(f"T {cx} {cy} 0\n".encode("ascii"))
        else:
            self._write_lines(f"T {cx} {cy} 1\n".encode("ascii"))
            time.sleep(0.05)
            self._write_lines(f"T {cx} {cy} 0\n".encode("ascii"))

    def send_scroll(self, dy: int) -> None:
        with self._input_lock:
            self._ensure_shell()
            if not self._vinput_mode:
                self.send_key("UP" if dy > 0 else "DOWN", "tap")
                return
        y0 = 100 if dy < 0 else 220
        y1 = 220 if dy < 0 else 100
        self._write_lines(f"T 120 {y0} 1\n".encode("ascii"))
        for step in range(1, 5):
            yy = int(y0 + (y1 - y0) * step / 4)
            time.sleep(0.025)
            self._write_lines(f"T 120 {yy} 2\n".encode("ascii"))
        time.sleep(0.025)
        self._write_lines(f"T 120 {y1} 0\n".encode("ascii"))

    def send_mouse(self, dx: int = 0, dy: int = 0, wheel: int = 0, button: int | None = None, action: str = "tap") -> None:
        with self._input_lock:
            self._ensure_shell()
            if not self._vinput_mode:
                return
        cmds = []
        if dx or dy:
            cmds.append(f"M {int(dx)} {int(dy)}\n")
        if wheel:
            cmds.append(f"W {int(wheel)}\n")
        if button is not None:
            b = int(button)
            act = (action or "tap").lower().strip()
            if act == "down":
                cmds.append(f"B {b} 1\n")
            elif act == "up":
                cmds.append(f"B {b} 0\n")
            else:
                cmds.append(f"B {b} 1\nB {b} 0\n")
        if cmds:
            self._write_lines("".join(cmds).encode("ascii"))

    def start(self) -> None:
        self.touch_viewer()
        with self._lock:
            if self._running:
                return
            self._running = True
            self._error = ""
            self._thread = threading.Thread(target=self._run_loop, daemon=True)
            self._thread.start()

    def set_volume(self, delta: int) -> int | None:
        with self._dt_lock:
            dt = self._dt
            root = self._root
            if dt is None or not root or "settingsActor" not in root:
                try:
                    with self._input_lock:
                        self._ensure_shell()
                        vmode = self._vinput_mode
                    if vmode:
                        self._write_lines(f"V {1 if int(delta) >= 0 else -1}\n".encode("ascii"))
                        return self._volume
                except Exception:
                    pass
                try:
                    _, _, temp_dt = ai.connect_devtools(self.local_port)
                    sa = temp_dt.get_root().get("settingsActor")
                    if sa:
                        cur = int(temp_dt.send_cmd(sa, "getSetting", value="audio.volume.content").get("value") or 8)
                        nv = max(0, min(15, cur + int(delta)))
                        for sk in ("audio.volume.content", "audio.volume.notification", "audio.volume.alarm"):
                            temp_dt.send_cmd(sa, "setSetting", name=sk, value=nv)
                        self._volume = nv
                    temp_dt.close()
                except Exception:
                    pass
                return self._volume
            sa = root["settingsActor"]
            cur = self._volume
            if cur is None:
                cur = int(dt.send_cmd(sa, "getSetting", value="audio.volume.content").get("value") or 8)
            nv = max(0, min(15, cur + int(delta)))
            for sk in ("audio.volume.content", "audio.volume.notification", "audio.volume.alarm"):
                dt.send_cmd(sa, "setSetting", name=sk, value=nv)
            self._volume = nv
            return nv

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._cond.notify_all()
        self._close_shell()

    def _wake_and_keep_screen(self, adb: str, serial: str, dt: ai.DevToolsClient, root: dict) -> None:
        try:
            br = subprocess.run(
                [adb, "-s", serial, "shell", "cat /sys/class/leds/lcd-backlight/brightness"],
                capture_output=True, text=True, timeout=4
            ).stdout.strip()
            if br == "0":
                self.send_key("POWER")
                time.sleep(0.35)
        except Exception:
            pass
        try:
            sa = root.get("settingsActor")
            if sa:
                cur = dt.send_cmd(sa, "getSetting", value="screen.timeout").get("value")
                if self._saved_timeout is None and cur is not None:
                    self._saved_timeout = cur
                if cur != 0:
                    dt.send_cmd(sa, "setSetting", name="screen.timeout", value=0)
        except Exception:
            pass

    def _restore_screen_timeout(self, dt: ai.DevToolsClient | None, root: dict | None) -> None:
        if self._saved_timeout is None or dt is None or not root:
            return
        try:
            sa = root.get("settingsActor")
            if sa:
                dt.send_cmd(sa, "setSetting", name="screen.timeout", value=self._saved_timeout)
        except Exception:
            pass
        self._saved_timeout = None

    def _grab_jpeg_socket(self, sock: socket.socket) -> bytes:
        sock.sendall(b"F")
        hdr = b""
        while len(hdr) < 4:
            chunk = sock.recv(4 - len(hdr))
            if not chunk:
                raise EOFError("Fast JPEG cast socket closed")
            hdr += chunk
        n = struct.unpack("<I", hdr)[0]
        if n <= 0 or n > 2_000_000:
            raise ValueError(f"Bad JPEG frame length: {n}")
        buf = bytearray()
        while len(buf) < n:
            chunk = sock.recv(n - len(buf))
            if not chunk:
                raise EOFError("Fast JPEG cast socket truncated")
            buf.extend(chunk)
        return bytes(buf)

    def _run_android_loop(self, adb: str, serial: str) -> None:
        from PIL import Image
        try:
            br = subprocess.run(
                [adb, "-s", serial, "shell", "cat /sys/class/leds/lcd-backlight/brightness"],
                capture_output=True, text=True, timeout=4,
            ).stdout.strip()
            if br == "0":
                self.send_key("POWER")
                time.sleep(0.35)
        except Exception:
            pass
        try:
            with self._input_lock:
                self._ensure_shell()
        except Exception:
            pass

        try:
            subprocess.run([adb, "-s", serial, "shell", "killall screencap 2>/dev/null || true"], capture_output=True, timeout=3)
        except Exception:
            pass
        cap_proc = subprocess.Popen(
            [adb, "-s", serial, "exec-out", "echo $$ ; while screencap; do :; done"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        self._stream_mode = "android_live"
        fps_t0 = time.time()
        fps_cnt = 0
        remote_pid = None
        try:
            assert cap_proc.stdout is not None
            pid_line = cap_proc.stdout.readline().decode("ascii", "ignore").strip()
            if pid_line.isdigit():
                remote_pid = pid_line
            while True:
                with self._lock:
                    if not self._running:
                        break
                if time.time() - self._last_viewer > 15.0:
                    with self._cond:
                        self._running = False
                        self._error = ""
                        self._cond.notify_all()
                    break
                hdr = cap_proc.stdout.read(12)
                if len(hdr) < 12:
                    raise EOFError("Android screencap stream ended")
                w, h, _fmt = struct.unpack("<3I", hdr)
                if not (0 < w <= 1080 and 0 < h <= 1920):
                    raise ValueError(f"Invalid screencap dimensions: {w}x{h}")
                need = w * h * 4
                buf = bytearray()
                while len(buf) < need:
                    chunk = cap_proc.stdout.read(need - len(buf))
                    if not chunk:
                        raise EOFError("Android screencap frame truncated")
                    buf.extend(chunk)
                import io
                out_j = io.BytesIO()
                img = Image.frombytes("RGBA", (w, h), bytes(buf)).convert("RGB")
                if w <= 480:
                    img.save(out_j, format="PNG", compress_level=1)
                    mime_now = "image/png"
                else:
                    img.save(out_j, format="JPEG", quality=92, subsampling=0)
                    mime_now = "image/jpeg"
                frame = out_j.getvalue()
                fps_cnt += 1
                now = time.time()
                dt_win = now - fps_t0
                with self._cond:
                    if dt_win >= 1.0:
                        self._fps = fps_cnt / dt_win
                        fps_t0 = now
                        fps_cnt = 0
                    self._frame = frame
                    self._mime = mime_now
                    self._seq += 1
                    self._error = ""
                    self._cond.notify_all()
        finally:
            if remote_pid:
                try:
                    subprocess.run([adb, "-s", serial, "shell", f"kill -9 {remote_pid} 2>/dev/null; killall screencap 2>/dev/null || true"], capture_output=True, timeout=3)
                except Exception:
                    pass
            try:
                cap_proc.kill()
            except Exception:
                pass

    def _run_loop(self) -> None:
        dt = None
        root = None
        fast_sock = None
        try:
            adb = ai.find_adb()
            serial = ai.find_f50y_adb_serial(adb)
            self._adb, self._serial = adb, serial
            # Auto-detect Android OS (no Gecko debugger-socket, zygote32 present)
            chk = subprocess.run(
                [adb, "-s", serial, "shell", "[ -S /data/local/debugger-socket ] && echo KAI || ([ -x /system/bin/app_process32 ] && echo AND || echo KAI)"],
                capture_output=True, text=True, timeout=4,
            ).stdout.strip()
            if "AND" in chk:
                self._run_android_loop(adb, serial)
                return
            adb, serial, dt = ai.connect_devtools(self.local_port)
            self._adb, self._serial = adb, serial
            root = dt.get_root()
            with self._dt_lock:
                self._dt = dt
                self._root = root
            da = root["deviceActor"]
            self._wake_and_keep_screen(adb, serial, dt, root)
            try:
                sa = root.get("settingsActor")
                if sa:
                    self._volume = int(dt.send_cmd(sa, "getSetting", value="audio.volume.content").get("value") or 8)
            except Exception:
                pass
            # Pre-warm native evdev + uinput helper so the first button press has zero fork delay
            try:
                with self._input_lock:
                    self._ensure_shell()
            except Exception:
                pass

            try:
                subprocess.run([adb, "-s", serial, "forward", "tcp:6046", "tcp:6046"], capture_output=True, timeout=4)
                fast_sock = socket.create_connection(("127.0.0.1", 6046), timeout=3.0)
                fast_sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                self._stream_mode = "fast_jpeg"
            except Exception:
                fast_sock = None
                self._stream_mode = "devtools_png"

            fps_t0 = time.time()
            fps_cnt = 0

            while True:
                with self._lock:
                    if not self._running:
                        break
                if time.time() - self._last_viewer > 15.0:
                    with self._cond:
                        self._running = False
                        self._error = ""
                        self._cond.notify_all()
                    break

                if fast_sock is not None:
                    try:
                        frame = self._grab_jpeg_socket(fast_sock)
                        mime = "image/jpeg"
                    except Exception:
                        try:
                            fast_sock.close()
                        except Exception:
                            pass
                        fast_sock = None
                        self._stream_mode = "devtools_png"
                        continue
                else:
                    ss = dt.send_cmd(da, "screenshotToDataURL")
                    val = ss.get("value")
                    if isinstance(val, str):
                        data_url = val
                    elif isinstance(val, dict) and "actor" in val:
                        actor = val["actor"]
                        data_url = dt.send_cmd(actor, "substring", start=0, end=val["length"])["substring"]
                        try:
                            dt.send_cmd(actor, "release")
                        except Exception:
                            pass
                    else:
                        continue
                    if "," not in data_url:
                        continue
                    frame = base64.b64decode(data_url.split(",", 1)[1])
                    mime = "image/png"
                    # Yield CPU briefly so B2G UI thread handles keys without lag
                    time.sleep(0.03)

                fps_cnt += 1
                now = time.time()
                dt_win = now - fps_t0
                with self._cond:
                    if dt_win >= 1.0:
                        self._fps = fps_cnt / dt_win
                        fps_t0 = now
                        fps_cnt = 0
                    self._frame = frame
                    self._mime = mime
                    self._seq += 1
                    self._error = ""
                    self._cond.notify_all()
                if fast_sock is not None:
                    time.sleep(0.012)
        except Exception as e:
            with self._cond:
                self._error = str(e)
                self._running = False
                self._cond.notify_all()
        finally:
            if fast_sock is not None:
                try:
                    fast_sock.close()
                except Exception:
                    pass
            with self._dt_lock:
                self._dt = None
                self._root = None
            self._restore_screen_timeout(dt, root)
            if dt is not None:
                try:
                    dt.close()
                except Exception:
                    pass
            self._close_shell()
            self._serial = None
            self._adb = None

    def connect_wifi(self, ip: str | None = None) -> dict:
        try:
            from f50y_app_installer import connect_wifi_adb, find_adb, switch_to_wifi_adb
        except ImportError:
            from tools.f50y_app_installer import connect_wifi_adb, find_adb, switch_to_wifi_adb

        adb = find_adb()
        if not adb:
            return {"ok": False, "error": "adb.exe not found"}
        self._adb = adb
        target_ip = (ip or "").strip() or None
        was_running = False
        with self._lock:
            was_running = self._running
        if was_running:
            self.stop()
            if self._thread and self._thread.is_alive():
                self._thread.join(timeout=2.0)
        serial = ""
        err = ""
        if target_ip:
            try:
                serial = connect_wifi_adb(adb, ip=target_ip) or ""
            except Exception as exc:
                err = str(exc)
        if not serial:
            try:
                serial = switch_to_wifi_adb(adb) or ""
            except Exception as exc:
                err = str(exc)
        if not serial:
            try:
                serial = connect_wifi_adb(adb, ip=target_ip) or ""
            except Exception as exc:
                err = str(exc)
        if serial:
            self._close_shell()
            self._serial = serial
            self.set_error("")
            if was_running:
                self.start()
            return {"ok": True, "serial": serial}
        hint = "Plug USB briefly once to enable Wi-Fi ADB (adb tcpip 5555), or toggle Wi-Fi ADB on phone"
        msg = f"{err}. {hint}" if err else hint
        self.set_error(msg)
        return {
            "ok": False,
            "error": msg,
        }


STANDALONE_HTML = r"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#0d1117">
<title>F50Y Cast - Screen Mirror & Remote</title>
<style>
  *, *::before, *::after { box-sizing:border-box; -webkit-tap-highlight-color:transparent; -webkit-user-select:none; user-select:none; -webkit-touch-callout:none; }
  html, body { margin:0; padding:0; width:100%; height:100%; background:#0d1117; color:#e6edf3; font-family:Segoe UI, system-ui, sans-serif; touch-action:none; }
  .app { width:100%; min-height:100dvh; padding:12px; display:flex; gap:16px; justify-content:center; align-items:flex-start; flex-wrap:wrap; }
  .panel { background:#161b22; border:1px solid #30363d; border-radius:12px; padding:10px; }
  .left-col { display:flex; flex-direction:column; gap:6px; }
  .topbar { display:flex; gap:5px; align-items:center; flex-wrap:wrap; }
  .screen-wrap { position:relative; width:300px; height:400px; display:flex; align-items:center; justify-content:center; overflow:hidden; }
  #stage { position:relative; width:300px; height:400px; border:2px solid #238636; border-radius:8px; overflow:hidden; background:#000; cursor:crosshair; touch-action:none; }
  #scr { width:100%; height:100%; display:block; image-rendering:pixelated; pointer-events:none; }
  #cur { display:none; position:absolute; width:18px; height:18px; margin:-9px 0 0 -9px; border:2px solid #00f5d4; border-radius:50%; background:rgba(0,245,212,0.22); box-shadow:0 0 8px #00f5d4; pointer-events:none; }
  #cur::after { content:''; position:absolute; left:50%; top:50%; width:4px; height:4px; margin:-2px 0 0 -2px; border-radius:50%; background:#fff; }
  body.mouse-mode #cur { display:block; }
  .meta { font-family:Consolas, monospace; font-size:11px; color:#8b949e; display:flex; justify-content:space-between; gap:6px; }
  .mode-tabs { display:flex; gap:4px; margin-bottom:6px; }
  .mode-tabs button { flex:1; padding:5px 4px; font-size:11px; }
  .mode-tabs button.active { background:#1f6feb; border-color:#58a6ff; }
  .kpad { display:grid; grid-template-columns:repeat(3, 86px); gap:6px; }
  .joy-pane { display:none; gap:10px; align-items:center; justify-content:space-between; }
  .joy-pane.active { display:flex; }
  .kpad-grid-wrap { display:none; }
  .kpad-grid-wrap.active { display:block; }
  .joy-base { position:relative; width:136px; height:136px; border-radius:50%; background:radial-gradient(circle, #1f2937 0%, #0d1117 75%); border:2px solid #30363d; touch-action:none; flex-shrink:0; }
  .joy-knob { position:absolute; left:50%; top:50%; width:52px; height:52px; margin:-26px 0 0 -26px; border-radius:50%; background:linear-gradient(145deg, #0ea5e9, #0f766e); border:2px solid #5eead4; box-shadow:0 4px 12px rgba(0,0,0,0.6); pointer-events:none; }
  .joy-btns { display:grid; grid-template-columns:repeat(2, 1fr); gap:5px; flex:1; }
  .joy-btns button { padding:9px 4px; font-size:12px; }
  button { background:#21262d; color:#e6edf3; border:1px solid #30363d; border-radius:8px; padding:8px 6px; font-weight:700; cursor:pointer; font-size:13px; touch-action:none; }
  button:hover { background:#30363d; }
  button.held, button:active { background:#238636 !important; border-color:#3fb950 !important; }
  .pri { background:#1f6feb; border-color:#388bfd; }
  .ok { background:#0f766e; border-color:#14b8a6; }
  .red { background:#991b1b; border-color:#ef4444; }
  .grn { background:#166534; border-color:#22c55e; }
  .sm { padding:5px 7px; font-size:11px; }
  .kb-lbl { font-size:11px; margin-left:auto; }
  #floatExit { display:none; position:fixed; top:10px; right:10px; z-index:99; background:rgba(22,27,34,0.82); backdrop-filter:blur(6px); padding:4px; border-radius:8px; }

  body.screen-only .app { padding:0; height:100dvh; overflow:hidden; }
  body.screen-only .left-col { width:100vw; height:100dvh; border:0; border-radius:0; padding:4px; gap:4px; }
  body.screen-only .topbar, body.screen-only .meta, body.screen-only .kpad-panel { display:none; }
  body.screen-only .screen-wrap { width:100%; height:100%; flex:1; }
  body.screen-only #floatExit { display:flex; gap:6px; }

  @media (max-width: 760px) {
    html, body { height:100dvh; overflow:hidden; }
    .app { height:100dvh; min-height:0; padding:5px; flex-direction:column; flex-wrap:nowrap; gap:5px; align-items:stretch; }
    .left-col { flex:1 1 0; min-height:0; padding:5px; gap:3px; border-radius:10px; }
    .topbar { flex:0 0 auto; gap:4px; flex-wrap:nowrap; }
    .topbar button { padding:5px 6px; font-size:11px; white-space:nowrap; }
    .kb-lbl { display:none; }
    .screen-wrap { flex:1 1 0; min-height:0; width:100%; height:auto; }
    .meta { flex:0 0 auto; font-size:10px; }
    .kpad-panel { flex:0 0 auto; width:100%; padding:6px; border-radius:10px; }
    .mode-tabs { margin-bottom:4px; }
    .kpad { grid-template-columns:repeat(3, 1fr); gap:4px; }
    .kpad button { padding:6px 2px; font-size:12px; min-height:30px; border-radius:6px; }
    .joy-base { width:124px; height:124px; }
    .joy-knob { width:46px; height:46px; margin:-23px 0 0 -23px; }
  }
</style>
</head>
<body oncontextmenu="return false;">
<div id="floatExit">
  <button class="sm" onclick="toggleScreenOnly()">⌨ Pad</button>
  <button class="sm" onclick="toggleFullscreen()">✕ Exit Full</button>
</div>
<div class="app">
  <div class="panel left-col">
    <div class="topbar">
      <button class="pri" onclick="startCast()">▶ Cast</button>
      <button onclick="stopCast()">■ Stop</button>
      <button id="wifiBtn" onclick="goWifi()" title="Switch/Connect Wi-Fi ADB">📶 Wi-Fi</button>
      <button data-key="POWER" title="Wake/Sleep">⏻</button>
      <button onclick="vol(-1)" title="Volume Down">🔉</button>
      <button onclick="vol(1)" title="Volume Up">🔊</button>
      <button onclick="toggleFullscreen()" id="fsBtn" title="Fullscreen Mode">⛶ Full</button>
      <button onclick="toggleScreenOnly()" title="Screen Only">📱 Fit</button>
      <a href="/edl" style="text-decoration:none;"><button type="button" title="EDL Dump & Logs">🛠 EDL</button></a>
      <label class="kb-lbl"><input type="checkbox" id="kb" checked> Keys</label>
    </div>
    <div class="screen-wrap" id="screenWrap">
      <div id="stage">
        <img id="scr" alt="Tap Cast to mirror F50Y" draggable="false">
        <div id="cur"></div>
      </div>
    </div>
    <div class="meta"><span id="st">Idle</span><span id="volLbl"></span><span id="fps">0 FPS</span></div>
  </div>
  <div class="panel kpad-panel">
    <div class="mode-tabs">
      <button id="mPad" class="active" onclick="setMode('pad')">⌨ Pad</button>
      <button id="mMouse" onclick="setMode('mouse')">🕹 Mouse</button>
      <button id="mDpad" onclick="setMode('dpad')">🎮 D-Pad</button>
    </div>
    <div id="panePad" class="kpad-grid-wrap active">
      <div class="kpad">
        <button data-key="SOFT_LEFT">Soft L</button><button data-key="UP">▲ Up</button><button data-key="SOFT_RIGHT">Soft R</button>
        <button data-key="LEFT">◀ Left</button><button class="ok" data-key="OK">OK</button><button data-key="RIGHT">Right ▶</button>
        <button data-key="CALL" class="grn">📞 Call</button><button data-key="DOWN">▼ Down</button><button class="red" data-key="BACK">✕ Back</button>
        <button data-key="1">1</button><button data-key="2">2 abc</button><button data-key="3">3 def</button>
        <button data-key="4">4 ghi</button><button data-key="5">5 jkl</button><button data-key="6">6 mno</button>
        <button data-key="7">7 pqrs</button><button data-key="8">8 tuv</button><button data-key="9">9 wxyz</button>
        <button data-key="STAR">*</button><button data-key="0">0</button><button data-key="POUND">#</button>
      </div>
    </div>
    <div id="paneMouse" class="joy-pane">
      <div class="joy-base" id="joyMouse"><div class="joy-knob" id="knobMouse"></div></div>
      <div class="joy-btns">
        <button class="pri" id="btnLClick">L Click (Hold)</button>
        <button class="ok" onclick="rClick()">R Click (Menu)</button>
        <button onclick="scrollByDir(100)">▲ Scroll</button>
        <button onclick="scrollByDir(-100)">▼ Scroll</button>
        <button data-key="OK">OK</button>
        <button class="red" data-key="BACK">Back</button>
      </div>
    </div>
    <div id="paneDpad" class="joy-pane">
      <div class="joy-base" id="joyDpad"><div class="joy-knob" id="knobDpad"></div></div>
      <div class="joy-btns">
        <button class="ok" data-key="OK" style="grid-column:span 2;padding:13px;">OK (Hold)</button>
        <button data-key="SOFT_LEFT">Soft Left</button>
        <button data-key="SOFT_RIGHT">Soft Right</button>
        <button class="grn" data-key="CALL">📞 Call</button>
        <button class="red" data-key="BACK">✕ Back</button>
      </div>
    </div>
  </div>
</div>
<script>
const KEY_BIND = {
  ArrowUp:'UP', ArrowDown:'DOWN', ArrowLeft:'LEFT', ArrowRight:'RIGHT',
  Enter:'OK', '[':'SOFT_LEFT', F1:'SOFT_LEFT', ']':'SOFT_RIGHT', F2:'SOFT_RIGHT',
  Backspace:'BACK', Escape:'BACK', Home:'BACK', '*':'STAR', '#':'POUND',
  '0':'0','1':'1','2':'2','3':'3','4':'4','5':'5','6':'6','7':'7','8':'8','9':'9'
};
let curMode = 'pad';
let mx = 120, my = 160;
let dpadHeld = null;

function post(url, data) {
  return fetch(url, { method:'POST', keepalive:true, body:JSON.stringify(data || {}) }).catch(()=>{});
}
function postKey(name, action) { return post('/cast/key', {key:name, action:action||'tap'}); }
function postTouch(x, y, action) { return post('/cast/touch', {x:Math.round(x), y:Math.round(y), action:action||'tap'}); }
function scrollByDir(dy) { return post('/cast/scroll', {dy:dy}); }
function vol(delta) {
  post('/cast/volume', {delta:delta}).then(r=>r&&r.json&&r.json()).then(d=>{ if(d&&d.vol!==undefined) volLbl.textContent='Vol '+d.vol; }).catch(()=>{});
}
function rClick() { post('/cast/mouse', {button:1, action:'tap'}); postKey('SOFT_RIGHT', 'tap'); }

function fitStage() {
  const r = screenWrap.getBoundingClientRect();
  if (r.width < 10 || r.height < 10) return;
  const s = Math.min(r.width / 240, r.height / 320);
  stage.style.width = Math.max(40, Math.floor(240 * s)) + 'px';
  stage.style.height = Math.max(40, Math.floor(320 * s)) + 'px';
  updateCursorEl();
}
function updateCursorEl() {
  cur.style.left = (mx / 240 * 100) + '%';
  cur.style.top = (my / 320 * 100) + '%';
}
new ResizeObserver(fitStage).observe(screenWrap);
window.addEventListener('resize', fitStage);

function setMode(m) {
  curMode = m;
  document.body.classList.toggle('mouse-mode', m === 'mouse');
  mPad.classList.toggle('active', m === 'pad');
  mMouse.classList.toggle('active', m === 'mouse');
  mDpad.classList.toggle('active', m === 'dpad');
  panePad.classList.toggle('active', m === 'pad');
  paneMouse.classList.toggle('active', m === 'mouse');
  paneDpad.classList.toggle('active', m === 'dpad');
  if (dpadHeld) { postKey(dpadHeld, 'up'); dpadHeld = null; }
  setTimeout(fitStage, 30);
}

// Bind true press-and-hold (pointerdown -> down, pointerup/cancel -> up) with zero text selection
document.querySelectorAll('button[data-key]').forEach(btn => {
  const key = btn.getAttribute('data-key');
  let held = false;
  btn.addEventListener('pointerdown', e => {
    e.preventDefault();
    try { btn.setPointerCapture(e.pointerId); } catch (_) {}
    if (!held) { held = true; btn.classList.add('held'); postKey(key, 'down'); }
  });
  function rel(e) {
    if (!held) return;
    held = false; btn.classList.remove('held'); postKey(key, 'up');
  }
  btn.addEventListener('pointerup', rel);
  btn.addEventListener('pointercancel', rel);
  btn.addEventListener('lostpointercapture', rel);
});

// Left-click hold button in Mouse Joystick mode (controls touch hold at cursor mx,my)
let lClickHeld = false;
btnLClick.addEventListener('pointerdown', e => {
  e.preventDefault();
  try { btnLClick.setPointerCapture(e.pointerId); } catch (_) {}
  lClickHeld = true; btnLClick.classList.add('held');
  postTouch(mx, my, 'down');
});
function relLClick() {
  if (!lClickHeld) return;
  lClickHeld = false; btnLClick.classList.remove('held');
  postTouch(mx, my, 'up');
}
btnLClick.addEventListener('pointerup', relLClick);
btnLClick.addEventListener('pointercancel', relLClick);
btnLClick.addEventListener('lostpointercapture', relLClick);

// Direct touchscreen + mouse pointer on #stage (zero black margins, 1:1 coordinate touch!)
let stageDown = false, lastTouchSent = 0;
function stageCoords(e) {
  const r = stage.getBoundingClientRect();
  return [
    Math.max(0, Math.min(240, ((e.clientX - r.left) / r.width) * 240)),
    Math.max(0, Math.min(320, ((e.clientY - r.top) / r.height) * 320))
  ];
}
stage.addEventListener('pointerdown', e => {
  e.preventDefault();
  if (e.button === 2) { rClick(); return; }
  try { stage.setPointerCapture(e.pointerId); } catch (_) {}
  const [x, y] = stageCoords(e);
  mx = x; my = y; updateCursorEl();
  stageDown = true;
  postTouch(mx, my, 'down');
});
stage.addEventListener('pointermove', e => {
  const [x, y] = stageCoords(e);
  if (curMode === 'mouse' || stageDown) { mx = x; my = y; updateCursorEl(); }
  if (stageDown) {
    const now = performance.now();
    if (now - lastTouchSent > 28) { lastTouchSent = now; postTouch(mx, my, 'move'); }
  }
});
function relStage(e) {
  if (!stageDown) return;
  stageDown = false;
  const [x, y] = stageCoords(e);
  mx = x; my = y; updateCursorEl();
  postTouch(mx, my, 'up');
}
stage.addEventListener('pointerup', relStage);
stage.addEventListener('pointercancel', relStage);
stage.addEventListener('lostpointercapture', relStage);
stage.addEventListener('wheel', e => { e.preventDefault(); scrollByDir(e.deltaY > 0 ? -100 : 100); }, {passive:false});

// Virtual Analog Joystick helper
function makeJoystick(base, knob, onVec, onEnd) {
  let active = false, vx = 0, vy = 0;
  function upd(e) {
    const r = base.getBoundingClientRect();
    const maxR = (r.width / 2) - 18;
    let dx = e.clientX - (r.left + r.width / 2);
    let dy = e.clientY - (r.top + r.height / 2);
    const dist = Math.hypot(dx, dy);
    if (dist > maxR) { dx = dx / dist * maxR; dy = dy / dist * maxR; }
    knob.style.transform = `translate(${dx}px, ${dy}px)`;
    vx = dx / maxR; vy = dy / maxR;
    onVec(vx, vy);
  }
  base.addEventListener('pointerdown', e => {
    e.preventDefault();
    try { base.setPointerCapture(e.pointerId); } catch (_) {}
    active = true; upd(e);
  });
  base.addEventListener('pointermove', e => { if (active) upd(e); });
  function end() {
    if (!active) return;
    active = false; vx = 0; vy = 0;
    knob.style.transform = 'translate(0px, 0px)';
    onEnd();
  }
  base.addEventListener('pointerup', end);
  base.addEventListener('pointercancel', end);
  base.addEventListener('lostpointercapture', end);
  return () => [vx, vy, active];
}

let jmx = 0, jmy = 0, jMouseActive = false;
makeJoystick(joyMouse, knobMouse, (x, y) => { jmx = x; jmy = y; jMouseActive = true; }, () => { jmx = 0; jmy = 0; jMouseActive = false; });
(function tickMouseJoy() {
  if (curMode === 'mouse' && jMouseActive && (Math.abs(jmx) > 0.12 || Math.abs(jmy) > 0.12)) {
    mx = Math.max(0, Math.min(240, mx + jmx * 4.5));
    my = Math.max(0, Math.min(320, my + jmy * 4.5));
    updateCursorEl();
    if (lClickHeld) postTouch(mx, my, 'move');
  }
  requestAnimationFrame(tickMouseJoy);
})();

makeJoystick(joyDpad, knobDpad, (x, y) => {
  let next = null;
  if (Math.hypot(x, y) > 0.28) {
    next = Math.abs(x) > Math.abs(y) ? (x > 0 ? 'RIGHT' : 'LEFT') : (y > 0 ? 'DOWN' : 'UP');
  }
  if (next !== dpadHeld) {
    if (dpadHeld) postKey(dpadHeld, 'up');
    if (next) postKey(next, 'down');
    dpadHeld = next;
  }
}, () => {
  if (dpadHeld) { postKey(dpadHeld, 'up'); dpadHeld = null; }
});

let wantCast = true;
let lastRetryAt = 0;
function startCast(){
  wantCast = true;
  lastRetryAt = Date.now();
  scr.src='/cast.mjpg?t='+Date.now();
  fetch('/cast/start',{method:'POST'}).catch(()=>{});
  setTimeout(fitStage, 50);
}
function stopCast(){
  wantCast = false;
  fetch('/cast/stop',{method:'POST'}).catch(()=>{});
  scr.removeAttribute('src');
}
scr.addEventListener('error', ()=>{
  if(!wantCast) return;
  if(Date.now() - lastRetryAt > 1800){
    setTimeout(()=>{ if(wantCast) startCast(); }, 900);
  }
});
async function goWifi(){
  const b = document.getElementById('wifiBtn');
  if(b){ b.disabled = true; b.textContent = '⏳ Wi-Fi...'; }
  try{
    const r = await fetch('/cast/wifi',{method:'POST',headers:{'Content-Type':'application/json'},body:'{}'});
    const d = await r.json();
    if(d.ok){
      if(b) b.textContent = '📶 ' + (d.serial||'Wi-Fi').split(':')[0];
      startCast();
    }else{
      if(b) b.textContent = '📶 Wi-Fi';
      alert('Wi-Fi ADB failed: ' + (d.error || 'Unknown error'));
    }
  }catch(e){
    if(b) b.textContent = '📶 Wi-Fi';
    alert('Wi-Fi request failed: ' + e);
  }finally{
    if(b) b.disabled = false;
  }
}
function toggleScreenOnly(){ document.body.classList.toggle('screen-only'); setTimeout(fitStage, 30); }
async function toggleFullscreen(){
  try {
    if (!document.fullscreenElement) {
      await (document.documentElement.requestFullscreen ? document.documentElement.requestFullscreen() : document.body.webkitRequestFullscreen());
    } else {
      await document.exitFullscreen();
    }
  } catch(e) { toggleScreenOnly(); }
  setTimeout(fitStage, 80);
}
document.addEventListener('fullscreenchange', ()=>{ fsBtn.textContent = document.fullscreenElement ? '⛶ Exit' : '⛶ Full'; setTimeout(fitStage, 60); });

const kbHeld = new Set();
window.addEventListener('keydown', e=>{
  if(!kb.checked) return;
  const mapped=KEY_BIND[e.key];
  if(mapped){ e.preventDefault(); if(!kbHeld.has(mapped)){ kbHeld.add(mapped); postKey(mapped, 'down'); } }
});
window.addEventListener('keyup', e=>{
  const mapped=KEY_BIND[e.key];
  if(mapped && kbHeld.has(mapped)){ e.preventDefault(); kbHeld.delete(mapped); postKey(mapped, 'up'); }
});

setInterval(async ()=>{
  try{
    const d=await (await fetch('/cast/status')).json();
    st.textContent=d.error?('ERR: '+d.error):(d.casting?((d.mode==='fast_jpeg'?'Live ':'Slow ')+(d.serial||'connecting...')):'Stopped');
    if(d.vol!==null && d.vol!==undefined) volLbl.textContent='Vol '+d.vol+'/15';
    fps.textContent=d.fps+' FPS';
    const b=document.getElementById('wifiBtn');
    if(b && !b.disabled && d.serial && d.serial.indexOf(':')!==-1){
      b.textContent='📶 '+d.serial.split(':')[0];
    }
    if(wantCast && (!d.casting || (d.has_frame && (!scr.complete || scr.naturalWidth===0)))){
      if(Date.now() - lastRetryAt > 2200) startCast();
    }
  }catch(e){}
}, 1000);
fitStage();
startCast();
</script>
</body>
</html>
"""


def _nodelay(handler: BaseHTTPRequestHandler) -> None:
    try:
        handler.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    except Exception:
        pass


def handle_cast_get(handler: BaseHTTPRequestHandler, cast: F50YCastSession) -> bool:
    path = handler.path.split("?", 1)[0]
    if path in ("/cast", "/"):
        _nodelay(handler)
        body = STANDALONE_HTML.encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(body)))
        handler.end_headers()
        handler.wfile.write(body)
        return True
    if path == "/cast/status":
        body = json.dumps(cast.status()).encode("utf-8")
        handler.send_response(200)
        handler.send_header("Content-Type", "application/json")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        handler.wfile.write(body)
        return True
    if path in ("/cast/frame.png", "/cast/frame"):
        _nodelay(handler)
        frame, mime = cast.latest_frame()
        if not frame:
            handler.send_error(503, "No frame captured yet")
            return True
        handler.send_response(200)
        handler.send_header("Content-Type", mime)
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(frame)))
        handler.end_headers()
        handler.wfile.write(frame)
        return True
    if path == "/cast.mjpg":
        _nodelay(handler)
        cast.start()
        handler.send_response(200)
        handler.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        seq = 0
        try:
            while cast.status()["casting"] or seq == 0:
                seq, frame, mime = cast.wait_next_frame(seq, timeout=2.0)
                if not frame:
                    if not cast.status()["casting"]:
                        break
                    continue
                hdr = f"--frame\r\nContent-Type: {mime}\r\nContent-Length: {len(frame)}\r\n\r\n".encode("ascii")
                handler.wfile.write(hdr + frame + b"\r\n")
                handler.wfile.flush()
        except Exception:
            pass
        return True
    return False


def handle_cast_post(handler: BaseHTTPRequestHandler, cast: F50YCastSession, raw: bytes) -> bool:
    path = handler.path.split("?", 1)[0]
    _nodelay(handler)
    if path == "/cast/start":
        cast.start()
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b"ok")
        return True
    if path == "/cast/stop":
        cast.stop()
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b"ok")
        return True
    try:
        if path == "/cast/key":
            data = json.loads(raw.decode("utf-8"))
            cast.send_key(data["key"], data.get("action", "tap"))
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(b"ok")
            return True
        if path == "/cast/touch":
            data = json.loads(raw.decode("utf-8"))
            cast.send_touch(data["x"], data["y"], data.get("action", "tap"))
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(b"ok")
            return True
        if path == "/cast/scroll":
            data = json.loads(raw.decode("utf-8"))
            cast.send_scroll(int(data.get("dy", -100)))
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(b"ok")
            return True
        if path == "/cast/volume":
            data = json.loads(raw.decode("utf-8"))
            nv = cast.set_volume(int(data.get("delta", 1)))
            body = json.dumps({"vol": nv}).encode("utf-8")
            handler.send_response(200)
            handler.send_header("Content-Type", "application/json")
            handler.end_headers()
            handler.wfile.write(body)
            return True
        if path == "/cast/wifi":
            data = json.loads(raw.decode("utf-8") or "{}")
            res = cast.connect_wifi(data.get("ip"))
            body = json.dumps(res).encode("utf-8")
            handler.send_response(200 if res.get("ok") else 400)
            handler.send_header("Content-Type", "application/json")
            handler.end_headers()
            handler.wfile.write(body)
            return True
        if path == "/cast/mouse":
            data = json.loads(raw.decode("utf-8"))
            cast.send_mouse(data.get("dx", 0), data.get("dy", 0), data.get("wheel", 0), data.get("button"), data.get("action", "tap"))
            handler.send_response(200)
            handler.end_headers()
            handler.wfile.write(b"ok")
            return True
    except Exception as exc:
        cast.set_error(str(exc))
        body = json.dumps({"ok": False, "error": str(exc)}).encode("utf-8")
        handler.send_response(503)
        handler.send_header("Content-Type", "application/json")
        handler.end_headers()
        handler.wfile.write(body)
        return True
    return False


def get_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except Exception:
        pass
    finally:
        s.close()
    return "127.0.0.1"


def main() -> None:
    ap = argparse.ArgumentParser(description="Standalone F50Y Cast server (scrcpy alternative)")
    ap.add_argument("--host", default="0.0.0.0", help="Bind address (default 0.0.0.0 for phone/LAN access)")
    ap.add_argument("--port", type=int, default=8766)
    ap.add_argument("--no-browser", action="store_true")
    args = ap.parse_args()

    cast = F50YCastSession()

    class CastHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_GET(self):
            if self.path == "/" or self.path.startswith("/index"):
                self.path = "/cast"
            if not handle_cast_get(self, cast):
                self.send_error(404)

        def do_POST(self):
            n = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(n) if n > 0 else b"{}"
            if not handle_cast_post(self, cast, raw):
                self.send_error(404)

    srv = ThreadingHTTPServer((args.host, args.port), CastHandler)
    lan_ip = get_lan_ip()
    local_url = f"http://127.0.0.1:{args.port}/cast"
    lan_url = f"http://{lan_ip}:{args.port}/cast"
    print(f"Serving F50Y Cast on {local_url} (Phone/LAN: {lan_url})", flush=True)
    if not args.no_browser:
        webbrowser.open(local_url)
    srv.serve_forever()


if __name__ == "__main__":
    main()
