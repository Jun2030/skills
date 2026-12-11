# simple-htmlppt-l

从题目、文章、大纲或口播稿生成**纯静态 HTML 演示文稿**的 Agent Skill。运行环境仅需 Python 与一款浏览器。

## 能力

- **内容引擎**：具备结论式标题、故事线、`deck.json/style.json/plan.json` 三件套、逐字保真、五维自评。
- **三级容量拦截**：版式容量标注 → 大纲阶段 WARN → 规划阶段自动换装得下的版式 → 浏览器 DOM 实测溢出。
- **36 个版式**：封面、数字、卡片、流程、对比、时间线、漏斗、矩阵、表格、图表、截图、讲解页等。
- **14 套风格**：由 `style.json` 编译成 token 化 CSS 主题，一次提问挑选，可换。
- **纯 HTML 产物**：`index.html` + 本地资产，键盘翻页、演讲者模式（S）、主题切换（T）、全览（O）；`index.single.html` 单文件版便于分享。

## 安装

```bash
npx skills add Jun2030/skills@simple-htmlppt-l -g
```

或把本目录复制到你的 agent skills 目录。

## 调用

```text
$simple-htmlppt-l  把这个主题做成 HTML PPT
```

## 依赖

- 必需：Python 3.8+、Pillow、numpy、lxml、一款中文字体
- 用于预览/QA：Chromium 或 Microsoft Edge（自动探测）
- 可选：生图模型、公开图库 API key

## 目录

```text
SKILL.md              主说明
references/           规则、版式库、容量、风格 JSON
assets/               图标精灵、运行时、动画
themes/               14 套主题 CSS 与清单
templates/            deck 骨架
scripts/              解析/规划/容量/编译/生成/渲染/QA/流水线
examples/demo-deck/   可运行示例
```

## 许可

MIT。详见 `LICENSE`。图标资产遵循 ISC 许可，见 `assets/LICENSE-lucide.txt`。
