#!/usr/bin/env python3
"""
Local Web Live USB & EDL 9008 Monitor for LYF F50Y (http://127.0.0.1:8765).
Reuses scan_f50y_usb() from f50y_gui.py and auto-runs f50y_edl.py on 9008 connect.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from f50y_gui import BACKUP_DIR, EDL_SCRIPT, KEY_BACKUP_FILES, scan_f50y_usb
from f50y_cast import F50YCastSession, get_lan_ip, handle_cast_get, handle_cast_post

LOCK = threading.Lock()
AUTO_DUMP = True
INCLUDE_SYSTEM = False
LAST_STATE = None
DUMP_PROC = None
DUMPED_THIS_CONN = False
LOGS: list[str] = []
CAST = F50YCastSession()


def add_log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    with LOCK:
        LOGS.append(f"[{ts}] {msg}")
        if len(LOGS) > 200:
            del LOGS[: len(LOGS) - 200]


def trigger_dump(port: str | None) -> None:
    global DUMP_PROC, DUMPED_THIS_CONN
    with LOCK:
        if DUMP_PROC is not None and DUMP_PROC.poll() is None:
            return
        mode = "ALL_OS" if INCLUDE_SYSTEM else "CORE"
        DUMPED_THIS_CONN = True
    cmd = [sys.executable, "-u", EDL_SCRIPT]
    if port:
        cmd += ["--port", port]
    cmd += ["dump", mode]
    add_log("Starting: " + " ".join(cmd))

    def _run():
        global DUMP_PROC
        try:
            p = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, creationflags=0x08000000
            )
            with LOCK:
                DUMP_PROC = p
            for line in p.stdout:
                add_log(line.rstrip("\r\n"))
            rc = p.wait()
            add_log("=== BACKUP COMPLETE (code=0) ===" if rc == 0 else f"=== Backup stopped (code={rc}) ===")
        except Exception as e:
            add_log(f"ERROR: {e}")

    threading.Thread(target=_run, daemon=True).start()


def monitor_loop() -> None:
    global LAST_STATE, DUMPED_THIS_CONN
    add_log("Live USB monitor started. Watch banner while adjusting cable.")
    while True:
        state, title, sub, com = scan_f50y_usb()
        with LOCK:
            prev = LAST_STATE
            if state != LAST_STATE:
                LAST_STATE = state
            auto = AUTO_DUMP
            already = DUMPED_THIS_CONN
            if state != "9008":
                DUMPED_THIS_CONN = False
        if state != prev:
            add_log(f"USB STATE -> {title}")
        if state == "9008" and com and auto and not already:
            trigger_dump(com)
        time.sleep(0.35)


HTML = r"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LYF F50Y Live USB & EDL Monitor</title>
<style>
  body { margin:0; font-family: Segoe UI, system-ui, sans-serif; background:#14161a; color:#e6edf3; padding:16px; }
  .banner { border-radius:12px; padding:18px 20px; margin-bottom:14px; transition:background 0.15s; }
  .title { font-size:26px; font-weight:800; }
  .sub { font-family:Consolas, monospace; font-size:13px; margin-top:6px; white-space:pre-line; opacity:.95; }
  .bar { display:flex; gap:16px; align-items:center; flex-wrap:wrap; margin-bottom:12px; }
  button { background:#1f6feb; color:#fff; border:0; border-radius:8px; padding:8px 16px; font-weight:700; cursor:pointer; }
  button:hover { background:#388bfd; }
  .grid { display:grid; grid-template-columns:repeat(4, minmax(150px, 1fr)); gap:8px; margin-bottom:14px; }
  .card { background:#1c2026; border-radius:8px; padding:8px 10px; font-family:Consolas, monospace; font-size:12px; color:#8b949e; }
  .ok { background:#132a1c; color:#3fb950; font-weight:700; }
  .part { background:#2b2312; color:#d29922; }
  pre { background:#0d1117; border:1px solid #30363d; border-radius:8px; padding:12px; height:290px; overflow:auto; font-size:12px; margin:0; }
</style>
</head>
<body>
  <div id="banner" class="banner" style="background:#3a3f4b">
    <div id="title" class="title">SCANNING USB...</div>
    <div id="sub" class="sub"></div>
  </div>
  <div class="bar">
    <label><input type="checkbox" id="auto" checked onchange="setCfg()"> Auto-Dump CORE on 9008 connect</label>
    <label><input type="checkbox" id="sys" onchange="setCfg()"> Include 800MB system.img</label>
    <button onclick="dumpNow()">Dump Now</button>
    <a href="/" style="text-decoration:none;"><button type="button" style="background:#7c3aed">📱 Live Cast (/)</button></a>
  </div>
  <div id="castBox" style="display:none;background:#161b22;border:1px solid #30363d;border-radius:10px;padding:12px;margin-bottom:14px;gap:14px;align-items:flex-start;flex-wrap:wrap;">
    <div>
      <img id="castImg" style="width:240px;height:320px;background:#000;border:2px solid #238636;border-radius:8px;image-rendering:pixelated;display:block;cursor:pointer;" onclick="screenClick(event)" title="Click screen edges=D-pad, center=OK, bottom=Softkeys">
      <div style="font-family:Consolas,monospace;font-size:11px;color:#8b949e;margin-top:4px;display:flex;justify-content:space-between;"><span id="castSt">Stopped</span><span id="castFps">0 FPS</span></div>
    </div>
    <div>
      <div style="font-size:13px;font-weight:700;margin-bottom:6px;">Mouse & Keyboard Control <label style="font-weight:400;margin-left:8px;"><input type="checkbox" id="kbOn" checked> PC Keys</label></div>
      <div style="display:grid;grid-template-columns:repeat(3,74px);gap:6px;">
        <button onclick="ck('SOFT_LEFT')">Soft L</button><button onclick="ck('UP')">▲</button><button onclick="ck('SOFT_RIGHT')">Soft R</button>
        <button onclick="ck('LEFT')">◀</button><button style="background:#0f766e" onclick="ck('OK')">OK</button><button onclick="ck('RIGHT')">▶</button>
        <button style="background:#166534" onclick="ck('CALL')">Call</button><button onclick="ck('DOWN')">▼</button><button style="background:#991b1b" onclick="ck('BACK')">Back</button>
        <button onclick="ck('STAR')">*</button><button onclick="ck('0')">0</button><button onclick="ck('POUND')">#</button>
        <button onclick="ck('1')">1</button><button onclick="ck('2')">2</button><button onclick="ck('3')">3</button>
        <button onclick="ck('4')">4</button><button onclick="ck('5')">5</button><button onclick="ck('6')">6</button>
        <button onclick="ck('7')">7</button><button onclick="ck('8')">8</button><button onclick="ck('9')">9</button>
      </div>
    </div>
  </div>
  <div id="grid" class="grid"></div>
  <pre id="logs"></pre>
<script>
const COLORS = {
  "9008":"#1b7f37", "900E":"#b85d00", "FB":"#1f6feb", "ADB":"#0f766e",
  "BAD":"#b42318", "WARN":"#9e6a03", "OTHER":"#4b5563", "NONE":"#262b33", "ERR":"#7f1d1d"
};
const KB_MAP = {
  ArrowUp:'UP', ArrowDown:'DOWN', ArrowLeft:'LEFT', ArrowRight:'RIGHT',
  Enter:'OK', '[':'SOFT_LEFT', F1:'SOFT_LEFT', ']':'SOFT_RIGHT', F2:'SOFT_RIGHT',
  Backspace:'BACK', Escape:'BACK', Home:'BACK', '*':'STAR', '#':'POUND',
  '0':'0','1':'1','2':'2','3':'3','4':'4','5':'5','6':'6','7':'7','8':'8','9':'9'
};
let castingOn = false;
async function ck(name){ await fetch('/cast/key',{method:'POST',body:JSON.stringify({key:name})}); }
function screenClick(e){
  const r=e.currentTarget.getBoundingClientRect(), x=(e.clientX-r.left)/r.width, y=(e.clientY-r.top)/r.height;
  if(y>0.85) ck(x<0.33?'SOFT_LEFT':(x>0.67?'SOFT_RIGHT':'OK'));
  else if(y<0.22) ck('UP'); else if(y>0.70) ck('DOWN');
  else if(x<0.25) ck('LEFT'); else if(x>0.75) ck('RIGHT'); else ck('OK');
}
async function toggleCast(){
  castingOn = !castingOn;
  castBox.style.display = castingOn ? 'flex' : 'none';
  castBtn.textContent = castingOn ? '■ Stop Cast' : '▶ Cast Screen';
  if(castingOn){ castImg.src='/cast.mjpg?t='+Date.now(); await fetch('/cast/start',{method:'POST'}); }
  else { await fetch('/cast/stop',{method:'POST'}); castImg.removeAttribute('src'); }
}
window.addEventListener('keydown', e=>{
  if(!castingOn || !kbOn.checked) return;
  const m=KB_MAP[e.key];
  if(m){ e.preventDefault(); ck(m); }
});
async function setCfg(){
  await fetch('/cfg', {method:'POST', body:JSON.stringify({auto:auto.checked, sys:sys.checked})});
}
async function dumpNow(){
  await fetch('/dump', {method:'POST'});
}
async function poll(){
  try{
    const r = await fetch('/status');
    const d = await r.json();
    banner.style.background = COLORS[d.state] || '#262b33';
    title.textContent = d.title;
    sub.textContent = d.sub;
    auto.checked = d.auto;
    sys.checked = d.sys;
    grid.innerHTML = d.files.map(f => `<div class="card ${f.cls}">${f.label}</div>`).join('');
    if (d.cast) {
      castSt.textContent = d.cast.error ? ('ERR: '+d.cast.error) : (d.cast.casting ? 'Live '+d.cast.serial : 'Stopped');
      castFps.textContent = d.cast.fps + ' FPS';
    }
    const atBottom = logs.scrollHeight - logs.scrollTop - logs.clientHeight < 30;
    logs.textContent = d.logs.join('\n');
    if (atBottom) logs.scrollTop = logs.scrollHeight;
  } catch(e){}
  setTimeout(poll, 350);
}
poll();
</script>
</body>
</html>
"""


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        return

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in ("/edl", "/monitor"):
            body = HTML.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if handle_cast_get(self, CAST):
            return
        if path.startswith("/index"):
            self.path = "/"
            if handle_cast_get(self, CAST):
                return
        elif self.path == "/status":
            state, title, sub, com = scan_f50y_usb()
            files = []
            for fname, expected in KEY_BACKUP_FILES:
                p = os.path.join(BACKUP_DIR, fname)
                if os.path.exists(p):
                    sz = os.path.getsize(p)
                    if sz == expected:
                        files.append({"cls": "ok", "label": f"OK {fname}"})
                    else:
                        pct = (sz * 100) // expected if expected else 0
                        files.append({"cls": "part", "label": f"{pct}% {fname}"})
                else:
                    files.append({"cls": "", "label": f"-- {fname}"})
            with LOCK:
                payload = {
                    "state": state, "title": title, "sub": sub, "com": com,
                    "auto": AUTO_DUMP, "sys": INCLUDE_SYSTEM,
                    "cast": CAST.status(),
                    "files": files, "logs": list(LOGS),
                }
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_error(404)

    def do_POST(self):
        global AUTO_DUMP, INCLUDE_SYSTEM
        n = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(n) if n > 0 else b"{}"
        if handle_cast_post(self, CAST, raw):
            return
        if self.path == "/cfg":
            data = json.loads(raw.decode("utf-8"))
            with LOCK:
                AUTO_DUMP = bool(data.get("auto", AUTO_DUMP))
                INCLUDE_SYSTEM = bool(data.get("sys", INCLUDE_SYSTEM))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        elif self.path == "/dump":
            _, _, _, com = scan_f50y_usb()
            trigger_dump(com)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        else:
            self.send_error(404)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="LYF F50Y Web Monitor & Live Cast")
    ap.add_argument("--host", default="0.0.0.0", help="Bind address (default 0.0.0.0 for phone/LAN access)")
    ap.add_argument("--port", type=int, default=8765)
    args = ap.parse_args()
    threading.Thread(target=monitor_loop, daemon=True).start()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    lan_ip = get_lan_ip()
    print(f"Serving F50Y Web Monitor on http://127.0.0.1:{args.port} (Phone/LAN: http://{lan_ip}:{args.port}/cast)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
