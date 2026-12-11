#!/usr/bin/env python3
"""
Download curated open-source KaiOS .zip apps from upstream GitHub repositories
into <repo>/apps/ and optionally flash/install them onto a connected LYF F50Y
via DevTools (`f50y_app_installer.py`).
"""

import argparse
import io
import json
import os
import sys
import time
import urllib.request
import zipfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APPS_DIR = os.path.join(ROOT_DIR, "apps")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import f50y_app_installer as ai

CATALOG = [
    {
        "filename": "Frogr_1.0.1.zip",
        "name": "Frogr (Frogger for KaiOS)",
        "url": "https://github.com/Tombarr/kaios-frogger/releases/download/1.0.1/Frogr_1.0.1.zip",
        "mode": "direct",
        "repo": "https://github.com/Tombarr/kaios-frogger",
    },
    {
        "filename": "PakMan-1.0.4.zip",
        "name": "Pak-Man (Pac-Man for KaiOS)",
        "url": "https://github.com/Tombarr/pacman-kaios/releases/download/v1.0.4/PakMan-1.0.4.zip",
        "mode": "direct",
        "repo": "https://github.com/Tombarr/pacman-kaios",
    },
    {
        "filename": "user-sudoku.zip",
        "name": "User's Sudoku (MIT)",
        "url": "https://codeload.github.com/user18130814200115-2/User-s-sudoku/zip/refs/heads/main",
        "mode": "subdir",
        "subdir": "sudoku/",
        "repo": "https://github.com/user18130814200115-2/User-s-sudoku",
    },
    {
        "filename": "wallace-toolbox.zip",
        "name": "Wallace Toolbox (Unlicense)",
        "url": "https://codeload.github.com/bananahackers/wallace-toolbox/zip/refs/heads/master",
        "mode": "subdir",
        "subdir": "",
        "repo": "https://github.com/bananahackers/wallace-toolbox",
    },
]


def fetch_all(force: bool = False) -> list[str]:
    os.makedirs(APPS_DIR, exist_ok=True)
    paths: list[str] = []
    for item in CATALOG:
        out_path = os.path.join(APPS_DIR, item["filename"])
        if os.path.exists(out_path) and not force:
            with zipfile.ZipFile(out_path) as zf:
                if zf.testzip() is None:
                    print(f"[SKIP] {item['filename']} already present ({os.path.getsize(out_path):,} B)", flush=True)
                    paths.append(out_path)
                    continue
        print(f"Downloading {item['name']} from {item['repo']} ...", flush=True)
        raw = urllib.request.urlopen(
            urllib.request.Request(item["url"], headers={"User-Agent": "Mozilla/5.0"}), timeout=25
        ).read()
        if item["mode"] == "direct":
            with open(out_path, "wb") as f:
                f.write(raw)
        else:
            src_zf = zipfile.ZipFile(io.BytesIO(raw))
            top = src_zf.namelist()[0].split("/")[0] + "/"
            sub = top + item.get("subdir", "")
            with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED) as dst_zf:
                for info in src_zf.infolist():
                    if info.is_dir():
                        continue
                    if not info.filename.startswith(sub):
                        if item.get("subdir") and info.filename.startswith(top) and "license" in info.filename[len(top):].lower():
                            dst_zf.writestr(info.filename[len(top):], src_zf.read(info.filename))
                        continue
                    rel = info.filename[len(sub):]
                    if rel and not rel.startswith(".git"):
                        dst_zf.writestr(rel, src_zf.read(info.filename))
        with zipfile.ZipFile(out_path) as chk:
            if chk.testzip() is not None or "manifest.webapp" not in chk.namelist():
                raise RuntimeError(f"Invalid KaiOS app archive: {out_path}")
        print(f"  saved {out_path} ({os.path.getsize(out_path):,} B)", flush=True)
        paths.append(out_path)
    return paths


def install_all(paths: list[str], wait_s: float = 0.0, port: int = 6025) -> None:
    adb = ai.find_adb()
    t0 = time.time()
    printed = False
    while True:
        try:
            serial = ai.find_f50y_adb_serial(adb)
            _, _, dt = ai.connect_devtools(port)
            try:
                existing = dt.send_cmd(dt.get_root()["webappsActor"], "getAll").get("apps", [])
                installed_names = {a.get("name") for a in existing}
                for p in paths:
                    with zipfile.ZipFile(p) as zf:
                        man = json.loads(zf.read("manifest.webapp").decode("utf-8", "replace"))
                    name = man.get("name", os.path.basename(p))
                    if name in installed_names:
                        print(f"[OK] {name} already installed on {serial}", flush=True)
                        continue
                    res = dt.install_zip(p)
                    print(f"[INSTALLED] {os.path.basename(p)} ({name}) -> {json.dumps(res)}", flush=True)
            finally:
                dt.close()
            return
        except Exception as exc:
            if time.time() - t0 >= wait_s:
                raise
            if not printed:
                print(f"Waiting up to {wait_s:.0f}s for F50Y ADB+DevTools ({exc})...", flush=True)
                printed = True
            time.sleep(2.0)


def main() -> None:
    ap = argparse.ArgumentParser(description="Fetch & install open-source KaiOS apps onto LYF F50Y")
    ap.add_argument("--force", action="store_true", help="Re-download app zips even if present")
    ap.add_argument("--install", action="store_true", help="Install downloaded zips onto connected F50Y")
    ap.add_argument("--wait", type=float, default=0.0, help="Seconds to wait for F50Y ADB+DevTools")
    ap.add_argument("--port", type=int, default=6025)
    args = ap.parse_args()

    paths = fetch_all(force=args.force)
    if args.install:
        install_all(paths, wait_s=args.wait, port=args.port)


if __name__ == "__main__":
    main()
