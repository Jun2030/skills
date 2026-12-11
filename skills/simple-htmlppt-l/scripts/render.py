#!/usr/bin/env python3
"""Render an HTML deck to PNG screenshots with headless Edge/Chrome.

Usage:
  python render.py OUT_DIR [--dpi 110] [--sheet] [--pages 1,2,3]

Reads OUT_DIR/index.html, writes OUT_DIR/png/slide-NN.png and optionally OUT_DIR/sheet.png.
Finds Edge/Chrome on PATH or common Windows/macOS/Linux locations.
"""
import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import load_json, save_json  # noqa: E402


def find_browser():
    for name in ("msedge", "chrome", "google-chrome", "chromium", "chromium-browser"):
        p = shutil.which(name)
        if p:
            return p
    cands = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium",
    ]
    for c in cands:
        if Path(c).exists():
            return c
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out_dir")
    ap.add_argument("--dpi", type=int, default=110)
    ap.add_argument("--sheet", action="store_true")
    ap.add_argument("--pages", default="")
    a = ap.parse_args()
    out = Path(a.out_dir)
    index = out / "index.html"
    if not index.exists():
        raise SystemExit(f"no index.html in {out}")
    browser = find_browser()
    if not browser:
        raise SystemExit("no Chromium/Edge browser found; install Edge or Chrome")

    manifest = load_json(out / "build_manifest.json") if (out / "build_manifest.json").exists() else {}
    total = int(manifest.get("slides", 0))
    if not total:
        txt = index.read_text(encoding="utf-8")
        total = txt.count('class="slide"')
    pages = [int(x) for x in a.pages.split(",") if x.strip()] if a.pages else list(range(1, total + 1))

    png_dir = out / "png"
    png_dir.mkdir(parents=True, exist_ok=True)
    scale = a.dpi / 96
    w, h = round(1280 * scale), round(720 * scale)
    files = []
    for n in pages:
        url = index.as_uri() + "?all=1" + f"#/{n}"
        dest = png_dir / f"slide-{n:02d}.png"
        cmd = [browser, "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-sandbox",
               f"--window-size={w},{h}", f"--screenshot={dest}", url]
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=90)
        if r.returncode or not dest.exists():
            print(f"WARN render slide {n} failed: {r.stderr[-300:]}")
            continue
        files.append(dest)
    print(f"rendered {len(files)}/{len(pages)} slides -> {png_dir}")

    if a.sheet and files:
        from PIL import Image, ImageDraw
        cols = 3
        tw, th = 480, 270
        pad = 10
        rows = (len(files) + cols - 1) // cols
        sh = Image.new("RGB", (cols * tw + (cols + 1) * pad, rows * th + (rows + 1) * pad), (230, 232, 234))
        for i, p in enumerate(files):
            im = Image.open(p).convert("RGB")
            im.thumbnail((tw, th))
            x = pad + (i % cols) * (tw + pad)
            y = pad + (i // cols) * (th + pad)
            sh.paste(im, (x, y))
        sh.save(out / "sheet.png")
        print(f"sheet -> {out / 'sheet.png'}")


if __name__ == "__main__":
    main()
