#!/usr/bin/env python3
"""Five-dimension design self-review for the HTML deck.

Writes out/review.md with script-measurable evidence for 统一 / 层级 / 细节 /
传达 / 节奏, plus the rubric. The agent fills scores and Keep/Fix/Quick-win
lists after looking at out/sheet.png and the page PNGs.
"""
import argparse
import re
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from common import load_json  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work")
    a = ap.parse_args()
    work = Path(a.work)
    out = work / "out"
    deck = load_json(work / "deck.json")
    qa = load_json(out / "qa_report.json") if (out / "qa_report.json").exists() else {"errors": ["QA 未运行"], "warnings": []}
    index = (out / "index.html").read_text(encoding="utf-8")
    slides = re.findall(r'<section class="slide"[^>]*data-layout="([^"]+)"[^>]*>', index)
    layouts = Counter(slides)
    notes = len(re.findall(r'<div class="notes">', index))
    font_sizes = Counter(re.findall(r"font-size:([\d.]+)px", index))
    titles = []
    for s in deck.get("slides", []):
        t = s.get("title") or s.get("headline") or s.get("question") or s.get("quote") or ""
        titles.append(re.sub(r"\*\*", "", str(t)).replace("|", "/"))

    md = [
        "# 五维自评（证据表）", "",
        f"- QA：{len(qa.get('errors', []))} ERROR / {len(qa.get('warnings', []))} WARN"
        + ("（浏览器 DOM 实测已完成）" if qa.get("browser_ok") else "（未做浏览器 DOM 实测）"),
        f"- 页数 {len(slides)}，口播备注 {notes} 页", "",
        "## 统一", "| 版式 | 次数 |", "| --- | --- |",
    ]
    md += [f"| {k} | {v} |" for k, v in layouts.most_common()]
    md += ["", f"不同字号种类：{len(font_sizes)}（前 8：{', '.join(f'{k}px×{v}' for k,v in font_sizes.most_common(8))}）",
           "", "## 层级", "| 页 | 标题（只读标题串故事） |", "| --- | --- |"]
    md += [f"| {i+1} | {t} |" for i, t in enumerate(titles)]
    md += ["", "## 细节", f"- ERROR：{len(qa.get('errors', []))}", f"- WARN：{len(qa.get('warnings', []))}"]
    md += ["- " + str(e) for e in qa.get("errors", [])[:12]]
    md += ["", "## 传达", "- 每页标题是否为一句结论（看上表只读标题能否串成故事）",
           "- 要点数量与字数是否符合容量", "", "## 节奏",
           f"- 版式种类 {len(layouts)}，重复最多：{layouts.most_common(1)[0][0] if layouts else '-'}",
           "- 是否连续多页同版式（是则插入 question / big_quote 转场）",
           "", "## 评分（由评审填写）",
           "| 维度 | 分数 0-10 | 达标 | 待修 | 优化 |", "| --- | --- | --- | --- | --- |"]
    md += [f"| {d} |  |  |  |  |" for d in ("统一", "层级", "细节", "传达", "节奏")]
    md += ["", "评分规则见 references/critique.md。要修的交付前改掉，最多三轮。"]
    (out / "review.md").write_text("\n".join(md), encoding="utf-8")
    print("wrote", out / "review.md")


if __name__ == "__main__":
    main()
