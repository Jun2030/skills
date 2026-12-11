# 容量机制

防止"内容装不下就无限缩字"的三级闸门。容量数字按 1280×720 画布标定。

## 阅读单位

一个汉字算 1，一个英文单词算 1（`common.clen` 实现）。标题、字段、每个 item、每个列表各有独立上限，写在 `scripts/capacity.py` 的 `CAPACITY` 表里。示例：

| 版式 | items | 每条 text | 标题 |
|---|---|---|---|
| `list_icons` | 1–6 | ≤60 | ≤22 |
| `grid_cards` | 2–6 | ≤28 | ≤22 |
| `cards_quote` | 1–3 | ≤32 | ≤22 |
| `side_cards` | 1–3 | ≤44 | ≤22 |
| `stats_row` | 2–4 | value≤6 / label≤12 | ≤22 |

用 `python scripts/layout_info.py <版式名>` 查任一版式的容量与 deck.json 示例；`python scripts/layout_info.py --check $W` 逐页检查。

## 三级闸门

1. **大纲阶段**：`outline_check.py` 对每页按"该页型首选版式"调用 `capacity.check()`，装不下就报 WARN，并从同页型其他版式和 `list_icons`/`grid_cards` 里找一个装得下的给出建议。同时检查标题长度、屏幕字数、要点数、备注长度。
2. **规划阶段**：`plan_deck.py` 用 `fits = [c for c in cands if not capacity.check(s,c)]` 过滤候选版式；首选装不下就换成装得下的，写 `layout_auto = {wanted, reason}`；仍装不下就把原因写进 `capacity_warnings` 并显示在 `design_spec.md` 的"容量提醒"段。`locked` 里的 `layout` 固定用户手选版式，此时只警告不切换。
3. **出图阶段**：`build_html.py` 用 `common.fit_size` 按真实测量选字号；`qa_check.py` 用浏览器 DOM 实测 `scrollWidth/scrollHeight` 与元素边界，文字越界或溢出报 ERROR。

## 投影模式

`deck.meta.projection = true` 时 `capacity.set_projection(True)`，所有文字上限乘 0.65、`fit_size` 最小字号提到 14pt，为远距离阅读留余量。

## 画布映射

版式几何按 13.333 × 7.5 英寸标定，HTML 按 96 px/英寸映射成 1280 × 720 CSS px；1pt = 96/72 CSS px。因此 PPT 端的字号阶梯与容量阈值在 HTML 端保持同等可读性。
