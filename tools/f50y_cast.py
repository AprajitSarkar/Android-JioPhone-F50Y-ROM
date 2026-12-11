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


class F50YCastSession:
    def __init__(self, local_port: int = 6045):
        self.local_port = local_port
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._running = False
        self._thread: threading.Thread | None = None
        self._shell_proc: subprocess.Popen | None = None
        self._adb: str | None = None
        self._serial: str | None = None
        self._frame: bytes = b""
        self._seq = 0
        self._fps = 0.0
        self._error: str = ""
        self._saved_timeout: int | float | None = None

    def status(self) -> dict:
        with self._lock:
            return {
                "casting": self._running,
                "serial": self._serial,
                "seq": self._seq,
                "fps": round(self._fps, 1),
                "has_frame": bool(self._frame),
                "error": self._error,
            }

    def latest_frame(self) -> bytes:
        with self._lock:
            return self._frame

    def wait_next_frame(self, last_seq: int, timeout: float = 2.0) -> tuple[int, bytes]:
        with self._cond:
            if not self._running:
                return last_seq, b""
            if self._seq == last_seq:
                self._cond.wait(timeout=timeout)
            return self._seq, self._frame

    def _close_shell(self) -> None:
        p = self._shell_proc
        self._shell_proc = None
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass

    def _ensure_shell(self) -> subprocess.Popen:
        if self._shell_proc is not None and self._shell_proc.poll() is None and self._shell_proc.stdin:
            return self._shell_proc
        adb = self._adb or ai.find_adb()
        serial = self._serial or ai.find_f50y_adb_serial(adb)
        self._adb, self._serial = adb, serial
        p = subprocess.Popen(
            [adb, "-s", serial, "shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        # Drain PTY output continuously so interactive mksh buffer never blocks
        def _drain(proc: subprocess.Popen):
            try:
                assert proc.stdout is not None
                while proc.stdout.read(256):
                    pass
            except Exception:
                pass
        threading.Thread(target=_drain, args=(p,), daemon=True).start()
        assert p.stdin is not None
        p.stdin.write(
            b"stty -echo 2>/dev/null; "
            b"_k(){ sendevent /dev/input/$1 1 $2 1; sendevent /dev/input/$1 0 0 0; "
            b"sendevent /dev/input/$1 1 $2 0; sendevent /dev/input/$1 0 0 0; }\n"
        )
        p.stdin.flush()
        time.sleep(0.15)
        self._shell_proc = p
        return p

    def send_key(self, name: str) -> None:
        key = name.upper().strip()
        if key not in KEYMAP:
            raise ValueError(f"Unknown key {name!r}")
        dev, code = KEYMAP[key]
        cmd = f"_k {dev} {code}\n".encode("ascii")
        for attempt in range(2):
            try:
                p = self._ensure_shell()
                assert p.stdin is not None
                p.stdin.write(cmd)
                p.stdin.flush()
                return
            except Exception:
                self._close_shell()
                if attempt == 1:
                    raise

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._error = ""
            self._thread = threading.Thread(target=self._run_loop, daemon=True)
            self._thread.start()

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

    def _run_loop(self) -> None:
        dt = None
        root = None
        fps_t0 = time.time()
        fps_cnt = 0
        try:
            adb, serial, dt = ai.connect_devtools(self.local_port)
            self._adb, self._serial = adb, serial
            root = dt.get_root()
            da = root["deviceActor"]
            self._wake_and_keep_screen(adb, serial, dt, root)
            fps_t0 = time.time()
            fps_cnt = 0

            while True:
                with self._lock:
                    if not self._running:
                        break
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
                png = base64.b64decode(data_url.split(",", 1)[1])
                fps_cnt += 1
                now = time.time()
                dt_win = now - fps_t0
                with self._cond:
                    if dt_win >= 1.0:
                        self._fps = fps_cnt / dt_win
                        fps_t0 = now
                        fps_cnt = 0
                    self._frame = png
                    self._seq += 1
                    self._error = ""
                    self._cond.notify_all()
        except Exception as e:
            with self._cond:
                self._error = str(e)
                self._running = False
                self._cond.notify_all()
        finally:
            self._restore_screen_timeout(dt, root)
            if dt is not None:
                try:
                    dt.close()
                except Exception:
                    pass
            self._close_shell()


STANDALONE_HTML = r"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no, viewport-fit=cover">
<meta name="mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#0d1117">
<title>F50Y Cast - Screen Mirror & Remote</title>
<style>
  * { box-sizing:border-box; -webkit-tap-highlight-color:transparent; }
  html, body { margin:0; padding:0; width:100%; height:100%; background:#0d1117; color:#e6edf3; font-family:Segoe UI, system-ui, sans-serif; touch-action:manipulation; user-select:none; }
  .app { width:100%; min-height:100dvh; padding:14px; display:flex; gap:18px; justify-content:center; align-items:flex-start; flex-wrap:wrap; }
  .panel { background:#161b22; border:1px solid #30363d; border-radius:14px; padding:12px; }
  .left-col { display:flex; flex-direction:column; gap:8px; }
  .topbar { display:flex; gap:6px; align-items:center; flex-wrap:wrap; }
  .screen-wrap { position:relative; width:300px; height:400px; background:#000; border:2px solid #238636; border-radius:10px; overflow:hidden; cursor:pointer; display:flex; align-items:center; justify-content:center; }
  #scr { width:100%; height:100%; max-width:100%; max-height:100%; object-fit:contain; image-rendering:pixelated; display:block; }
  .meta { font-family:Consolas, monospace; font-size:11px; color:#8b949e; display:flex; justify-content:space-between; }
  .kpad { display:grid; grid-template-columns:repeat(3, 86px); gap:6px; }
  button { background:#21262d; color:#e6edf3; border:1px solid #30363d; border-radius:8px; padding:9px 6px; font-weight:700; cursor:pointer; font-size:13px; touch-action:manipulation; }
  button:hover { background:#30363d; }
  button:active { background:#238636; }
  .pri { background:#1f6feb; border-color:#388bfd; }
  .ok { background:#0f766e; border-color:#14b8a6; }
  .red { background:#991b1b; border-color:#ef4444; }
  .grn { background:#166534; border-color:#22c55e; }
  .sm { padding:6px 8px; font-size:11px; }
  .kb-lbl { font-size:11px; margin-left:auto; }
  #floatExit { display:none; position:fixed; top:10px; right:10px; z-index:99; background:rgba(22,27,34,0.82); backdrop-filter:blur(6px); }

  /* Full-screen / Screen-Only fit mode (works inside Chrome fullscreen and standalone) */
  body.screen-only .app { padding:0; height:100dvh; overflow:hidden; }
  body.screen-only .left-col { width:100vw; height:100dvh; border:0; border-radius:0; padding:4px; gap:4px; }
  body.screen-only .topbar, body.screen-only .meta, body.screen-only .kpad-panel { display:none; }
  body.screen-only .screen-wrap { width:100%; height:100%; flex:1; border:0; border-radius:0; }
  body.screen-only #scr { width:100%; height:100%; max-width:100%; max-height:100%; }
  body.screen-only #floatExit { display:flex; gap:6px; }

  /* Mobile viewport lock: entire F50Y LCD + complete keypad ALWAYS fit inside 100dvh with zero scroll */
  @media (max-width: 760px) {
    html, body { height:100dvh; overflow:hidden; }
    .app { height:100dvh; min-height:0; padding:6px; flex-direction:column; flex-wrap:nowrap; gap:6px; align-items:stretch; }
    .left-col { flex:1 1 0; min-height:0; padding:6px; gap:4px; border-radius:10px; }
    .topbar { flex:0 0 auto; gap:4px; flex-wrap:nowrap; }
    .topbar button { padding:5px 7px; font-size:11px; white-space:nowrap; }
    .kb-lbl { display:none; }
    .screen-wrap { flex:1 1 0; min-height:0; width:100%; height:auto; border-width:2px; border-radius:8px; }
    #scr { width:100%; height:100%; max-width:100%; max-height:100%; }
    .meta { flex:0 0 auto; font-size:10px; }
    .kpad-panel { flex:0 0 auto; width:100%; padding:6px; border-radius:10px; }
    .kpad-title { display:none; }
    .kpad { grid-template-columns:repeat(3, 1fr); gap:4px; }
    .kpad button { padding:6px 2px; font-size:12px; min-height:30px; border-radius:6px; }
  }
</style>
</head>
<body>
<div id="floatExit">
  <button class="sm" onclick="toggleScreenOnly()">⌨ Keypad</button>
  <button class="sm" onclick="toggleFullscreen()">✕ Exit Full</button>
</div>
<div class="app">
  <div class="panel left-col">
    <div class="topbar">
      <button class="pri" onclick="startCast()">▶ Cast</button>
      <button onclick="stopCast()">■ Stop</button>
      <button onclick="k('POWER')" title="Wake or Sleep display">⏻</button>
      <button onclick="toggleFullscreen()" id="fsBtn" title="Fullscreen Mode">⛶ Full</button>
      <button onclick="toggleScreenOnly()" title="Hide Keypad / Screen Only">📱 Fit</button>
      <label class="kb-lbl"><input type="checkbox" id="kb" checked> Keys</label>
    </div>
    <div class="screen-wrap" onclick="screenClick(event)" title="Tap top=Up, center=OK, bottom left/mid/right=Softkeys">
      <img id="scr" alt="Tap Cast to mirror F50Y">
    </div>
    <div class="meta"><span id="st">Idle</span><span id="fps">0 FPS</span></div>
  </div>
  <div class="panel kpad-panel">
    <div class="kpad-title" style="font-weight:700;margin-bottom:6px;">F50Y Remote Keypad</div>
    <div class="kpad">
      <button onclick="k('SOFT_LEFT')">Soft L</button><button onclick="k('UP')">▲ Up</button><button onclick="k('SOFT_RIGHT')">Soft R</button>
      <button onclick="k('LEFT')">◀ Left</button><button class="ok" onclick="k('OK')">OK</button><button onclick="k('RIGHT')">Right ▶</button>
      <button onclick="k('CALL')" class="grn">📞 Call</button><button onclick="k('DOWN')">▼ Down</button><button class="red" onclick="k('BACK')">✕ Back</button>
      <button onclick="k('1')">1</button><button onclick="k('2')">2 abc</button><button onclick="k('3')">3 def</button>
      <button onclick="k('4')">4 ghi</button><button onclick="k('5')">5 jkl</button><button onclick="k('6')">6 mno</button>
      <button onclick="k('7')">7 pqrs</button><button onclick="k('8')">8 tuv</button><button onclick="k('9')">9 wxyz</button>
      <button onclick="k('STAR')">*</button><button onclick="k('0')">0</button><button onclick="k('POUND')">#</button>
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
async function k(name){ await fetch('/cast/key',{method:'POST',body:JSON.stringify({key:name})}); }
function startCast(){ scr.src='/cast.mjpg?t='+Date.now(); fetch('/cast/start',{method:'POST'}); }
function stopCast(){ fetch('/cast/stop',{method:'POST'}); scr.removeAttribute('src'); }
function toggleScreenOnly(){ document.body.classList.toggle('screen-only'); }
async function toggleFullscreen(){
  try {
    if (!document.fullscreenElement) {
      await (document.documentElement.requestFullscreen ? document.documentElement.requestFullscreen() : document.body.webkitRequestFullscreen());
    } else {
      await document.exitFullscreen();
    }
  } catch(e) {
    toggleScreenOnly();
  }
}
document.addEventListener('fullscreenchange', ()=>{
  fsBtn.textContent = document.fullscreenElement ? '⛶ Exit' : '⛶ Full';
});
function screenClick(e){
  const r=e.currentTarget.getBoundingClientRect(), x=(e.clientX-r.left)/r.width, y=(e.clientY-r.top)/r.height;
  if(y>0.85){ k(x<0.33?'SOFT_LEFT':(x>0.67?'SOFT_RIGHT':'OK')); }
  else if(y<0.22){ k('UP'); }
  else if(y>0.70){ k('DOWN'); }
  else if(x<0.25){ k('LEFT'); }
  else if(x>0.75){ k('RIGHT'); }
  else { k('OK'); }
}
window.addEventListener('keydown', e=>{
  if(!kb.checked) return;
  const mapped=KEY_BIND[e.key];
  if(mapped){ e.preventDefault(); k(mapped); }
});
setInterval(async ()=>{
  try{
    const d=await (await fetch('/cast/status')).json();
    st.textContent=d.error?('ERR: '+d.error):(d.casting?'Casting '+(d.serial||''):'Stopped');
    fps.textContent=d.fps+' FPS';
  }catch(e){}
}, 1000);
startCast();
</script>
</body>
</html>
"""


def handle_cast_get(handler: BaseHTTPRequestHandler, cast: F50YCastSession) -> bool:
    path = handler.path.split("?", 1)[0]
    if path == "/cast":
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
    if path == "/cast/frame.png":
        frame = cast.latest_frame()
        if not frame:
            handler.send_error(503, "No frame captured yet")
            return True
        handler.send_response(200)
        handler.send_header("Content-Type", "image/png")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("Content-Length", str(len(frame)))
        handler.end_headers()
        handler.wfile.write(frame)
        return True
    if path == "/cast.mjpg":
        cast.start()
        handler.send_response(200)
        handler.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        handler.send_header("Cache-Control", "no-store")
        handler.end_headers()
        seq = 0
        try:
            while cast.status()["casting"] or seq == 0:
                seq, frame = cast.wait_next_frame(seq, timeout=2.0)
                if not frame:
                    if not cast.status()["casting"]:
                        break
                    continue
                hdr = f"--frame\r\nContent-Type: image/png\r\nContent-Length: {len(frame)}\r\n\r\n".encode("ascii")
                handler.wfile.write(hdr + frame + b"\r\n")
                handler.wfile.flush()
        except Exception:
            pass
        return True
    return False


def handle_cast_post(handler: BaseHTTPRequestHandler, cast: F50YCastSession, raw: bytes) -> bool:
    path = handler.path.split("?", 1)[0]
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
    if path == "/cast/key":
        data = json.loads(raw.decode("utf-8"))
        cast.send_key(data["key"])
        handler.send_response(200)
        handler.end_headers()
        handler.wfile.write(b"ok")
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
