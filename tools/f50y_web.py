#!/usr/bin/env python3
"""
Local Web Live USB, Persistent Auto-Resume EDL Queue & Live Cast Server for LYF F50Y (http://127.0.0.1:8765).
- Monitors USB / EDL 9008 / Fastboot / ADB / Code 43 every 0.35s via Windows SetupAPI.
- Executes queued EDL tasks from custom/edl_queue.json automatically on 9008 connect,
  pauses cleanly on cable disconnect, and auto-resumes on reconnect with zero timeouts.
- Captures ADB boot telemetry automatically whenever F50Y ADB comes online.
"""

from contextlib import redirect_stdout
import datetime
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import os
import re
import struct
import subprocess
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import f50y_app_installer as ai
from f50y_cast import F50YCastSession, get_lan_ip, handle_cast_get, handle_cast_post
import f50y_edl as edl
from f50y_gui import BACKUP_DIR, EDL_SCRIPT, KEY_BACKUP_FILES, ROOT_DIR, scan_f50y_usb

CUSTOM_DIR = os.path.join(ROOT_DIR, "custom")
QUEUE_FILE = os.path.join(CUSTOM_DIR, "edl_queue.json")
ADB_DIAG_FILE = os.path.join(CUSTOM_DIR, "last_adb_diag.txt")
EDL_DIAG_FILE = os.path.join(CUSTOM_DIR, "edl_diag_dump.txt")
_ADB_DIAG_RUNNING = False

LOCK = threading.Lock()
AUTO_DUMP = False
INCLUDE_SYSTEM = False
LAST_STATE = None
DUMP_PROC = None
DUMPED_THIS_CONN = False
LOGS: list[str] = []
CAST = F50YCastSession()
JOB_STATE: dict = {"status": "IDLE", "title": "No active EDL task", "message": "", "steps": []}
_LAST_ADB_SERIAL_DIAG: str | None = None
_LAST_PCT_LOGGED: int = -1

_PROG_RE = re.compile(r"\[([^\]]+)\]\s+(\d+)/(\d+)\s+MB\s+\((\d+)%\)\s+([\d.]+)\s+MB/s")


def add_log(msg: str) -> None:
    ts = time.strftime("%H:%M:%S")
    with LOCK:
        LOGS.append(f"[{ts}] {msg}")
        if len(LOGS) > 300:
            del LOGS[: len(LOGS) - 300]


def _save_queue_locked() -> None:
    os.makedirs(CUSTOM_DIR, exist_ok=True)
    tmp = QUEUE_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(JOB_STATE, f, indent=2)
    os.replace(tmp, QUEUE_FILE)


def load_queue() -> None:
    global JOB_STATE
    if not os.path.isfile(QUEUE_FILE):
        return
    try:
        with open(QUEUE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and "steps" in data:
            with LOCK:
                JOB_STATE = data
                if JOB_STATE.get("status") == "RUNNING":
                    JOB_STATE["status"] = "PAUSED_DISCONNECT"
                    JOB_STATE["message"] = "Resuming automatically when EDL 9008 connects..."
                for st in JOB_STATE.get("steps", []):
                    if not st.get("done"):
                        st["phase"] = "Waiting 9008"
                _save_queue_locked()
    except Exception as e:
        add_log(f"Queue load error: {e}")


def set_queue_job(title: str, steps: list[dict], job_id: str | None = None) -> dict:
    global JOB_STATE
    norm_steps = []
    for i, s in enumerate(steps):
        path = s.get("path", "")
        tot = s.get("total_bytes") or (os.path.getsize(path) if path and os.path.isfile(path) else 0)
        norm_steps.append({
            "id": s.get("id") or f"step_{i+1}",
            "label": s.get("label") or f"{s.get('op', 'flash')} {s.get('part', '')}".strip(),
            "op": s.get("op", "flash"),
            "part": s.get("part", ""),
            "path": path,
            "verify": bool(s.get("verify", True)),
            "reset_after": bool(s.get("reset_after", False)),
            "done": False,
            "pct": 0,
            "done_bytes": 0,
            "total_bytes": tot,
            "mbps": 0.0,
            "phase": "Pending",
        })
    with LOCK:
        JOB_STATE = {
            "job_id": job_id or f"job_{int(time.time())}",
            "title": title,
            "status": "WAITING_9008" if norm_steps else "IDLE",
            "message": "Waiting for EDL 9008 connection (auto-starts & auto-resumes on cable connect)...",
            "steps": norm_steps,
        }
        _save_queue_locked()
        snap = json.loads(json.dumps(JOB_STATE))
    add_log(f"QUEUED JOB: {title} ({len(norm_steps)} steps)")
    return snap


def make_preset_job(preset: str) -> dict:
    if preset == "android_boot":
        boot_p = os.path.join(CUSTOM_DIR, "boot_android.img")
        if not os.path.isfile(boot_p):
            raise FileNotFoundError(f"Missing {boot_p}")
        return set_queue_job(
            "Flash Android 6.0.1 Boot Fix (Permissive + ADB)",
            [{
                "id": "flash_boot",
                "label": "Flash boot_android.img -> boot",
                "op": "flash",
                "part": "boot",
                "path": boot_p,
                "verify": True,
                "reset_after": True,
            }],
            job_id="android_boot",
        )
    if preset == "restore_kaios":
        b_p = os.path.join(BACKUP_DIR, "boot.img")
        s_p = os.path.join(BACKUP_DIR, "system.img")
        if not os.path.isfile(b_p) or not os.path.isfile(s_p):
            raise FileNotFoundError("Missing stock backup/boot.img or backup/system.img")
        return set_queue_job(
            "Restore Stock KaiOS (boot + system)",
            [
                {"id": "boot", "label": "Restore boot.img -> boot", "op": "flash", "part": "boot", "path": b_p, "verify": True, "reset_after": False},
                {"id": "system", "label": "Restore system.img -> system", "op": "flash", "part": "system", "path": s_p, "verify": True, "reset_after": True},
            ],
            job_id="restore_kaios",
        )
    raise ValueError(f"Unknown preset: {preset}")


class _ProgressStream(io.TextIOBase):
    """Captures f50y_edl stdout lines/carriage-returns to update live progress bar & web log."""

    def __init__(self, step_idx: int):
        self.step_idx = step_idx
        self.buf = ""

    def write(self, s: str) -> int:
        global _LAST_PCT_LOGGED
        self.buf += s
        while "\n" in self.buf or "\r" in self.buf:
            n_idx = self.buf.find("\n")
            r_idx = self.buf.find("\r")
            cut = min(x for x in (n_idx, r_idx) if x >= 0)
            line = self.buf[:cut].strip()
            self.buf = self.buf[cut + 1 :]
            if not line:
                continue
            m = _PROG_RE.search(line)
            if m:
                pct = int(m.group(4))
                mbps = float(m.group(5))
                with LOCK:
                    st = JOB_STATE["steps"][self.step_idx]
                    st["pct"] = pct
                    st["mbps"] = mbps
                    st["done_bytes"] = int(st["total_bytes"] * pct / 100) if st["total_bytes"] else 0
                    st["phase"] = f"Flashing {pct}% @ {mbps:.2f} MB/s"
                if pct // 20 != _LAST_PCT_LOGGED // 20 or pct == 100:
                    _LAST_PCT_LOGGED = pct
                    add_log(line)
            else:
                add_log(line)
        return len(s)

    def flush(self) -> None:
        pass


def _inspect_ext4_partition(fh, start_sec: int, name: str) -> list[str]:
    """Read /cache or /userdata directory listings & boot logs directly over Firehose."""
    lines: list[str] = []
    sb = fh.read_sectors_mem(start_sec, 8)
    magic = struct.unpack_from("<H", sb, 1024 + 0x38)[0]
    if magic != 0xEF53:
        return [f"[{name}] not ext4 (magic={hex(magic)})"]
    inodes_cnt, blocks_cnt = struct.unpack_from("<II", sb, 1024)
    free_blks, free_inos = struct.unpack_from("<II", sb, 1024 + 0x0C)
    blk_sz = 1024 << struct.unpack_from("<I", sb, 1024 + 0x18)[0]
    inodes_per_grp = struct.unpack_from("<I", sb, 1024 + 0x28)[0]
    mtime, wtime = struct.unpack_from("<II", sb, 1024 + 0x2C)
    state, _ = struct.unpack_from("<HH", sb, 1024 + 0x3A)
    inode_size = struct.unpack_from("<H", sb, 1024 + 0x58)[0]
    desc_size = struct.unpack_from("<H", sb, 1024 + 0xFE)[0] or 32
    fmt_ts = lambda t: datetime.datetime.fromtimestamp(t).strftime("%Y-%m-%d %H:%M:%S") if t else "0"
    lines.append(
        f"[{name}] blk={blk_sz} free_blks={free_blks}/{blocks_cnt} state={state} mtime={fmt_ts(mtime)} wtime={fmt_ts(wtime)}"
    )

    sec_per_blk = blk_sz // fh.sector_size
    gdt_blk = 1 if blk_sz > 1024 else 2
    gdt_cache: dict[int, bytes] = {}

    def read_blk(bnum: int, count: int = 1) -> bytes:
        return fh.read_sectors_mem(start_sec + bnum * sec_per_blk, count * sec_per_blk)

    def read_inode(ino: int) -> bytes:
        grp = (ino - 1) // inodes_per_grp
        idx = (ino - 1) % inodes_per_grp
        gd_blk = gdt_blk + (grp * desc_size) // blk_sz
        gd_off = (grp * desc_size) % blk_sz
        if gd_blk not in gdt_cache:
            gdt_cache[gd_blk] = read_blk(gd_blk)
        itab_lo = struct.unpack_from("<I", gdt_cache[gd_blk], gd_off + 8)[0]
        byte_off = idx * inode_size
        blk = read_blk(itab_lo + byte_off // blk_sz)
        in_blk = byte_off % blk_sz
        return blk[in_blk : in_blk + inode_size]

    def read_inode_data(ib: bytes, max_bytes: int = 131072) -> bytes:
        sz = min(struct.unpack_from("<I", ib, 4)[0], max_bytes)
        flags = struct.unpack_from("<I", ib, 0x20)[0]
        raw_blk = ib[0x28 : 0x28 + 60]
        if flags & 0x80000:
            eh_magic, eh_entries, _, _, eh_depth = struct.unpack_from("<HHHHI", raw_blk, 0)
            if eh_magic != 0xF30A or eh_depth != 0:
                return b""
            out = bytearray()
            for i in range(eh_entries):
                _, ee_len, ee_hi, ee_lo = struct.unpack_from("<IHHI", raw_blk, 12 + i * 12)
                if ee_len > 32768:
                    continue
                phys = (ee_hi << 32) | ee_lo
                out.extend(read_blk(phys, min(ee_len, max(1, (max_bytes + blk_sz - 1) // blk_sz))))
                if len(out) >= sz:
                    break
            return bytes(out[:sz])
        return b""

    def list_dir(ino: int) -> dict[str, int]:
        data = read_inode_data(read_inode(ino))
        entries: dict[str, int] = {}
        off = 0
        while off + 8 <= len(data):
            e_ino, rec_len, name_len, _ = struct.unpack_from("<IHBB", data, off)
            if rec_len < 8:
                break
            if e_ino and name_len:
                nm = data[off + 8 : off + 8 + name_len].decode("utf-8", "replace")
                if nm not in (".", ".."):
                    entries[nm] = e_ino
            off += rec_len
        return entries

    root = list_dir(2)
    lines.append(f"[/{name}]: {sorted(root.keys())}")
    if name == "cache":
        for fn in ("f50y_boot.log", "v7_stage.log", "v7_dmesg.txt"):
            if fn in root:
                txt = read_inode_data(read_inode(root[fn]), 65536).decode("utf-8", "replace")
                lines.append(f"=== /cache/{fn} ({len(txt)} B) ===")
                lines.extend(txt.splitlines()[:120])
        if "recovery" in root:
            rdir = list_dir(root["recovery"])
            lines.append(f"[/cache/recovery]: {sorted(rdir.keys())}")
            if "last_log" in rdir:
                txt = read_inode_data(read_inode(rdir["last_log"]), 65536).decode("utf-8", "replace")
                lines.append(f"=== /cache/recovery/last_log tail ===")
                lines.extend(txt.splitlines()[-25:])
    elif name == "userdata":
        for sub in ("property", "tombstones", "anr", "local", "system"):
            if sub in root:
                d = list_dir(root[sub])
                lines.append(f"[/data/{sub}]: {sorted(d.keys())[:30]}")
                if sub == "property" and "persist.sys.usb.config" in d:
                    val = read_inode_data(read_inode(d["persist.sys.usb.config"]), 256)
                    lines.append(f"[/data/property/persist.sys.usb.config] = {val!r}")
    return lines


def _run_queue_job(port: str) -> None:
    global _LAST_PCT_LOGGED
    with LOCK:
        JOB_STATE["status"] = "RUNNING"
        JOB_STATE["message"] = f"Connected on {port} — executing..."
        steps = list(JOB_STATE.get("steps", []))
        _save_queue_locked()

    add_log(f"=== AUTO-RESUME WORKER connected on {port} ===")
    ser = None
    try:
        ser, fh = edl.connect_firehose(port, 0.0, edl.DEFAULT_PROG)
        fh.get_storage_info()
        gpt = {p["name"].lower(): p for p in edl.parse_gpt(fh.read_sectors_mem(0, 34))}

        for idx, step in enumerate(steps):
            with LOCK:
                cur = JOB_STATE["steps"][idx]
                if cur.get("done"):
                    continue
                cur["phase"] = "Starting..."
                _save_queue_locked()

            op = cur["op"]
            if op == "flash":
                part = cur["part"].lower()
                if part in edl.PROTECTED_PARTITIONS:
                    raise RuntimeError(f"Refusing write to protected partition '{part}'")
                pinfo = gpt[part]
                payload = open(cur["path"], "rb").read()
                if len(payload) > pinfo["bytes"]:
                    raise RuntimeError(f"Image too large for {part}: {len(payload)} > {pinfo['bytes']}")
                n_sec = (len(payload) + fh.sector_size - 1) // fh.sector_size
                with LOCK:
                    JOB_STATE["message"] = f"Flashing {cur['label']} ({len(payload) // 1048576} MB)..."
                    JOB_STATE["steps"][idx]["total_bytes"] = len(payload)
                    JOB_STATE["steps"][idx]["phase"] = "Flashing..."
                    _LAST_PCT_LOGGED = -1
                    _save_queue_locked()
                add_log(f"Flashing {os.path.basename(cur['path'])} ({len(payload):,} B = {n_sec} sectors) -> {part}")

                stream = _ProgressStream(idx)
                with redirect_stdout(stream):
                    sha = fh.program_bytes(pinfo["start"], payload, label=part)
                    if cur.get("verify", True):
                        with LOCK:
                            JOB_STATE["steps"][idx]["phase"] = "Verifying SHA-256..."
                            JOB_STATE["message"] = f"Verifying SHA-256 readback for {part}..."
                        fh.verify_sectors_sha256(pinfo["start"], n_sec, sha)

                with LOCK:
                    JOB_STATE["steps"][idx].update({
                        "done": True, "pct": 100, "done_bytes": len(payload),
                        "phase": f"Verified ({sha[:10]}...)",
                    })
                    _save_queue_locked()
                add_log(f"[STEP OK] {part} verified SHA-256={sha}")

                if cur.get("reset_after"):
                    add_log("Sending Firehose power reset...")
                    fh.reset_device()
            elif op == "diag":
                with LOCK:
                    JOB_STATE["message"] = "Reading /cache & /userdata diagnostics over Firehose..."
                    JOB_STATE["steps"][idx]["phase"] = "Reading /cache & /data..."
                    _save_queue_locked()
                add_log("Inspecting misc, /cache & /userdata via EDL Firehose...")
                diag_lines: list[str] = []
                if "misc" in gpt:
                    misc = fh.read_sectors_mem(gpt["misc"]["start"], 2)
                    diag_lines.append(f"[misc] {misc[:64].rstrip(b'\\x00')!r}")
                for pnm in ("cache", "userdata"):
                    if pnm in gpt:
                        diag_lines.extend(_inspect_ext4_partition(fh, gpt[pnm]["start"], pnm))
                os.makedirs(CUSTOM_DIR, exist_ok=True)
                with open(EDL_DIAG_FILE, "w", encoding="utf-8") as df:
                    df.write("\n".join(diag_lines) + "\n")
                for dl in diag_lines[:24]:
                    add_log(f"DIAG: {dl[:180]}")
                if len(diag_lines) > 24:
                    add_log(f"DIAG: ... ({len(diag_lines)} total lines saved to custom/edl_diag_dump.txt)")
                with LOCK:
                    JOB_STATE["steps"][idx].update({"done": True, "pct": 100, "phase": f"Saved ({len(diag_lines)} lines)"})
                    _save_queue_locked()
            else:
                add_log(f"Skipping unknown step op: {op}")
                with LOCK:
                    JOB_STATE["steps"][idx]["done"] = True
                    JOB_STATE["steps"][idx]["pct"] = 100
                    JOB_STATE["steps"][idx]["phase"] = "Done"
                    _save_queue_locked()

        with LOCK:
            JOB_STATE["status"] = "COMPLETE"
            JOB_STATE["message"] = "All queued EDL steps completed & verified!"
            _save_queue_locked()
        add_log("=== QUEUED JOB COMPLETE ===")
    except Exception as e:
        msg = str(e)
        add_log(f"=== PAUSED (disconnected/interrupted): {msg} ===")
        with LOCK:
            if JOB_STATE.get("status") != "IDLE":
                JOB_STATE["status"] = "PAUSED_DISCONNECT"
                JOB_STATE["message"] = f"Paused on disconnect ({msg}) — will auto-resume when EDL 9008 reconnects!"
                for st in JOB_STATE.get("steps", []):
                    if not st.get("done"):
                        st["phase"] = "Paused — waiting 9008"
                _save_queue_locked()
    finally:
        if ser is not None:
            try:
                ser.close()
            except Exception:
                pass


def _capture_adb_diag_once() -> None:
    global _LAST_ADB_SERIAL_DIAG, _ADB_DIAG_RUNNING
    try:
        adb = ai.find_adb()
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=3).stdout
        ready_serial = None
        for ln in out.splitlines():
            if "1d75a6af" in ln and "\tdevice" in ln:
                ready_serial = ln.split()[0]
                break
        if not ready_serial:
            _LAST_ADB_SERIAL_DIAG = None
            return
        if ready_serial == _LAST_ADB_SERIAL_DIAG or _ADB_DIAG_RUNNING:
            return
        _LAST_ADB_SERIAL_DIAG = ready_serial
        _ADB_DIAG_RUNNING = True
        add_log(f"ADB ONLINE ({ready_serial}) — running async boot telemetry...")

        def _bg():
            global _ADB_DIAG_RUNNING
            try:
                cmd = (
                    "echo HI_ADB; id; getenforce; getprop sys.usb.config; getprop sys.boot_completed; "
                    "getprop init.svc.surfaceflinger; getprop init.svc.bootanim; getprop init.svc.zygote; "
                    "ps | head -n 40; echo '--- /cache/f50y_boot.log ---'; cat /cache/f50y_boot.log 2>/dev/null; "
                    "echo '--- pstore ---'; cat /sys/fs/pstore/console-ramoops 2>/dev/null | tail -n 60; "
                    "echo '--- dmesg tail ---'; dmesg | tail -n 50"
                )
                r = subprocess.run([adb, "-s", ready_serial, "shell", cmd], capture_output=True, text=True, timeout=8)
                os.makedirs(CUSTOM_DIR, exist_ok=True)
                with open(ADB_DIAG_FILE, "w", encoding="utf-8") as f:
                    f.write(r.stdout + "\n" + r.stderr)
                summary = " | ".join(l.strip() for l in r.stdout.splitlines()[:7] if l.strip())
                add_log(f"ADB DIAG SAVED ({len(r.stdout)} B): {summary[:220]}")
            except Exception as ex:
                add_log(f"ADB DIAG ERROR: {ex}")
            finally:
                _ADB_DIAG_RUNNING = False

        threading.Thread(target=_bg, daemon=True).start()
    except Exception as ex:
        add_log(f"ADB POLL ERROR: {ex}")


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
    load_queue()
    add_log("Live USB + Auto-Resume EDL Worker started. Watch banner, progress bar & logs below.")
    worker_thread: threading.Thread | None = None
    last_adb_chk = 0.0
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
            jstat = JOB_STATE.get("status", "IDLE")
            has_pending = any(not s.get("done") for s in JOB_STATE.get("steps", []))

        if state != prev:
            add_log(f"USB STATE -> {title}")

        if state == "9008" and com:
            busy = worker_thread is not None and worker_thread.is_alive()
            if not busy and has_pending and jstat in ("WAITING_9008", "PAUSED_DISCONNECT"):
                time.sleep(0.35)
                s2, _, _, c2 = scan_f50y_usb()
                if s2 == "9008" and c2:
                    worker_thread = threading.Thread(target=_run_queue_job, args=(c2,), daemon=True)
                    worker_thread.start()
            elif auto and not already and not busy and not has_pending:
                trigger_dump(com)

        now = time.time()
        if now - last_adb_chk > 2.5:
            last_adb_chk = now
            _capture_adb_diag_once()
        time.sleep(0.35)


HTML = r"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LYF F50Y Live USB, Auto-Flash & EDL Monitor</title>
<style>
  body { margin:0; font-family: Segoe UI, system-ui, sans-serif; background:#14161a; color:#e6edf3; padding:16px; }
  .banner { border-radius:12px; padding:16px 20px; margin-bottom:12px; transition:background 0.15s; }
  .title { font-size:24px; font-weight:800; }
  .sub { font-family:Consolas, monospace; font-size:13px; margin-top:6px; white-space:pre-line; opacity:.95; }
  .bar { display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin-bottom:12px; }
  button { background:#1f6feb; color:#fff; border:0; border-radius:8px; padding:8px 14px; font-weight:700; cursor:pointer; }
  button:hover { background:#388bfd; }
  .job { background:#161b22; border:1px solid #30363d; border-radius:10px; padding:14px 16px; margin-bottom:12px; }
  .jobTop { display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px; margin-bottom:8px; }
  .badge { font-family:Consolas, monospace; font-size:12px; padding:4px 10px; border-radius:999px; font-weight:700; background:#262b33; }
  .pbarWrap { background:#0d1117; border:1px solid #30363d; border-radius:999px; height:22px; overflow:hidden; position:relative; }
  .pbarFill { height:100%; width:0%; background:linear-gradient(90deg, #1f6feb, #2ea043); transition:width 0.2s ease; }
  .pbarTxt { position:absolute; inset:0; display:flex; align-items:center; justify-content:center; font-family:Consolas, monospace; font-size:12px; font-weight:700; text-shadow:0 1px 2px #000; }
  .steps { display:flex; gap:8px; flex-wrap:wrap; margin-top:10px; }
  .step { background:#1c2026; border:1px solid #30363d; border-radius:6px; padding:6px 10px; font-family:Consolas, monospace; font-size:12px; }
  .step.done { border-color:#2ea043; background:#132a1c; color:#3fb950; }
  .grid { display:grid; grid-template-columns:repeat(4, minmax(150px, 1fr)); gap:8px; margin-bottom:12px; }
  .card { background:#1c2026; border-radius:8px; padding:8px 10px; font-family:Consolas, monospace; font-size:12px; color:#8b949e; }
  .ok { background:#132a1c; color:#3fb950; font-weight:700; }
  .part { background:#2b2312; color:#d29922; }
  pre { background:#0d1117; border:1px solid #30363d; border-radius:8px; padding:12px; height:320px; overflow:auto; font-size:12px; margin:0; line-height:1.45; }
</style>
</head>
<body>
  <div id="banner" class="banner" style="background:#3a3f4b">
    <div id="title" class="title">SCANNING USB...</div>
    <div id="sub" class="sub"></div>
  </div>
  <div class="bar">
    <button style="background:#2ea043" onclick="preset('android_boot')">Queue Android Boot Fix</button>
    <button style="background:#b85d00" onclick="if(confirm('Restore stock KaiOS boot + system?')) preset('restore_kaios')">Restore Stock KaiOS</button>
    <button style="background:#4b5563" onclick="clearQueue()">Clear Queue</button>
    <label><input type="checkbox" id="auto" onchange="setCfg()"> Auto-Dump CORE</label>
    <label><input type="checkbox" id="sys" onchange="setCfg()"> +800MB system</label>
    <button onclick="dumpNow()">Dump Now</button>
    <a href="/" style="text-decoration:none;"><button type="button" style="background:#7c3aed">📱 Live Cast (/)</button></a>
  </div>
  <div class="job">
    <div class="jobTop">
      <div style="font-weight:700;font-size:15px;" id="jobTitle">Auto-Flash Queue: Idle</div>
      <span class="badge" id="jobBadge">IDLE</span>
    </div>
    <div id="jobMsg" style="font-family:Consolas,monospace;font-size:12px;color:#8b949e;margin-bottom:8px;">No pending tasks.</div>
    <div class="pbarWrap">
      <div class="pbarFill" id="pbarFill"></div>
      <div class="pbarTxt" id="pbarTxt">0%</div>
    </div>
    <div class="steps" id="jobSteps"></div>
  </div>
  <div id="grid" class="grid"></div>
  <pre id="logs"></pre>
<script>
const COLORS = {
  "9008":"#1b7f37", "900E":"#b85d00", "FB":"#1f6feb", "ADB":"#0f766e",
  "BAD":"#b42318", "WARN":"#9e6a03", "OTHER":"#4b5563", "NONE":"#262b33", "ERR":"#7f1d1d"
};
const JCOLORS = {
  "WAITING_9008":"#9e6a03", "RUNNING":"#1f6feb", "PAUSED_DISCONNECT":"#b42318",
  "COMPLETE":"#1b7f37", "IDLE":"#262b33"
};
async function preset(name){ await fetch('/queue/preset', {method:'POST', body:JSON.stringify({preset:name})}); }
async function clearQueue(){ await fetch('/queue/clear', {method:'POST'}); }
async function setCfg(){ await fetch('/cfg', {method:'POST', body:JSON.stringify({auto:auto.checked, sys:sys.checked})}); }
async function dumpNow(){ await fetch('/dump', {method:'POST'}); }
async function poll(){
  try{
    const r = await fetch('/status');
    const d = await r.json();
    banner.style.background = COLORS[d.state] || '#262b33';
    title.textContent = d.title;
    sub.textContent = d.sub;
    auto.checked = d.auto;
    sys.checked = d.sys;
    const j = d.job || {};
    jobTitle.textContent = j.title || 'No active task';
    jobBadge.textContent = j.status || 'IDLE';
    jobBadge.style.background = JCOLORS[j.status] || '#262b33';
    jobMsg.textContent = j.message || '';
    const steps = j.steps || [];
    let totB = 0, doneB = 0, curMbps = 0, curPhase = '';
    for (const s of steps) {
      const tb = s.total_bytes || 1;
      totB += tb;
      doneB += s.done ? tb : (s.done_bytes || Math.floor(tb * (s.pct || 0) / 100));
      if (!s.done && !curPhase) { curPhase = s.phase || 'Pending'; curMbps = s.mbps || 0; }
    }
    const pct = totB > 0 ? Math.min(100, Math.round(doneB * 100 / totB)) : 0;
    pbarFill.style.width = pct + '%';
    const mbDone = (doneB / 1048576).toFixed(1), mbTot = (totB / 1048576).toFixed(1);
    pbarTxt.textContent = steps.length ? `${pct}% (${mbDone} / ${mbTot} MB)${curMbps > 0 ? ' @ ' + curMbps.toFixed(2) + ' MB/s' : ''} — ${curPhase || 'Complete'}` : 'Idle';
    jobSteps.innerHTML = steps.map(s => `<div class="step ${s.done?'done':''}">${s.done?'✓':(s.pct+'%')} ${s.label} [${s.phase}]</div>`).join('');
    grid.innerHTML = d.files.map(f => `<div class="card ${f.cls}">${f.label}</div>`).join('');
    const atBottom = logs.scrollHeight - logs.scrollTop - logs.clientHeight < 30;
    logs.textContent = d.logs.join('\n');
    if (atBottom) logs.scrollTop = logs.scrollHeight;
  } catch(e){}
  setTimeout(poll, 300);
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
        elif path == "/status":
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
                    "job": json.loads(json.dumps(JOB_STATE)),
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
        global AUTO_DUMP, INCLUDE_SYSTEM, JOB_STATE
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
        elif self.path == "/queue":
            data = json.loads(raw.decode("utf-8"))
            snap = set_queue_job(data.get("title", "Custom EDL Job"), data.get("steps", []), data.get("job_id"))
            body = json.dumps(snap).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/queue/preset":
            data = json.loads(raw.decode("utf-8"))
            snap = make_preset_job(data.get("preset", ""))
            body = json.dumps(snap).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/queue/clear":
            with LOCK:
                JOB_STATE = {"status": "IDLE", "title": "No active EDL task", "message": "Queue cleared.", "steps": []}
                _save_queue_locked()
            add_log("Queue cleared.")
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")
        else:
            self.send_error(404)


def main():
    import argparse
    ap = argparse.ArgumentParser(description="LYF F50Y Web Monitor, Persistent EDL Queue & Live Cast")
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
