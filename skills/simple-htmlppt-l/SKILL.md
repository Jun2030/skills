---
name: simple-htmlppt-l
description: 从题目、文章、大纲或口播稿生成纯静态 HTML 演示文稿，具备结论式标题、三份中间文件、三级容量拦截、逐字核对与五维自评，14 套可编译风格与 36 个版式，键盘翻页/演讲者模式，仅依赖浏览器与 Python。用户说"做 HTML PPT""生成网页版 PPT""html slides""演示文稿页面"或给出题目/文章/大纲要出 deck 时务必使用。
---

# simple-htmlppt-l

把一份题目、文章、大纲或口播稿做成**纯静态 HTML 演示文稿**：一个 `index.html` 加本地 CSS/JS/图片资产，浏览器直接打开，方向键翻页。运行环境仅需 Python 与一款现代浏览器。

设计上采用 `deck.json → style.json → plan.json` 三份中间文件，脚本负责确定性工作，Agent 负责内容理解与审美判断。每套外观对应一个主题文件，由 token 驱动，配合键盘运行时。

## 一条硬约束：三级容量机制不可绕过

1. 每个版式在 `scripts/capacity.py` 标了容量（阅读单位：1 个汉字或 1 个英文单词 = 1）。
2. 写大纲后 `outline_check.py` 逐页检查，装不下就 WARN，提示可替代版式。
3. 规划时 `plan_deck.py` 自动换成装得下的版式，写 `capacity_warnings` 与 `layout_auto`，并在 `design_spec.md` 的"容量提醒"里列出。
4. 出 HTML 后 `qa_check.py` 用浏览器 DOM 实测溢出/重叠，ERROR 未清零不交付。

`projection:true` 会把容量阈值压到 0.65；`locked` 里的 `layout` 会固定用户手选版式，此时只报警告、不自动换。容量数字按 13.333×7.5 英寸画布标定，HTML 画布按 96 px/英寸映射为 1280×720。

## 开工前

1. 用户给了文章/大纲/题目 → 生成路线；只给题目需要补事实时先搜索查证，查不到不写。
2. 环境自检：`python scripts/setup_check.py`。检查 Python 3.8+、Pillow、numpy、lxml，以及可用的 Chromium/Edge（用于截图与 DOM QA）。
3. 一次提问：用途、受众、时长、要不要口播备注、风格候选。用户说"直接做"或不在场时用默认值，交付时列出所做选择。
4. 快速模式跳过风格卡/大纲/设计规格确认，但容量检查、逐字核对、QA 全部照跑。

## 工作流

下文 `$S` 为 skill 的 scripts 目录，`$W` 为本次工作目录（如 `./html_deck_work`）。

### 1. 分析素材

```bash
python $S/analyze_source.py $W --file 文章.md      # 或 --topic "…" --minutes 3
```

### 2. 写 deck.json

按 `references/generate.md` 定故事线，按 `references/deck_schema.md` 写每页。标题写成结论，屏幕放关键词，完整的话放 `notes`（会变成演讲者模式的逐字稿）。页型与版式关系见 `references/layouts.md`；拿不准用 `python $S/layout_info.py <版式名>` 查容量与示例。

### 3. 查大纲

```bash
python $S/outline_check.py $W
```

修到没有 ERROR，把 `outline.md` 的只读标题发给用户确认。此时容量不达标的页会在报告里给出可替代版式。

### 4. 定风格

```bash
python $S/style_previews.py $W --auto        # 出三张样张，让用户挑
python $S/style_previews.py $W --apply <id>  # 应用；预设 id 见 themes/theme-manifest.json
```

14 套风格预设与四维标签在 `themes/theme-manifest.json`，色板/字体/装饰规则在 `references/styles/*.json`。`compile_styles.py` 把选中的 style.json 编译成主题 CSS。参考图可走 `extract_style.py` 抽色板。

### 5. 规划版式

```bash
python $S/plan_deck.py $W --level full
```

审 `plan.json` 与 `design_spec.md`：版式是否贴内容、容量提醒是否处理。手改过的键写进该页 `locked` 可保住；`python $S/plan_deck.py $W --replan 3` 只重排第 3 页。

### 6. 出图、组装、自检

```bash
python $S/pipeline.py $W
```

依次：make_assets（配图）→ compile_styles（主题 CSS）→ build_html → render（浏览器截图）→ qa_check（DOM 实测）→ review（五维自评）。产物在 `$W/out/`：

- `out/index.html` — 演示文稿入口，浏览器直接打开
- `out/assets/`、`out/themes/` — 本地运行时与主题，离线可用
- `out/index.single.html` — 单文件版，CSS/JS/图片内联，便于分享
- `out/png/slide-NN.png`、`out/sheet.png` — 浏览器截图与全览图
- `out/qa_report.json`、`out/review.md` — 质量证据

逐字核对见 `out/fine_print.md`：图表类别、系列名、数字显示样子、注释、来源、单位说明，左右对照。

## 配图

需要配图但没接生图模型时先问用户：接入模型 / 搜公开图库实拍图 / 用自己素材 / 程序化插画。用户不在场或快速模式用程序化插画，交付时说明。`references/imagegen_config.md` 是配置说明。所有图片最终落到 deck 的 `assets/` 目录，HTML 用相对路径引用。

## 交付

- `out/index.html` 与 `out/index.single.html`，说明用浏览器打开即可，方向键翻页、S 键演讲者模式、T 键换主题。
- `out/sheet.png` 全览图；一句话报五维自评分数与最弱一项。
- 说明风格、插画来源、字体，以及生成内容里需要用户再核实的部分。

## 硬规则

1. 所有文字都是真实 HTML 文本，可选中、可搜索、可改；卡片与图形是 CSS/SVG，不是整页图片。
2. 美化时原稿文字一字不改；生成时 deck.json 的文字必须逐字上页面。
3. 逐字核对、容量检查、DOM QA 任何模式都不跳过。
4. 主题色只用 CSS 变量，不在模板里写字面色值；强调色一页不超过 3 处。
5. 口播稿放进 `notes`，演讲者模式显示，不放进可见幻灯片正文。
6. 交付前 ERROR 清零；QA 崩溃时明确告知"稿子没检查过"，不静默交付。
7. 做稿过程中不改 skill 自己的文件；skill 的问题绕过去完成交付，再写进交付说明。

## 局部修改

- **单页重做**：改 `plan.json` 该页的 `layout`/`icons`，重跑 `plan_deck.py $W --replan N` 与 `pipeline.py $W`。
- **换风格**：换 `style.json`，重跑 `compile_styles.py` 与 `pipeline.py`，deck.json/plan.json 无需重写。
- **特殊页面**：该页 `layout` 设 `free`，在 deck 或 plan 里直接写 `elements`。
- **只要轻度美化**：`plan_deck.py $W --level light`，不出插画。

## 常见问题

- 截图是空的：确认本机有 Edge/Chrome；`setup_check.py` 会打印找到的浏览器路径。
- 单文件版图片不显示：`build_html.py --single-file` 会把图片转成 data URI；图片太大时检查磁盘空间。
- 字体与预览不同：预览用浏览器系统字体回退，见 `references/fonts.md`。
- 中文 Windows 子进程乱码：所有子进程输出按 UTF-8 解码。

## 文件索引

| 路径 | 用途 |
|---|---|
| `references/generate.md` | 生成路线完整规则 |
| `references/deck_schema.md` | deck.json 字段与全部页型 |
| `references/layouts.md` | 36 个版式、容量、字段 |
| `references/capacity.md` | 阅读单位与容量机制 |
| `references/styles/` | 14 套风格 JSON |
| `references/critique.md` | 五维自评规则 |
| `scripts/layout_info.py` | 查版式容量与示例，`--check $W` 逐页查 |
| `themes/theme-manifest.json` | 14 套风格的标签与选择建议 |
