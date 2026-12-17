---
name: cumora-requirement-review
description: Cumora 群内明确“需求已完成 / 开发完成 + 需求号”，或出现 /review 4187、/review #4187、多需求 /review 4187 4201 时使用。按 v5 规范组织 Nova、Atlas、Bram、Iris 对需求做只读文档质量与代码质量审查，基于核验后的 Git 快照生成统一 report-data.json，再由固定模板渲染 HTML 与 Markdown 报告；HTML 与数据提交到 sekeuitest 的 test 分支，Markdown 更新 Cumora 同名当前主文档。不用于普通 PR 审查，不执行 UT/TC 或部署核验，不输出通过/不通过结论。
compatibility: Windows 10/11; Python 3.10+; Git; PyYAML recommended; python-docx / pypdf / fitz for source document parsing; Cumora agent with local repo access.
---

# Cumora Requirement Review (v5)

把 v5 审查规范变成可执行流程。完整规范在 `references/spec-v5.md`；本文件只放触发、流程、命令、角色交接和硬约束。

## 边界与原则

- **只有 Nova 启动 run。** Atlas、Bram、Iris 收到同一条群消息时不要各自建 run，等 Nova 分派。
- **只读审查。** 不修改业务代码、需求文档、阶段文档或开发者工作区；唯一写操作是通过 `publish` 在独立 worktree 写入 `sekeuitest/docs/审查报告/`，以及 Nova 通过 Cumora 文档能力维护每个 `requirement_key` 的唯一主 Markdown。
- **只审文档质量与代码质量。** 审查范围为源需求、阶段一至阶段四文档，以及关联提交代码（代码实现、接口与链路、模块交互、产品体验四个视角）。不采集 UT 覆盖率、不执行测试或 TC、不核验部署版本、不做 AC 基线、不设置独立复核/状态/生命周期，不输出通过或不通过结论。
- **先核验再取数。** 远端核验失败、源需求不可读、全部业务仓无关联提交、没有命中阶段文档时中止，不生成空报告或残缺报告。
- **模板固定，数据驱动。** Agent 只产出审查数据；`build-report`、`validate`、`render` 统一计算统计并用固定模板生成 HTML 与 Markdown；Agent 不手写报告版式，不改固定模板。
- **报告偏向数据。** 只呈现问题事实、证据、建议动作、处理方案与验收标准；最终处置由人判断。

## 先确认触发

直接触发：

```text
/review 4187
/review #4187
/review 4187 4201
4187 需求已完成
#4187 开发完成
```

以下情况先向触发人确认，不直接运行：

- 消息混有日期、订单号、MR 号等数字，无法判断哪些是需求号；
- 缺少需求号，或需求号在当前配置和文档中不存在；
- 同一需求号对应多个无法合并的业务范围。

`!4187` 是 MR 编号，不是需求号。需求号统一去重、转整数、按数值升序，形成唯一 `requirement_key`（例如 `4187-4201`）。只有需求号、没有完成语义的消息不自动启动。

## 安装与自检

本文件中的 `scripts/...`、`references/...`、`config/...` 都相对技能根目录。安装后通常在 Agent home 下的 `.claude\skills\cumora-requirement-review`、`.opencode\skills\...` 或 `.agents\skills\...`。

```powershell
.\scripts\install.ps1 -AgentHome C:\Users\zijun\.cumora\agents\nova-16f4 -Flavor auto -Force
```

`install.ps1` 只写入该 Agent home 的 skills 目录；更新时保留已有 `review.config.json`。没有配置时从 `config/review.config.example.json` 创建。

```powershell
python scripts\review_runner.py doctor --config review.config.json --json
```

`doctor` 检查 Python/Git、模板、配置仓库远端可达性与 Python 文档解析依赖；`errors` 非空时停止，`warnings` 可按实际情况继续。

配置优先级：`--config <path>` → 环境变量 `REVIEW_CONFIG` → 技能根目录 `review.config.json` → `config/review.config.example.json`。关键配置块：

- `temp_root`、`timezone`（默认 `Asia/Shanghai`）；
- `sekeuitest{path,branch,report_root,cumora_folder}`：文档与报告仓库；
- `repos[]`：业务代码仓库及 `branch`，默认四个 recircle 仓库；`sekeuitest` 由 `sekeuitest` 块配置，不作为业务提交来源；
- `publish.branch`、`publish.require_yes`；
- `agents[]`：Nova/Atlas/Bram/Iris 的 model 与 `prompt_version="v5"`。

## 主流程

以下所有命令都可加 `--json`。`<run-dir>` 由 `init-run` 输出。

### 1. 建只读快照

```powershell
python scripts\review_runner.py init-run --requirements 4187 4201 --config review.config.json --json
```

`init-run` 对 `sekeuitest` 与所有配置业务仓执行 `git ls-remote` → `git fetch` → 再次 `ls-remote`，确认前后远端 SHA 与实际抓取 SHA 一致，再在 `<temp_root>/<run-id>/repos/<repo>` 创建 detached 只读 worktree。任一步失败即中止。结果在 `<run-dir>/run-manifest.json`。

### 2. 扫描关联提交并固定代码范围

```powershell
python scripts\review_runner.py scan --run <run-dir> --json
```

`scan` 只在已核验的业务仓快照中扫描：

- 提交标题按数字边界匹配需求号（`4187` / `#4187`）；`14187`、`41870`、`!4187` 不命中；
- 只有提交正文出现需求号、或标题未带需求号的提交列为 `suspicious_commits`，不自动纳入；
- 需求之后修改了相关文件但标题未带需求号的提交列为 `suspected_fix_candidates`，不自动纳入；
- 带需求号的 merge 提交只列出 `merge_candidates`，不自动纳入；
- 人工确认后重新运行：

```powershell
python scripts\review_runner.py scan --run <run-dir> `
  --confirmed-grep recircle-platform:<sha> `
  --confirmed-suspected recircle-platform:<sha> `
  --confirmed-merge recircle-platform:<sha> `
  --confirmed-by "<确认人>" `
  --json
```

确认项默认按提交信息与文件重叠推断归属需求；需要明确映射时，可在 `<sha>` 后追加 `:<需求号列表>`，例如 `recircle-platform:<sha>:4187,4189`。

`--dependency <repo>:<path>` 只作为理解上下文记录在 `context_files`，不计入提交/文件统计。输出 `scan.json` 与 `change-set.json`；没有任何可纳入提交时返回 `ok=false`，停止且不生成报告。个别需求无提交允许，其提交数/文件数为 0，负责人为“未指定”。

### 3. 定位文档与源需求，提取源需求正文

```powershell
python scripts\review_runner.py index-docs --run <run-dir> --json
python scripts\review_runner.py source-text --run <run-dir> --json
```

`index-docs` 在 `sekeuitest` 快照中：

- 排除 `docs/_meta/`、`docs/源需求/`、`docs/审查报告/`；
- 仅按 front-matter `requirements` 与目标需求交集命中阶段一至阶段四；阶段五至阶段七不纳入；
- 从命中阶段文档的 `source` 引用解析去重源需求文档（兼容仓库相对路径、相对文档目录、`docs/源需求/` 下文件名）；被引用的源需求缺失或无法读取时中止；
- 端 / 模块只从阶段文档路径 `docs/<端>/<模块>/...` 推导；多个需求取并集并按 §2.4 形成 `跨端` / `跨模块` 落库分桶；
- 输出 `docs-index.json`，含文档范围、源需求范围、端/模块、标题提示与 front-matter/路径异常供审查角色判断。

`source-text` 用 `python-docx` / `pypdf` / `fitz` 提取源需求正文、表格与标题到 `logs/source-text/`；任一源需求不可读时返回 `ok=false`，停止审查。源需求是扫描件且无文本时不要编造内容，也不要自动调用 OCR；按不可读处理并反馈。

### 4. 分派四个角色独立审查

Nova 先读 `references/roles/nova.md`，并把以下任务发给 Atlas、Bram、Iris：

```text
run-id: <id>
requirements: 4187, 4201
role: Atlas / Bram / Iris
run-dir: <run-dir>
inputs: run-manifest.json, scan.json, change-set.json, docs-index.json, logs/source-text/all-sources.txt
spec: references/spec-v5.md
output: agents/<role>.json
```

各角色输出 `agents/<role>.json`，结构见 `references/schemas/role-output.schema.json`：

```json
{
  "role": "Atlas",
  "checkedScope": {
    "documents": ["docs/.../需求文档.md"],
    "views": ["代码实现", "接口与链路"],
    "repos": ["recircle-platform"]
  },
  "issues": []
}
```

| 角色 | 文档主审范围 | 代码视角 | 输出 |
| --- | --- | --- | --- |
| Nova | 源需求、阶段一、阶段四，跨阶段完整性与一致性 | 不作为代码角色另提代码问题 | `agents/nova.json`、合并后的 `merged-issues.json` |
| Atlas | 阶段三技术方案及跨阶段一致 | 代码实现、接口与链路 | `agents/atlas.json` |
| Bram | 跨需求/跨模块/跨仓边界、历史数据、迁移回滚、异常场景 | 模块交互 | `agents/bram.json` |
| Iris | 阶段二 UI 文档、交互/文案/权限可见性/体验一致性与可访问性 | 产品体验 | `agents/iris.json` |

每条问题按 `references/spec-v5.md` §6 写全字段：`area`、`severity`、`needsDecision`、`requirements`、`title`、`description`、`impact`、`recommendation`、`fixPlan`、`acceptance[]`、`recorder`、`dimensions[]`、`evidence[]`；文档问题加 `stage`、`evidenceLevel`，代码问题加 `perspective`、`repo`、可选 `relatedPerspectives[]`。不填 `id` 或留空，由 Nova 合并时统一编号。不要写负责人、状态、复核、生命周期、置信度、AC 编号、结论、AI 提示词正文。

### 5. 合并问题并组装报告数据

Nova 合并四个角色的输出：

1. 每个角色的 `checkedScope` 必须存在且真实；没有问题可为空数组，但不得省略范围。
2. 同区域且同根因、受影响需求有交集的问题合并为一条：需求取并集升序，严重度取最高，`needsDecision` 有任一为是则取是，证据按 `ref+quote` 去重，`recommendation`、`fixPlan`、`acceptance` 保持一套一致方案；代码问题保留最直接主视角，其他视角并入 `relatedPerspectives`。
3. 文档问题与代码问题不跨区域合并。
4. 写入 `<run-dir>/merged-issues.json`（问题数组，或 `{"issues":[...]}`）。可保留已给的 `DOC-01…` / `CODE-01…` 编号；缺失时 `build-report` 按区域自动编号并统一排序。

```powershell
python scripts\review_runner.py build-report --run <run-dir> --json
python scripts\review_runner.py validate --run <run-dir> --json
```

`build-report` 从 `manifest`、`change-set.json`、`docs-index.json` 自动计算需求标题、负责人（真实提交作者，多提交人用 ` / ` 连接，无提交为“未指定”）、每需求提交/文件/提交人/仓库、全局去重统计、端/模块分组，并写入唯一 `<run-dir>/report-data.json`。`validate` 必须 `ok=true`；任何字段、词表、统计、范围、敏感信息或禁用字段校验失败都不得渲染或发布。

### 6. 固定模板渲染

```powershell
python scripts\review_runner.py render --run <run-dir> --json
```

`render` 用 `references/templates/report.template.html` 与固定 Markdown 渲染逻辑，从同一份 `report-data.json` 生成：

- `<run-dir>/rendered/<requirement_key>-<YYYYMMDD-HHmmss>-审查报告.html`
- `<run-dir>/rendered/<requirement_key>-<YYYYMMDD-HHmmss>-data/report-data.json`
- `<run-dir>/rendered/<requirement_key>-审查报告.md`（供发布到 Cumora 当前主文档）

报告固定包含三块：审查概览、评审问题、评审范围。问题列表与详情展示负责人、证据等级/需人工决策提示、建议动作、证据与引用、AI 提示词（`needsDecision=false` 为“AI 修复提示词”，`true` 为“AI 决策辅助修复提示词”，默认折叠并可复制）。HTML 与 Markdown 不保存 AI 提示词正文，由渲染器按同一规则实时生成。

### 7. 发布 HTML 与数据到文档仓库

```powershell
python scripts\review_runner.py publish --run <run-dir> --dry-run --config review.config.json --json
python scripts\review_runner.py publish --run <run-dir> --yes --config review.config.json --json
```

`publish --yes` 重新核验 `sekeuitest` 远端，基于最新 `origin/test` 建立独立发布 worktree，只写入：

```text
<report_root>/<端或跨端>/<模块或跨模块>/
  <requirement_key>-<YYYYMMDD-HHmmss>-审查报告.html
  <requirement_key>-<YYYYMMDD-HHmmss>-data/report-data.json
```

只 stage 这两个文件，提交信息为 `docs(review): add <YYYYMMDD-HHmmss>`（不含需求号），推送被拒时基于最新远端重放最多 2 次，禁止 force push、禁止改动开发者主工作区、不创建 `index.md`、不把 Markdown 或 manifest 放进 `-data/`。推送后核验远端 commit 与两个文件存在。若用户明确要求不提交，跳过 `publish --yes`（最多 `--dry-run`）。

### 8. 更新 Cumora 当前主 Markdown 并清理

HTML 发布成功后，Nova 读取 `<run-dir>/rendered/<requirement_key>-审查报告.md`，通过 Cumora 云文档能力创建或覆盖当前主文档 `<requirement_key>-审查报告.md`（放入 `sekeuitest.cumora_folder` 对应目录，默认“审查报告”），并核验写入结果。同一需求集合只维护一份当前主文档，不建时间戳历史；历史以 Git 中的 HTML 与数据目录为准。

```powershell
python scripts\review_runner.py cleanup --run <run-dir> --yes --json
```

`cleanup` 只移除本次 run 的临时快照 worktree 与发布 worktree，保留 run 目录和 `rendered/` 产物。`--delete-run` 仅在确认不再需要本地证据且 run 位于 `temp_root` 内时使用。HTML 或 Cumora 任一步失败，都如实反馈成功部分与失败原因，不写虚假链接、不声称完整发布。

## 停止条件

遇到以下情况停止并反馈触发人，不硬跑、不生成残缺报告：

- `doctor` 有阻断错误，或任一配置仓远端核验失败；
- 消息需求号有歧义，或 `!4187` 被当成需求号；
- 业务仓全部无关联提交；
- 没有任何命中的阶段一至阶段四文档；
- 被阶段文档引用的源需求文件缺失、格式不支持或无法读取；
- `validate` 有错误、发现敏感信息或凭据，或 `publish` 发现范围外改动/重试仍失败。

停止时用简短消息说明：run-id（如有）、停止环节、原因、需要谁处理。

## Cumora 协作

- 回长消息使用 Cumora 运行时回复工具；回群只发简短统计、已核验报告路径和失败说明，不贴完整日志、命令输出或凭据。
- 只有 Nova 建 run；其他 Agent 看到同一条群消息时等任务。
- 回群内容可包含：需求集合、问题总数与文档/代码/人工决策数量、HTML 路径、Cumora 当前主文档名、run-id。不输出“通过/不通过”等 AI 判定。
- 机器离线、Cumora daemon 未运行、Agent 无 host access 时自动化不会发生；如实告知，不伪造结果。

## 参考

- 完整规范：`references/spec-v5.md`
- 角色提示：`references/roles/nova.md`、`atlas.md`、`bram.md`、`iris.md`
- 固定模板：`references/templates/report.template.html`、`report.template.md`
- 数据契约：`references/schemas/report-data.schema.json`、`change-set.schema.json`、`run-manifest.schema.json`、`role-output.schema.json`
- 配置示例：`config/review.config.example.json`
- 安装脚本：`scripts/install.ps1`
