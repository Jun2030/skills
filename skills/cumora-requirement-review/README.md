# cumora-requirement-review (v5)

面向 Cumora 四个 Agent（Nova、Atlas、Bram、Iris）的需求文档质量与代码质量审查技能。规范见 `references/spec-v5.md`。

## 能力范围

- 触发：`/review 4187`、`/review #4187`、`/review 4187 4201`，或群内明确“需求已完成 / 开发完成 + 需求号”。
- 范围：源需求文档、阶段一至阶段四文档；关联提交代码按代码实现、接口与链路、模块交互、产品体验四个视角审查。
- 不做：UT 覆盖率采集、测试执行、TC 用例执行、部署版本核验、AC 基线、P0/P1 独立复核、问题状态/生命周期、通过/不通过结论。
- 输出：统一 `report-data.json`；固定 HTML 模板与固定 Markdown 布局从同一份数据渲染。HTML 放置于 `sekeuitest/docs/审查报告/<端或跨端>/<模块或跨模块>/`，Markdown 更新 Cumora 当前主文档 `<requirement_key>-审查报告.md`。

## 目录

| 路径 | 用途 |
| --- | --- |
| `SKILL.md` | 触发、主流程、命令与硬约束 |
| `references/spec-v5.md` | v5 完整规范 |
| `references/roles/*.md` | 四个角色审查职责与输出要求 |
| `references/templates/` | 固定 HTML/Markdown 模板 |
| `references/schemas/` | `report-data`、`change-set`、`run-manifest`、`role-output` 契约 |
| `scripts/review_runner.py` | v5 命令行主入口 |
| `scripts/review_common.py` | Git 远端核验、只读快照、front-matter、配置等基础函数 |
| `scripts/review_report.py` | 数据校验、统计计算、固定 HTML/Markdown 渲染 |
| `scripts/install.ps1` | 安装/更新到 Cumora Agent home |

## 快速开始

```powershell
python scripts\review_runner.py doctor --config review.config.json --json
python scripts\review_runner.py init-run --requirements 4187 4201 --config review.config.json --json
python scripts\review_runner.py scan --run <run-dir> --json
python scripts\review_runner.py index-docs --run <run-dir> --json
python scripts\review_runner.py source-text --run <run-dir> --json

python scripts\review_runner.py build-report --run <run-dir> --json
python scripts\review_runner.py validate --run <run-dir> --json
python scripts\review_runner.py render --run <run-dir> --json
python scripts\review_runner.py publish --run <run-dir> --dry-run --config review.config.json --json
python scripts\review_runner.py publish --run <run-dir> --yes --config review.config.json --json
python scripts\review_runner.py cleanup --run <run-dir> --yes --json
```

`build-report` 读取 Nova 合并后的 `<run-dir>/merged-issues.json`（问题数组或 `{"issues":[]}`），自动计算负责人、每需求代码统计、端/模块分组、全局统计并校验问题字段与词表。

`scan` 如发现正文命中、疑似修复或 merge 候选提交，可在人工确认后用 `--confirmed-grep`、`--confirmed-suspected`、`--confirmed-merge` 重新纳入；默认按提交信息与文件重叠推断需求归属，也可写成 `recircle-platform:<sha>:4187,4189` 明确映射。

## 安装

```powershell
.\scripts\install.ps1 -AgentHome C:\Users\zijun\.cumora\agents\nova-16f4 -Flavor auto -Force
```

更新时保留 Agent home 下已有的 `review.config.json`。新装时从 `config/review.config.example.json` 创建。

## 验证

可用样例数据直接回归固定报告渲染（无需真实仓库）：

```powershell
@'
import json, sys
from pathlib import Path
sys.path.insert(0, r"scripts")
from review_report import render_markdown, render_html
base = Path(r"..\..\artifacts\cumora-review-v5")
data = json.loads((base / "report.sample-data.json").read_text(encoding="utf-8"))
print(render_markdown(data) == (base / "report.sample.md").read_text(encoding="utf-8"))
print(render_html(data) == (base / "report.template.html").read_text(encoding="utf-8").replace(
    "__REPORT_DATA__",
    json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c"),
))
'@ | python -
```
