# QA 与验证

## 交付前必须通过

`pipeline.py` 依次跑：`compile_styles → build_html → render → qa_check → review`。任一 ERROR 未清零不得交付。

## 静态检查（`qa_check.py`）

- 逐页逐字段核对 deck.json 的文字是否原样出现在渲染后的 HTML 里（title/headline/question/quote/subtitle/body/takeaway/items）。
- 口播备注是否写入 `<div class="notes">`。
- 按最终选中的版式重跑 `capacity.check()`，把残留超限写成 WARN。

## 浏览器 DOM 实测（`qa-probe.js`）

注入生成页，在真实浏览器里量：

- 元素边界是否越过 1280×720 画布（背景除外）→ ERROR
- 文字 `scrollWidth/scrollHeight` 是否超出自身盒子 → ERROR
- 字号是否小于 9px → WARN
- 文本框 pairwise 重叠面积 > 12×12 → WARN

没有浏览器时如实标注"未做 DOM 实测"，不假装通过。

## 截图

`render.py` 用 headless Edge/Chrome，按 `#/N?all=1` 深链逐页截图；`?all=1` 强制显示所有逐条动画元素，让截图反映最终排版，而不是动画第一帧。

## 五维自评（`review.py`）

`out/review.md` 给出可脚本统计的证据：版式分布（统一）、只读标题串（层级）、ERROR/WARN（细节）、结论式标题与容量（传达）、版式多样性与转场（节奏）。Agent 看图后填 0–10 分与达标/待修/优化清单。

## 干净安装验证

```bash
npx skills add <your-repo>/skills@simple-htmlppt-l -g
python scripts/setup_check.py
python scripts/pipeline.py examples/demo-deck --single-file
```

产物：`out/index.html`、`out/index.single.html`、`out/sheet.png`、`out/qa_report.json`、`out/review.md`。

