#!/usr/bin/env python3
"""Run the full simple-htmlppt-l pipeline once deck.json/style.json/plan.json are ready.

Usage: python pipeline.py WORK_DIR [--single-file] [--no-render] [--lite]

  compile_styles -> make_assets -> build_html -> render -> qa_check -> review

Outputs land in WORK_DIR/out/.
"""
import argparse
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def run(args):
    print("$", " ".join(str(a) for a in args[1:]))
    return subprocess.run([sys.executable] + [str(a) for a in args],
                          capture_output=True, text=True, encoding="utf-8", errors="ignore").returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work")
    ap.add_argument("--single-file", action="store_true", help="also emit out/index.single.html")
    ap.add_argument("--no-render", action="store_true", help="skip browser screenshots")
    ap.add_argument("--lite", action="store_true", help="alias of --no-render")
    a = ap.parse_args()
    w = Path(a.work)

    steps = [
        [HERE / "compile_styles.py", w],
        [HERE / "build_html.py", w],
    ]
    if a.single_file:
        steps[1].append("--single-file")
    if not (a.no_render or a.lite):
        steps.append([HERE / "render.py", w / "out", "--sheet"])
    steps += [
        [HERE / "qa_check.py", w],
        [HERE / "review.py", w],
    ]
    for step in steps:
        rc = run(step)
        if rc:
            print(f"FAILED: {Path(str(step[0])).name} (exit {rc})")
            # QA exit 1 means errors found; still produce review in that case
            if Path(str(step[0])).name != "qa_check.py":
                return rc
    rp = w / "out" / "qa_report.json"
    if rp.exists():
        import json
        r = json.loads(rp.read_text(encoding="utf-8"))
        print("\nQA", "has ERRORS, fix before delivering" if r.get("errors") else "passed (review WARN lines)")
    print("\n产物：", w / "out" / "index.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
