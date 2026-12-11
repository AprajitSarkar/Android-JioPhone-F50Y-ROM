#!/usr/bin/env python3
"""
Pure-Python KaiOS App Sideloader & Live Settings Client over ADB DevTools socket.
Strictly targets the LYF F50Y device serial (never touches other connected Android devices).
"""

import argparse
import io
import json
import os
import socket
import subprocess
import tempfile
import time
import zipfile

ADB_CANDIDATES = [
    r"C:\adb\adb.exe",
    r"C:\Program Files\platform-tools\adb.exe",
    "adb",
]
KNOWN_F50Y_SERIAL = os.environ.get("F50Y_SERIAL", "").lower()


def find_adb() -> str:
    for p in ADB_CANDIDATES:
        if p == "adb" or os.path.exists(p):
            return p
    raise FileNotFoundError("adb.exe not found")


def find_f50y_adb_serial(adb_bin: str) -> str:
    out = subprocess.check_output([adb_bin, "devices"], text=True, stderr=subprocess.STDOUT)
    devs = []
    for line in out.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 2 and parts[1] == "device":
            devs.append(parts[0])
    for s in devs:
        if KNOWN_F50Y_SERIAL and s.lower() == KNOWN_F50Y_SERIAL:
            return s
    for s in devs:
        try:
            model = subprocess.check_output([adb_bin, "-s", s, "shell", "getprop", "ro.product.model"], text=True, timeout=4).strip()
            if model == "F50Y":
                return s
        except Exception:
            pass
    raise RuntimeError(f"F50Y not found in ADB devices (found: {devs})")


class DevToolsClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 6000):
        self.sock = socket.create_connection((host, port), timeout=15.0)
        self.buf = bytearray()
        # Initial root hello packet
        hello = self._recv_pkt()
        if "from" not in hello:
            raise RuntimeError(f"Unexpected DevTools hello: {hello}")

    def close(self) -> None:
        self.sock.close()

    def _recv_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("DevTools socket closed")
            self.buf.extend(chunk)
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    def _recv_pkt(self) -> dict:
        while b":" not in self.buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise EOFError("DevTools socket closed while reading length")
            self.buf.extend(chunk)
        colon = self.buf.index(b":")
        length = int(self.buf[:colon].decode("ascii"))
        del self.buf[: colon + 1]
        payload = self._recv_exact(length)
        return json.loads(payload.decode("utf-8"))

    def send_cmd(self, actor: str, msg_type: str, **kwargs) -> dict:
        pkt = {"to": actor, "type": msg_type}
        pkt.update(kwargs)
        raw = json.dumps(pkt, ensure_ascii=True).encode("utf-8")
        frame = f"{len(raw)}:".encode("ascii") + raw
        self.sock.sendall(frame)
        while True:
            rsp = self._recv_pkt()
            # Skip unsolicited events when waiting for our actor's direct reply
            if rsp.get("from") == actor:
                if "error" in rsp:
                    raise RuntimeError(f"DevTools error from {actor}: {rsp}")
                return rsp

    def get_root(self) -> dict:
        return self.send_cmd("root", "listTabs")

    def install_zip(self, zip_path: str) -> dict:
        with open(zip_path, "rb") as f:
            raw_zip = f.read()

        # Unwrap OmniSD wrapper if zip has inner application.zip + metadata.json
        zf = zipfile.ZipFile(io.BytesIO(raw_zip), "r")
        app_id = None
        if "manifest.webapp" not in zf.namelist() and "manifest.json" not in zf.namelist() and "application.zip" in zf.namelist():
            if "metadata.json" in zf.namelist():
                try:
                    meta = json.loads(zf.read("metadata.json").decode("utf-8"))
                    if "origin" in meta:
                        app_id = meta["origin"].replace("app://", "").split("/")[0]
                except Exception:
                    pass
            pkg_bytes = zf.read("application.zip")
        else:
            pkg_bytes = raw_zip
        zf.close()

        # Validate inner manifest before uploading
        inner = zipfile.ZipFile(io.BytesIO(pkg_bytes), "r")
        man_name = "manifest.webapp" if "manifest.webapp" in inner.namelist() else "manifest.json"
        man = json.loads(inner.read(man_name).decode("utf-8"))
        if not app_id and "origin" in man:
            app_id = man["origin"].replace("app://", "").split("/")[0]
        inner.close()

        root = self.get_root()
        webapps_actor = root["webappsActor"]
        up = self.send_cmd(webapps_actor, "uploadPackage", bulk=False)
        upload_actor = up["actor"]

        chunk_sz = 32768
        for off in range(0, len(pkg_bytes), chunk_sz):
            part = pkg_bytes[off : off + chunk_sz].decode("latin1")
            self.send_cmd(upload_actor, "chunk", chunk=part)
        self.send_cmd(upload_actor, "done")
        res = self.send_cmd(webapps_actor, "install", upload=upload_actor, appId=app_id)
        return res


def connect_devtools(local_port: int = 6000) -> tuple[str, str, DevToolsClient]:
    adb = find_adb()
    serial = find_f50y_adb_serial(adb)
    subprocess.run([adb, "-s", serial, "forward", f"tcp:{local_port}", "localfilesystem:/data/local/debugger-socket"], check=True)
    return adb, serial, DevToolsClient("127.0.0.1", local_port)


def main() -> None:
    ap = argparse.ArgumentParser(description="F50Y KaiOS DevTools App Installer & Live Settings Tool")
    ap.add_argument("--port", type=int, default=6000)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p_in = sub.add_parser("install")
    p_in.add_argument("zip_path")
    p_un = sub.add_parser("uninstall")
    p_un.add_argument("manifest_url")
    p_gs = sub.add_parser("get-setting")
    p_gs.add_argument("name")
    p_ss = sub.add_parser("set-setting")
    p_ss.add_argument("name")
    p_ss.add_argument("json_value")
    args = ap.parse_args()

    _, serial, dt = connect_devtools(args.port)
    try:
        root = dt.get_root()
        if args.cmd == "list":
            res = dt.send_cmd(root["webappsActor"], "getAll")
            for a in sorted(res.get("apps", []), key=lambda x: x.get("name", "")):
                print(f"  {a.get('name','?'):24s} {a.get('origin',''):36s} {a.get('manifestURL','')}")
        elif args.cmd == "install":
            print(f"[{serial}] Installing {args.zip_path} ...")
            res = dt.install_zip(args.zip_path)
            print("Result:", json.dumps(res))
        elif args.cmd == "uninstall":
            res = dt.send_cmd(root["webappsActor"], "uninstall", manifestURL=args.manifest_url)
            print("Result:", json.dumps(res))
        elif args.cmd == "get-setting":
            res = dt.send_cmd(root["settingsActor"], "getSetting", value=args.name)
            print(f"{args.name} =", json.dumps(res.get("value")))
        elif args.cmd == "set-setting":
            val = json.loads(args.json_value)
            res = dt.send_cmd(root["settingsActor"], "setSetting", name=args.name, value=val)
            print(f"Set {args.name} =", json.dumps(val), "->", res)
    finally:
        dt.close()


if __name__ == "__main__":
    main()
