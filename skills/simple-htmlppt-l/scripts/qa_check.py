#!/usr/bin/env python3
"""Run DOM-based QA on the generated deck: real overflow, overlap, notes presence,
and text fidelity against deck.json. Writes out/qa_report.json.

Usage: python qa_check.py WORK_DIR [--no-browser]
When a browser is available, qa-probe.js is injected via a temporary HTML copy.
With --no-browser, static checks (deck vs HTML text, capacity) still run.
"""
import argparse
import html
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
from common import load_json, save_json  # noqa: E402
import capacity  # noqa: E402
import layouts as LY  # noqa: E402


def strip_tags(s):
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>", "", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s)


def static_checks(work, out):
    deck = load_json(work / "deck.json")
    index = (out / "index.html").read_text(encoding="utf-8")
    body = index.split('<div class="deck">', 1)[-1] if '<div class="deck">' in index else index
    text = strip_tags(body)
    errors, warnings = [], []
    capacity.set_projection(deck.get("meta", {}).get("projection"))
    for s in deck.get("slides", []):
        n = s.get("n")
        # required text fields must appear verbatim in the rendered HTML
        for key in ("title", "headline", "question", "quote", "subtitle", "body", "takeaway"):
            val = s.get(key)
            if val and str(val).replace("**", "") not in text:
                errors.append(f"第 {n} 页文字缺失: {key}={str(val)[:30]}")
        for i, it in enumerate(s.get("items", []), 1):
            for key in ("title", "text"):
                val = it.get(key) if isinstance(it, dict) else None
                if val and str(val).replace("**", "") not in text:
                    errors.append(f"第 {n} 页第 {i} 条 {key} 缺失: {str(val)[:30]}")
        if deck.get("meta", {}).get("notes", True) and s.get("notes") and "class=\"notes\"" not in index:
            warnings.append(f"第 {n} 页口播备注未写入 HTML")
        # capacity re-check against the chosen layout
        plans = load_json(work / "plan.json") if (work / "plan.json").exists() else {"slides": []}
        ps = next((p for p in plans.get("slides", []) if p.get("n") == n), {})
        lay = ps.get("layout") or s.get("layout") or LY.TYPE_TO_LAYOUTS.get(s.get("type"), ["list_icons"])[0]
        problems = capacity.check(s, lay)
        if problems:
            warnings.append(f"第 {n} 页容量提醒（{lay}）: " + "；".join(problems[:3]))
    return errors, warnings


def browser_checks(out):
    from render import find_browser
    browser = find_browser()
    if not browser:
        return [], ["未找到浏览器，跳过 DOM 实测"], False
    probe = (HERE / "qa-probe.js").read_text(encoding="utf-8")
    src = (out / "index.html").read_text(encoding="utf-8")
    # inject probe right before closing body
    test = src.replace("</body>", f"<script>{probe}</script><script>document.title='QA:'+JSON.stringify(window.__qaResult);</script></body>")
    tmp = out / "_qa.html"
    tmp.write_text(test, encoding="utf-8")
    cmd = [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--dump-dom", tmp.as_uri()]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore", timeout=90)
    except Exception as e:
        return [], [f"浏览器 QA 失败: {e}"], False
    finally:
        if tmp.exists():
            tmp.unlink()
    m = re.search(r"QA:(\{.*?\})</title>", r.stdout, re.S)
    if not m:
        return [], ["浏览器未返回 QA 数据"], False
    try:
        data = json.loads(html.unescape(m.group(1)))
    except Exception as e:
        return [], [f"QA 数据解析失败: {e}"], False
    return data.get("errors", []), data.get("warnings", []), True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    work = Path(a.work)
    out = work / "out"
    errors, warnings = static_checks(work, out)
    browser_ok = False
    if not a.no_browser:
        be, bw, browser_ok = browser_checks(out)
        errors += be
        warnings += bw
    report = {"browser_ok": browser_ok, "errors": errors, "warnings": warnings,
              "passed": not errors}
    save_json(report, out / "qa_report.json")
    print(f"QA: {len(errors)} errors, {len(warnings)} warnings, browser={'yes' if browser_ok else 'no'}")
    for e in errors[:20]:
        print("  ERROR", e)
    for w in warnings[:10]:
        print("  WARN ", w)
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
