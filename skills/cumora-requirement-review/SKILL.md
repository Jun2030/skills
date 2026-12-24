---
name: cumora-requirement-review
description: Cumora 群内明确“需求已完成 / 开发完成 + 需求号”，或出现 /review 4187、/review #4187、多需求 /review 4187 4201 时使用。按 v6 规范组织 Nova、Atlas、Bram、Iris 完成只读文档/代码审查，默认同时执行 UT 行与分支覆盖率采集、阶段四全部用例的本地 ego-browser 真实执行，并通过固定模板生成统一的 HTML/Markdown 报告。支持 --no-ut、--no-tc 显式跳过；不用于普通 PR 审查或部署核验。
compatibility: Windows 10/11; Python 3.10+; Git; PyYAML recommended; python-docx / pypdf / fitz for source document parsing; Cumora agent with local repo access.
---

# Cumora Requirement Review (v6)

把 v6 审查规范变成可执行流程。完整规则、UT/TC 扩展、跳过状态、对比口径与报告契约统一见 `references/spec-v6.md`。

## 边界与原则

- **只有 Nova 启动 run。** Atlas、Bram、Iris 收到同一条群消息时不要各自建 run，等 Nova 分派。
- **只读审查。** 不修改业务代码、需求文档、阶段文档或开发者工作区；唯一写操作是通过 `publish` 在独立 worktree 写入 `sekeuitest/docs/审查报告/`，以及 Nova 通过 Cumora 文档能力维护每个 `requirement_key` 的唯一主 Markdown。
- **审查范围。** 源需求、阶段一至阶段四文档以及关联提交代码（代码实现、接口与链路、模块交互、产品体验四个视角）。不核验部署版本、不做 AC 基线、不设置独立复核/生命周期，不对审查问题输出“通过/不通过”结论。
- **默认全跑。** `/review` 默认依次运行四角色审查、UT 覆盖率与阶段四 TC 真实执行。`--no-ut`、`--no-tc` 仅供用户显式关闭对应增量；关闭后仍输出 v6 报告，并显示“用户选择未执行”，不降级为旧版三章节模板。
- **谁执行扩展。** 不新增角色。Nova 负责工作范围、阶段四规范校验、声明式计划编译与串行调度；受控执行器调用可见 `ego-browser` TaskSpace。Atlas、Bram、Iris 始终保持只读审查。
- **TC 数据约束。** 阶段四有效文档中的全部用例均执行，不按 P0/P1 筛选。测试业务对象只能由业务 API 创建，可保留、不要求删除；直接写库必须为 0。`%USERPROFILE%\.config\recircle\test-db.json` 只用于测试环境识别与只读断言，禁止回显凭据。
- **失败隔离。** UT 或 TC 失败不阻断四角色审查；TC 文档不符合 `STAGE4_TEST_CASE_SPEC.md` 时标 `DOC_SCHEMA_INVALID` 并只阻断 TC，审查与 UT 继续。
- **先核验再取数。** 远端核验失败、源需求不可读、全部业务仓无关联提交、没有命中阶段文档时中止，不生成空报告或残缺报告。
- **模板固定，数据驱动。** Agent 只产出审查数据与归一化执行结果；`build-report`、`validate`、`render` 统一计算统计并用固定 v6 模板生成 HTML 与 Markdown。不得手写版式、伪造指标或绕过校验。
- **报告偏向数据。** 审查问题呈现事实、证据、建议动作、处理方案与验收标准；UT/TC 只呈现原始执行结果与证据，不形成需求级“通过/不通过”结论。

## 先确认触发

直接触发：

```text
/review 4187
/review #4187
/review 4187 4201
/review 4187 4201 --no-ut
/review 4187 4201 --no-tc
/review 4187 4201 --no-ut --no-tc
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
python scripts\review_runner.py doctor --config review.config.json --no-tc --json
```

`doctor` 检查 Python/Git、模板、配置仓库远端可达性与 Python 文档解析依赖；`errors` 非空时停止，`warnings` 可按实际情况继续。UT/TC 可选依赖或 TC 环境异常仅记 `warnings`，可用 `--no-ut` / `--no-tc` 显式跳过对应前置检查，不阻断核心审查。

配置优先级：`--config <path>` → 环境变量 `REVIEW_CONFIG` → 技能根目录 `review.config.json` → `config/review.config.example.json`。关键配置块：

- `temp_root`、`timezone`（默认 `Asia/Shanghai`）；
- `sekeuitest{path,branch,report_root,cumora_folder}`：文档与报告仓库；
- `repos[]`：业务代码仓库及 `branch`，默认四个 recircle 仓库；`sekeuitest` 由 `sekeuitest` 块配置，不作为业务提交来源；
- `publish.branch`、`publish.require_yes`、`publish.evidence`（默认开启并发布脱敏限流后的执行证据，`maxFileBytes` / `maxTotalBytes` 控制单文件与总量上限，`enabled=false` 可关闭）；
- `execution.ut`：默认执行、行与分支覆盖率口径；
- `execution.tc`：默认执行、`ego-browser`、sekeuitest 环境 profile、可选 `browserProfileId`（留空时自动创建并清理本次专用 profile）、阶段四规范路径、仅 API 造数、保留测试对象、执行全部用例、只读测试库配置路径；
- `agents[]`：Nova/Atlas/Bram/Iris 的 model 与 `prompt_version="v6"`。

## 主流程

以下所有命令都可加 `--json`。`<run-dir>` 由 `init-run` 输出。

### 1. 建只读快照

```powershell
python scripts\review_runner.py init-run --requirements 4187 4201 --config review.config.json --json
python scripts\review_runner.py init-run --requirements 4187 4201 --no-ut --no-tc --config review.config.json --json
```

`init-run` 对 `sekeuitest` 与所有配置业务仓执行 `git ls-remote` → `git fetch` → 再次 `ls-remote`，确认前后远端 SHA 与实际抓取 SHA 一致，再在 `<temp_root>/<run-id>/repos/<repo>` 创建 detached 只读 worktree。同时写入 `manifest.execution`：默认 `UT`、`TC` 均请求执行；`--no-ut` / `--no-tc` 只把对应项写为 `SKIPPED_BY_USER`。任一步失败即中止。结果在 `<run-dir>/run-manifest.json`。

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
spec: references/spec-v6.md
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

每条问题按 `references/spec-v6.md` §6 写全字段：`area`、`severity`、`needsDecision`、`requirements`、`title`、`description`、`impact`、`recommendation`、`fixPlan`、`acceptance[]`、`recorder`、`dimensions[]`、`evidence[]`；文档问题加 `stage`、`evidenceLevel`，代码问题加 `perspective`、`repo`、可选 `relatedPerspectives[]`。不填 `id` 或留空，由 Nova 合并时统一编号。不要写负责人、状态、复核、生命周期、置信度、AC 编号、结论、AI 提示词正文。

### 5. 执行 UT 覆盖率

仅当 `manifest.execution.ut.requested=true` 时执行：

```powershell
python scripts\review_runner.py execute-ut --run <run-dir> --config review.config.json --json
```

执行器从 `change-set.json` 确定受影响仓库和模块，对每个受影响模块运行完整单测与覆盖率采集，并将需求变更主口径、整模块参考口径、单测数量/失败数/耗时、命令记录与证据路径写成 `<run-dir>/ut-result.json`，格式见 `references/spec-v6.md` §7.4。单测断言失败但命令完整结束时仍可为 `COMPLETED`，保留失败数；命令中断、报告缺失或解析失败记 `PARTIAL`/`FAILED`/`BLOCKED`，不生成主指标。`runId`、`scopeKey`、`comparison` 留给 `build-report` 计算；Agent 不手工填写基线或上次数据。

`manifest.execution.ut.requested=false` 时不扫描 UT 工具、不编译、不执行测试，也不生成 `ut-result.json`。

### 6. 执行阶段四 TC 真实执行

仅当 `manifest.execution.tc.requested=true` 时执行：

```powershell
python scripts\review_runner.py discover-api --run <run-dir> --config review.config.json --json
python scripts\review_runner.py prepare-tc-plan --run <run-dir> --emit-actions-template <run-dir>\tc-actions.template.json --config review.config.json --json
python scripts\review_runner.py prepare-tc-plan --run <run-dir> --actions <run-dir>\tc-actions.json --config review.config.json --json
python scripts\review_runner.py execute-tc --run <run-dir> --config review.config.json --json
```

执行前置与约束：

1. `prepare-tc-plan --emit-actions-template` 在本次 `sekeuitest` 快照定位目标需求的全部阶段四文档，按 `docs/_meta/STAGE4_TEST_CASE_SPEC.md` 与模板校验版本日志、9 列结构和 `TC-NNN`（单文档内唯一、跨文档可重名），并列出全部用例。任一目标文档不合格即标 `DOC_SCHEMA_INVALID`，只阻断 TC；不改写文档。
2. Nova 按 `references/schemas/tc-actions.schema.json` 为全部用例编写 `tc-actions.json`：每条用例必须填写与阶段四文档一致的 `documentPath`（与 `id` 组成唯一键）；从 `api-capabilities.json` 中 `allowed=true` 的能力选择造数接口，映射受控浏览器动作与只读断言；无法可靠映射的用例保留并填写 `blockedReason`。不得按 P0/P1 筛选、删除用例、执行时改写步骤/预期或另写独立脚本。
3. `prepare-tc-plan --actions` 校验全部用例覆盖、来源摘要和动作结构后生成 `tc-plan.json`。受控执行器按计划逐条调用可见 `ego-browser` TaskSpace，保存截图、浏览器日志、API/DB 断言日志与结果。
4. 默认每次 run 自动创建非默认专用 `ego-browser` profile，在可见页面中只登录一次，内存复用 token 与菜单上下文，结束时只清理本次自建 profile。不得另走独立 API 登录；凭据、cookie、token 不落盘、不回显。
5. 测试对象只能通过业务 API 创建；禁止直接写库。`%USERPROFILE%\.config\recircle\test-db.json` 仅用于测试环境识别和只读断言，凭据不得输出。创建对象使用 `RV6-<run-id>-<文档短标识>-<TC编号>-<序号>` 前缀（文档短标识按计划文档顺序为 `d01`、`d02`…），可保留不删除；fixture 禁止系统/身份字段。
6. 将计划用例与逐项结果、通过/失败/阻塞/未执行计数、API 创建/保留对象数、`directWrites=0`、只读断言数、截图/日志数、TaskSpace 会话、对象前缀和证据目录写入 `<run-dir>/tc-result.json`，格式见 `references/spec-v6.md` §8.6。
7. API 准入采用自动发现 + 确定性规则 + 失败关闭，无人工白名单环节；缺少可靠创建能力或所需菜单上下文时记 `BLOCKED`/用例 `blocked`，不猜测造数。

`manifest.execution.tc.requested=false` 时不校验执行前置、不发现 API、不创建数据、不启动 `ego-browser`，也不生成 `tc-result.json`。

### 7. 合并问题并组装报告数据

Nova 合并四个角色的输出：

1. 每个角色的 `checkedScope` 必须存在且真实；没有问题可为空数组，但不得省略范围。
2. 同区域且同根因、受影响需求有交集的问题合并为一条：需求取并集升序，严重度取最高，`needsDecision` 有任一为是则取是，证据按 `ref+quote` 去重，`recommendation`、`fixPlan`、`acceptance` 保持一套一致方案；代码问题保留最直接主视角，其他视角并入 `relatedPerspectives`。
3. 文档问题与代码问题不跨区域合并。
4. 写入 `<run-dir>/merged-issues.json`（问题数组，或 `{"issues":[...]}`）。可保留已给的 `DOC-01…` / `CODE-01…` 编号；缺失时 `build-report` 按区域自动编号并统一排序。

```powershell
python scripts\review_runner.py build-report --run <run-dir> --json
python scripts\review_runner.py validate --run <run-dir> --json
```

`build-report` 从 `manifest`、`change-set.json`、`docs-index.json` 自动计算需求标题、负责人、每需求代码统计、全局统计和端/模块分组，并读取请求对应的 `ut-result.json` / `tc-result.json`：

- 为 UT 计算 `scopeKey`，扫描本次 `sekeuitest` 快照内已发布报告的 `*-data/report-data.json`，在同一 `scopeKey` 的历史记录中计算基线（首次 v6 执行）与上次（最近一次 v6 执行）；无同范围数据时对应项置空。
- 已请求但缺少结果文件时写 `BLOCKED`，未请求时强制 `SKIPPED_BY_USER` 且数据为 `null`。
- 已请求但状态为 `PARTIAL`、`FAILED` 或 `BLOCKED` 时，保留状态、进度、错误与可用的 `evidence.summary` / `evidence.evidencePath`；`utData` / `tcData` 为 `null`，不生成主指标或空图。
- TC 校验计划用例数、明细汇总、`(documentPath, id)` 唯一性、`directWrites=0`、对象数量关系和证据字段；跨文档重名时报告“用例执行明细”增加“归属文档”整列，无重名时不显示该列。

最终写入唯一 `<run-dir>/report-data.json`。`validate` 必须 `ok=true`；任何字段、词表、统计、范围、敏感信息或禁用字段校验失败都不得渲染或发布。

### 8. 固定模板渲染

```powershell
python scripts\review_runner.py render --run <run-dir> --json
```

`render` 用 `references/templates/report.template.html`、`report.v6.css`、`report.v6.js` 与固定 Markdown 渲染逻辑，从同一份 `report-data.json` 生成：

- `<run-dir>/rendered/<requirement_key>-<YYYYMMDD-HHmmss>-审查报告.html`
- `<run-dir>/rendered/<requirement_key>-<YYYYMMDD-HHmmss>-data/report-data.json`
- `<run-dir>/rendered/<requirement_key>-审查报告.md`（供发布到 Cumora 当前主文档）

报告固定包含五块：`01 审查概览`、`02 评审问题`、`03 UT 覆盖率`、`04 TC 真实执行`、`05 评审范围`。既有严重度图、区域图、问题 explorer/详情和范围模块结构与交互保持不变。UT/TC 已请求时按状态显示指标或跳过/失败面板；未请求时明确显示“用户选择未执行”，不显示 `0%` 或空图。HTML 与 Markdown 不保存 AI 提示词正文，由渲染器按同一规则实时生成。

### 9. 发布 HTML 与数据到文档仓库

```powershell
python scripts\review_runner.py publish --run <run-dir> --dry-run --config review.config.json --json
python scripts\review_runner.py publish --run <run-dir> --yes --config review.config.json --json
```

`publish --yes` 重新核验 `sekeuitest` 远端，基于最新 `origin/test` 建立独立发布 worktree，默认只写入并 stage 报告目录内允许的文件：

```text
<report_root>/<端或跨端>/<模块或跨模块>/
  <requirement_key>-<YYYYMMDD-HHmmss>-审查报告.html
  <requirement_key>-<YYYYMMDD-HHmmss>-data/report-data.json
  .data/evidence/
    ...
    evidence-index-<run-id>.json
```

执行证据发布默认开启（`publish.evidence.enabled=true`），存在证据时写入 `.data/evidence/`；证据按类型脱敏与限流（文本脱敏、二进制按大小上限处理），单文件与总量上限由 `publish.evidence.maxFileBytes`（默认 5 MiB）和 `publish.evidence.maxTotalBytes`（默认 30 MiB）控制，跳过与截断记录在 `evidence-index-<run-id>.json`。可通过 `publish.evidence.enabled=false` 显式关闭证据发布。

提交信息为 `docs(review): add <YYYYMMDD-HHmmss>`（不含需求号），推送被拒时基于最新远端重放最多 2 次，禁止 force push、禁止改动开发者主工作区、不创建 `index.md`、不把 Markdown 或 manifest 放进 `-data/`。推送后核验远端 commit 与全部已发布文件存在。若用户明确要求不提交，跳过 `publish --yes`（最多 `--dry-run`）。

### 10. 更新 Cumora 当前主 Markdown 并清理

HTML 发布成功后，Nova 读取 `<run-dir>/rendered/<requirement_key>-审查报告.md`，通过 Cumora 云文档能力创建或覆盖当前主文档 `<requirement_key>-审查报告.md`（放入 `sekeuitest.cumora_folder` 对应目录，默认“审查报告”），并核验写入结果。同一需求集合只维护一份当前主文档，不建时间戳历史；历史以 Git 中的 HTML 与数据目录为准。

```powershell
python scripts\review_runner.py cleanup --run <run-dir> --yes --json
```

`cleanup` 只移除本次 run 的临时快照 worktree 与发布 worktree，保留 run 目录和 `rendered/` 产物。`--delete-run` 仅在确认不再需要本地证据且 run 位于 `temp_root` 内时使用。HTML 或 Cumora 任一步失败，都如实反馈成功部分与失败原因，不写虚假链接、不声称完整发布。

## 停止条件

核心审查遇到以下情况停止并反馈触发人，不硬跑、不生成残缺报告：

- `doctor` 有阻断错误，或任一配置仓远端核验失败；
- 消息需求号有歧义，或 `!4187` 被当成需求号；
- 业务仓全部无关联提交；
- 没有任何命中的阶段一至阶段四文档；
- 被阶段文档引用的源需求文件缺失、格式不支持或无法读取；
- `validate` 有错误、发现敏感信息或凭据，或 `publish` 发现范围外改动/重试仍失败。

扩展能力按以下边界降级，不阻断核心审查：

- UT 单测失败但命令完整结束：保留失败数，仍可形成覆盖率报告；
- UT 命令异常、覆盖率报告缺失：UT 记 `PARTIAL`/`FAILED`/`BLOCKED`，不生成指标；
- 阶段四文档不符合规范：TC 记 `BLOCKED` 且消息含 `DOC_SCHEMA_INVALID`，不执行用例；
- TC API 能力、测试环境或浏览器失败：TC 记 `BLOCKED`/`FAILED`，保留错误摘要与已有证据；
- 某个扩展已请求但未完成时，不得静默改写成“用户选择未执行”。

停止时用简短消息说明：run-id（如有）、停止环节、原因、需要谁处理。

## Cumora 协作

- 回长消息使用 Cumora 运行时回复工具；回群只发简短统计、已核验报告路径和失败说明，不贴完整日志、命令输出或凭据。
- 只有 Nova 建 run；其他 Agent 看到同一条群消息时等任务。
- 回群内容可包含：需求集合、执行组合、问题总数与文档/代码/人工决策数量、UT 行/分支覆盖率或未完成状态、TC 通过/失败或未完成状态、HTML 路径、Cumora 当前主文档名、run-id。不输出审查问题“通过/不通过”等 AI 判定。
- 机器离线、Cumora daemon 未运行、Agent 无 host access 时自动化不会发生；如实告知，不伪造结果。

## 参考

- 完整规范：`references/spec-v6.md`
- 角色提示：`references/roles/nova.md`、`atlas.md`、`bram.md`、`iris.md`
- 固定模板：`references/templates/report.template.html`、`report.v6.css`、`report.v6.js`、`report.template.md`
- 数据契约：`references/schemas/report-data.schema.json`、`change-set.schema.json`、`run-manifest.schema.json`、`role-output.schema.json`、`tc-actions.schema.json`
- 配置示例：`config/review.config.example.json`
- 安装脚本：`scripts/install.ps1`
