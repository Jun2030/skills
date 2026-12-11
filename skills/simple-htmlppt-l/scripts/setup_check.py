#!/usr/bin/env python3
"""Check local runtime for simple-htmlppt-l."""
import argparse
import importlib.util
import sys

OK = "OK  "
MISS = "MISS"


def check():
    rows = []
    if sys.version_info >= (3, 8):
        rows.append((OK, "Python", sys.version.split()[0]))
    else:
        rows.append((MISS, "Python 3.8+", sys.version.split()[0]))
    rows.append((OK if importlib.util.find_spec("PIL") else MISS, "Pillow (必需)", ""))
    rows.append((OK if importlib.util.find_spec("numpy") else "OPT", "numpy (配图推荐)", ""))
    sys.path.insert(0, str(__file__).rsplit("/", 1)[0])
    from render import find_browser  # noqa: E402
    browser = find_browser()
    rows.append((OK if browser else MISS, "Chromium/Edge", browser or ""))
    print(f"{'STATUS':6} {'COMPONENT':20} DETAIL")
    for status, name, detail in rows:
        print(f"{status:6} {name:20} {detail}")
    missing = [n for s, n, _ in rows if s == MISS]
    if missing:
        print("\n缺少必要组件：" + ", ".join(missing))
        print("安装：pip install pillow numpy ; 安装 Microsoft Edge 或 Chrome 用于预览/QA")
        return 1
    print("\n环境就绪（Python 与浏览器均可用）")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--install", action="store_true")
    ap.parse_args()
    sys.exit(check())
