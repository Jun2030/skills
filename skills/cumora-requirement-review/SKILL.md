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
- **谁执行扩展。** 不新增角色。Nova 负责工作范围、阶段四规范校验与声明式计划编译；受控执行器调用可见 `ego-browser` TaskSpace，并在每次执行前自动预检同一专用 profile 下的 worker 并发数。Atlas、Bram、Iris 始终保持只读审查。
- **TC 数据约束。** 阶段四有效文档中的全部用例均执行，不按 P0/P1 筛选。测试环境内业务接口不设白名单，缺数据优先查已有复用、没有再调用业务 API 逐级向上游造数；`delete/remove` 与 `cancel/invalid/close/unaudited` 等终结类操作只允许作用于本条用例自建对象。直接写库必须为 `0`；DB 只读优先用 API 替代，仅页面与查询 API 都拿不到所需字段时才兜底并必须填写原因、在报告中标注 `数据库只读兜底`。`%USERPROFILE%\.config\recircle\test-db.json` 禁止回显凭据。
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

`install.ps1` 只写入该 Agent home 的 skills 目录；`-Force` 更新时保留已有 `review.config.json` 与 `config/tc-credentials.json`（本地 TC 登录凭据，不入库）。没有配置时分别从 `config/review.config.example.json`、`config/tc-credentials.example.json` 参考创建。

```powershell
python scripts\review_runner.py doctor --config review.config.json --json
python scripts\review_runner.py doctor --config review.config.json --no-tc --json
```

`doctor` 检查 Python/Git、模板、配置仓库远端可达性与 Python 文档解析依赖；`errors` 非空时停止，`warnings` 可按实际情况继续。UT/TC 可选依赖或 TC 环境异常仅记 `warnings`，可用 `--no-ut` / `--no-tc` 显式跳过对应前置检查，不阻断核心审查。注意：若 `checks.tc_environment.valid=false` 或 `blockingForTc=true`（如 `v1web.base_url` 非测试 origin），说明后续 `discover-api` / `execute-tc` 会被 `TC_ENV_INVALID` 阻断，Nova 应提前向用户说明并让用户选择修复环境配置或显式 `--no-tc`，不要静默跳过。`v1app.base_url` 非法时看 `blockingForAppTc`：仅影响移动端或 `origin:"app"` 动作（见 §6）。

配置优先级：`--config <path>` → 环境变量 `REVIEW_CONFIG` → 技能根目录 `review.config.json` → `config/review.config.example.json`。关键配置块：

- `temp_root`、`timezone`（默认 `Asia/Shanghai`）；
- `sekeuitest{path,branch,report_root,cumora_folder}`：文档与报告仓库；
- `repos[]`：业务代码仓库及 `branch`，默认四个 recircle 仓库；`sekeuitest` 由 `sekeuitest` 块配置，不作为业务提交来源；
- `publish.branch`、`publish.require_yes`（`publish.evidence` 已停用，不再生成或发布 `evidence-summary.json`；仓库只接收 HTML、`report-data.json` 和 `TC-evidence/**/*.png`）；
- `execution.ut`：默认执行、行与分支覆盖率口径；
- `execution.tc`：默认执行、`ego-browser`、sekeuitest 环境 profile、可选 `browserProfileId`（留空时自动创建并清理本次专用 profile）、阶段四规范路径、仅 API 造数、保留测试对象、执行全部用例、只读测试库配置路径、可选 `credentialsFile`（默认 `config/tc-credentials.json`，支持相对技能根目录或绝对路径）；
- `agents[]`：Nova/Atlas/Bram/Iris 的 model 与 `prompt_version="v6"`。

## 主流程

以下所有命令都可加 `--json`。`<run-dir>` 由 `init-run` 输出。

**每次审查都从 `init-run` 创建新 run。** 即使需求号完全相同，重新审查也要重新核验远端、建立快照，并使用本次返回的 `run_dir`。同一次审查中恢复后续步骤时，先查看 `run-manifest.json` 的 `scan_status`，成功后直接复用本次扫描结果。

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

每个 run 只允许启动一次 `scan`。首次执行时一次传齐所有 `--dependency`。按 `scan_status` 处理：

- `pending`：可启动扫描。旧版 run 尚未写入该字段时，查看 `scan.json` 的 `status`。
- `running`：等待当前扫描结束。确认扫描进程已中断时，用 `init-run` 开始新审查。
- `ok`：使用该 run 的 `change-set.json` 继续 `index-docs` 或恢复后续步骤。需要调整扫描范围时新建 run。
- `failed` 或 `not_found`：停止并反馈原因，修正后通过 `init-run` 重新审查。

重复或并发发起的第二次扫描会被拒绝。报告生成、校验、渲染及发布均要求扫描成功，且 `change-set.json` 的 `run_id` 与当前 run 一致。

- 只纳入标题按数字边界命中目标需求号的非合并提交。`4187`、`#4187` 命中，`14187`、`41870`、`!4187` 排除。标题命中多个目标需求时，提交同时归属这些需求。
- 仅正文命中（`suspicious_commits`）、后续修改同一文件但标题未命中（`suspected_fix_candidates`）、合并提交（`merge_candidates`）仅供理解上下文。无需人工确认，也不得根据文件重叠或 AI 判断追加归属。
- 提交、文件、负责人和 UT 范围以 `change-set.json` 中的 `commits` 与 `files` 为准。

`--dependency <repo>:<path>` 只作为理解上下文记录在 `context_files`，不计入提交/文件统计。输出 `scan.json` 与 `change-set.json`；没有任何可纳入提交时返回 `ok=false`，停止且不生成报告。个别需求无提交允许，其提交数/文件数为 0，负责人为“未指定”。

### 3. 定位文档与源需求，提取源需求正文

```powershell
python scripts\review_runner.py index-docs --run <run-dir> --json
python scripts\review_runner.py source-text --run <run-dir> --json
```

`index-docs` 在 `sekeuitest` 快照中：

- 排除 `docs/_meta/`、`docs/源需求/`、`docs/审查报告/`；
- 仅按 front-matter `requirements` 与目标需求交集命中阶段一至阶段四；阶段五至阶段七不纳入；
- 按 §4.2 解析阶段文档的 `source` 并按路径去重。`docs/` 从快照根目录解析，`./` 和 `../` 从阶段文档所在目录解析，纯文件名优先查 `docs/源需求/`。带目录的引用必须保留完整路径。任一引用缺失或不可读时中止，反馈阶段文档和原始引用；
- 端 / 模块只从阶段文档路径 `docs/<端>/<模块>/...` 推导；多个需求取并集并按 §2.4 形成 `跨端` / `跨模块` 落库分桶；
- 每次索引开始时将 `docs-index.json` 置为 `pending`，成功后写入 `ok` 和文档范围、源需求范围、端/模块、标题提示与 front-matter/路径异常。索引成功后再运行 `source-text`。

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
evidence_rules:
  - "文档 ref: docs/...md（全文）| docs/...md:行号[-结束行] | docs/...md#章节（支持多级 A › B 或 #用例清单 TC-007）| docs/...md#章节:行号[-结束行]；不要把 :行号 写进路径本身。"
  - "代码 ref: <仓库>@<快照SHA>:<仓库相对路径>:<行号[-结束行]>。"
  - "quote 必须是从原文连续整段复制的最小必要子串（仅空白折叠）；严禁 ... / … / …… 省略中间内容、严禁改写或拼接不连续片段，跨表格单元格需保留提取文本中的 ' | ' 分隔。"
  - "允许引用 docs-index 的 documents / source_documents，以及 docs/_meta/STAGE4_TEST_CASE_SPEC.md、STAGE4_TEST_CASE_TEMPLATE.md 和配置 execution.tc.stage4Spec；其他未列入 docs-index 的 _meta 文件不能作 ref。"
  - "引用 .docx/.pdf 源需求时，quote 从 logs/source-text/ 提取文本（或解析器段落文本）复制，校验器不按 UTF-8 读二进制。"
  - "写完 agents/<role>.json 后先自跑：python scripts/review_runner.py validate --run <run-dir> --issues <run-dir>/agents/<role>.json --json；若报 quote 不匹配，按返回的 closest match 回快照复制原文修正后重跑，直到 ok=true 再提交给 Nova。"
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

每条问题按 `references/spec-v6.md` §6 写全字段：`area`、`severity`、`needsDecision`、`requirements`、`title`、`description`、`impact`、`recommendation`、`fixPlan`、`acceptance[]`、`recorder`、`dimensions[]`、`evidence[]`；文档问题加 `stage`、`evidenceLevel`，代码问题加 `perspective`、`repo`、可选 `relatedPerspectives[]`。不填 `id` 或留空（`null` 也允许），由 Nova 合并时统一编号。不要写负责人、状态、复核、生命周期、置信度、AC 编号、结论、AI 提示词正文。

**证据强规则（四角色都必须遵守）**：`quote` 必须整段连续复制原文，禁止省略号省略中间内容与改写；`*`、`**`、反引号与 `<br>` 的展示差异校验器会做等价处理，但不要自行增删文字。`ref` 中的 `#fragment` / `:行号` 只是优先定位提示，匹配不到时会回退全文精确匹配 `quote`。角色交付前必须先通过 `validate --run <run-dir> --issues <角色文件> --json`。

### 5. 执行 UT 覆盖率

仅当 `manifest.execution.ut.requested=true` 时执行：

```powershell
python scripts\review_runner.py execute-ut --run <run-dir> --config review.config.json --json
```

执行器从 `change-set.json` 确定受影响仓库和模块，对每个受影响模块运行完整单测与覆盖率采集，并将需求变更主口径、整模块参考口径、单测数量/失败数/耗时、命令记录与证据路径写成 `<run-dir>/ut-result.json`，格式见 `references/spec-v6.md` §7.4。单测断言失败但命令完整结束时仍可为 `COMPLETED`，保留失败数；命令中断、报告缺失或解析失败记 `PARTIAL`/`FAILED`/`BLOCKED`，不生成主指标。`runId`、`scopeKey`、`comparison` 留给 `build-report` 计算；Agent 不手工填写基线或上次数据。

依赖与失败分类说明（执行器已内置，无需手工干预）：

- Maven `-pl <module>` 自动补 `-am` 在同 reactor 内构建依赖模块（解决本地未 install `common.api` 导致的 `找不到符号`），自动注入 `MAVEN_OPTS=-Dfile.encoding=UTF-8` 并按 UTF-8/GBK 解码中文日志。
- Web 快照缺 `node_modules` 时，若源仓库存在 `node_modules`、锁文件 SHA-256 一致且 `.bin/vitest` 存在，会创建临时 junction/symlink 只读复用并在结束时只摘除链接本身；不自动执行 `pnpm install` / `npm install`。锁文件不一致或依赖不完整时按依赖未就绪失败；经 junction 复用源依赖时通过临时缓存重定向 wrapper（保持原 `cache:false` 语义）隔离 Vitest 缓存目录，避免改写源仓 `node_modules/.vitest`，不修改开发者工作区源码或配置。
- Web Vitest 由执行器直接调 `node <快照>/node_modules/vitest/vitest.mjs run ...`（`CI=true`、置空 `NODE_PATH`），不经 `pnpm run` 或 `.bin/vitest.CMD`，不触发包管理器版本切换/自动 install，也不串用源仓写死路径；仓库原 `vitest.config.*` 与断言保持原样不改。
- 失败模块在 `moduleOutcomes` 中标记 `status: "FAILED"` 并带 `category`（对应模块 `summary.json` 的 `failureCategory`）：`MISSING_TOOL`（命令缺失）、`MISSING_DEPENDENCY`（如 `vitest is not recognized`、缺依赖）、`COMPILE_FAILED`（如 `找不到符号`、`程序包...不存在`）、`TIMED_OUT`、`COMMAND_FAILED`、`COVERAGE_REPORT_MISSING`（单测已有有效 JUnit 结果，但覆盖率文件未生成；明细表显示真实单测通过/失败数）、`COVERAGE_REPORT_INVALID`（覆盖率文件存在但损坏、结构无效或遗漏变更生产文件）。Vitest Web 原配置未产出覆盖率且未超时时，会在系统 Temp 隔离临时 wrapper 配置中开启 `coverage.reportOnFailure=true` 重跑一次参考覆盖率（独立 JUnit/覆盖率/缓存路径，不改仓库原配置），写入 `referenceActual` 与证据 `reference/` 子目录（不计入主口径，`actual` 与 `utData` 保持 `null`；`provider: 'v8'` 时注明分支为块计数口径）。JUnit 缺失/0 字节/损坏时也会落盘 `run.log` 与异常详情。错误摘要抓根因行而非 `[Help 1]` 尾行。
- `PARTIAL` / `FAILED` 时 `execution.ut` 携带 `moduleOutcomes`（逐模块状态、原因分类、测试计数与参考覆盖率；已完成模块另带执行记录、变更行/分支覆盖率与失败摘要），报告仍在「执行范围与结果」模板中展示（与 `COMPLETED` 同标题、同汇总卡、同 10 列表头，未完成模块在状态列标注原因分类）；`utData` 仍为 `null`，不生成主口径指标、跨模块覆盖率合计或基线对比。按 spec §7.1，目标范围以 `change-set` 受影响模块为准（例如提交同时命中 `recircle-common` 与业务模块时 `recircle-common` 也在目标内），不因某模块当前需求变更行为 0 行而剔除。

`manifest.execution.ut.requested=false` 时不扫描 UT 工具、不编译、不执行测试，也不生成 `ut-result.json`。

### 6. 执行阶段四 TC 真实执行

仅当 `manifest.execution.tc.requested=true` 时执行：

```powershell
python scripts\review_runner.py discover-api --run <run-dir> --config review.config.json --json
python scripts\review_runner.py prepare-tc-plan --run <run-dir> --emit-actions-template <run-dir>\tc-actions.template.json --config review.config.json --json
python scripts\review_runner.py prepare-tc-plan --run <run-dir> --actions <run-dir>\tc-actions.json --config review.config.json --json
python scripts\review_runner.py execute-tc --run <run-dir> --config review.config.json --json
```

`run-manifest.json` 的写入由跨进程文件锁和临时文件原子替换保护，`execute-ut` 与 `execute-tc` 可并行执行而不会互相覆盖 `execution` / `paths`；`build-report`、`validate`、`render`、`publish` 会先按 `ut-result.json` / `tc-result.json` 自动回填 manifest 的 `execution.<kind>`（详见 spec §10.2）。

执行前置与约束：

1. `prepare-tc-plan --emit-actions-template` 在本次 `sekeuitest` 快照定位目标需求的全部阶段四文档，按 `docs/_meta/STAGE4_TEST_CASE_SPEC.md` 与模板校验版本日志、9 列结构和 `TC-NNN`（单文档内唯一、跨文档可重名），并列出全部用例。任一目标文档不合格即标 `DOC_SCHEMA_INVALID`，只阻断 TC；不改写文档。
2. Nova 按 `references/schemas/tc-actions.schema.json` 为全部用例编写 `tc-actions.json`：每条用例必须填写与阶段四文档一致的 `documentPath`（与 `id` 组成唯一键）；从 `api-capabilities.json` 中 `allowed=true` 的能力选择业务接口，按“先查后造（`reuseOrCreate`）→ 逐级上游 API 造数 → 真实页面点击与断言”映射动作。不得按 P0/P1 筛选、删除用例、执行时改写步骤/预期或另写独立脚本；`blockedReason` 只允许在确认遇到非业务硬红线、非自建数据终结操作或造数链真实报错断链且修正重试已达上限后填写，不能用来逃避造数。
3. `prepare-tc-plan --actions` 校验全部用例覆盖、来源摘要和动作结构后生成 `tc-plan.json`。受控执行器调用可见 `ego-browser` TaskSpace（当前桌面 Web 渲染模式），通过页面真实点击、填写和只读校验执行，并在本地 run 目录保存截图、浏览器日志、API/DB 断言日志与结果。截图采用“显式动作 + 自动兜底”：计划中的 `screenshot` 动作按步骤号保存 `<TC编号>-<步骤号>.png`；实际进入浏览器阶段但全程未产出截图的用例，在浏览器动作结束后自动补拍一张 `<TC编号>-auto-final.png`，通过、失败与执行中途阻塞均补拍；未进入浏览器阶段的 `blockedReason` 用例不产生截图。移动端页面截图走移动仿真（`mobile: true`、视口 390×844、`deviceScaleFactor=3`、触摸仿真与移动 UA，实测 `ego-browser` 输出 390×844 PNG），Web 页面为桌面 1600×900 视口。每次 `execute-tc` 执行前自动预检 `N = min(N_safe, N_resource, 可选 --workers M)`，无新增配置键：仅无造数/无断言 API/无 DB 断言/无 `blockedReason`、浏览器动作仅 `goto`/`wait`/`snapshot`/`screenshot`/`assertSelector`/`assertText` 且不含模板变量的保守安全池可并行，`reuseOrCreate`、`/area/add`、写操作、变量提取与共享状态用例回主 worker 串行；`N_resource` 按本机逻辑 CPU 与可用内存动态计算，`--workers` 仅作排障/测试上限且不能突破安全预检与资源预算。同一专用 profile 下主 worker 会话为 `rv6-<run-id>`，额外会话为 `rv6-<run-id>-w02`、`-w03`…，主 worker 先按计划顺序执行串行车道再与额外 worker 一起动态领取安全池，结果恢复计划顺序；`N`、资源预算、安全分类、worker 会话与用例分配写入 `<run-dir>/logs/tc-workers.json` 并随命令输出返回。
4. 默认每次 run 自动创建非默认专用 `ego-browser` profile，所有 worker TaskSpace 共用该 profile 并只在可见页面中登录一次，内存复用 token 与菜单上下文；所有 worker 结束后逐个 `finish_session` 各 worker 会话，再只清理本次自建 profile。不得另走独立 API 登录；cookie、token 不落盘、不回显。登录账号、密码、企业名称与环境地址从技能本地私有凭据文件 `execution.tc.credentialsFile`（默认 `config/tc-credentials.json`，需加入 `.gitignore` 且不提交）读取：文件结构为 `{"profile": "v1_test", "user": {"user_phone": "手机号", "password": "密码"}, "v1web": {"base_url": "https://test.irecircle.com", "company_name": "企业名称"}, "v1app": {"base_url": "https://apptest.irecircle.com/mobile/#"}}`，其中 `user.user_phone`、`user.password`、`v1web.company_name`、`v1web.base_url`、`v1app.base_url` 非空时覆盖 `v1_test.yml` 同名配置（凭据文件优先级更高，地址覆盖值仍走同一套安全域名/路径校验）；Web 与移动端共用同一账号，Web 登录地址为 `{v1web.base_url}/login`，移动端页面按 `v1app.base_url` 拼接相对路由（如 `https://apptest.irecircle.com/mobile/#/pages/...`）；技能自动把密码、手机号、token 等纳入证据脱敏。登录默认企业已与 `company_name` 一致时直接使用，否则在可见页面按完整企业名精确匹配切换并回读校验。若登录态能取得当前菜单上下文（`X-Menu-Url`/`X-Menu-Token`）则随请求发送；非菜单上下文接口在后端放行时不因缺菜单 token 直接判阻塞。
5. 测试数据准备与归属（已取消业务接口白名单，仅保留非业务硬红线）：
   - **测试环境与硬红线底线**：`v1web.base_url` / `api.base_url` 仍强制校验 `test`/`apptest` 测试域名，预发/生产域名拒绝执行。业务接口（含 `delete`/`cancel` 路径、`/api/internal/...`、未在前端出现过的接口、POST 查询带 body、未在前端或脚本 corroborated 的接口）**全部允许调用**；仅以下非业务硬红线在计划校验与运行期双重拒绝：登录/登出/会话/令牌/密码修改重置接口、角色/权限/菜单/岗位/租户开通注销或授权写接口（只读分页/详情查询仍允许）、SQL 执行/清表/脚本调度类接口，以及请求 `body`/`query` 携带非空 `tenantId`（越权切换租户）。
   - **非终结操作优先用已有数据**：查询、审核、分配、复核、装车、完成、普通更新等非终结调用可以直接使用环境已有数据，不要求属于本次 run 自建；新建类 fixture（`intent=create` 的 POST/PUT）仍须含 `{{objectKey}}` 或 `{{shortKey}}` 便于追溯。
   - **终结类操作严格限自建**：路径或 HTTP 方法判定为 `delete`/`remove` 或 `cancel`/`invalid`/`close`/`unaudited`（含 HTTP `DELETE`）的接口，以及页面 `clickRowButton` 的 `删除`/`取消`/`作废`/`关闭` 按钮，必须在参数中显式给出目标 ID/编码，且目标必须属于**本条用例自己通过 API 新建并登记**的对象（跨用例共享账本已隔离为每条用例独立账本）。复用已有对象（`reused`）、环境已有对象、无目标参数一律拒绝并报 `OWNERSHIP_CHECK_FAILED` / `TERMINAL_TARGET_REQUIRED`；需要删除验证时优先自己调 API 造一条再删。
   - **先查后造 `reuseOrCreate`**：非破坏性基础资料/前置数据优先使用：
     ```json
     {
       "alias": "warehouse",
       "reuseOrCreate": {
         "lookup": {"method": "POST", "path": "/api/warehouse/page", "body": {"pageNum": 1, "pageSize": 20}},
         "where": {"warehouseCode": "{{objectKey}}"},
         "create": {"method": "POST", "path": "/api/warehouse/add", "body": {"warehouseCode": "{{objectKey}}", "warehouseName": "{{objectKey}}"}}
       }
     }
     ```
     `lookup` 查询成功且记录满足 `where`（按字段相等过滤，支持模板变量）时复用该记录并记 `reusedObjects`（不进入可终结自建账本，且禁止对其执行终结操作）；未命中时才执行 `create` 建单并记 `createdObjects`（若未命中且未配 `create` 才记前置失败）。
   - **上游递归造数与重试纪律**：缺前置数据时沿业务依赖向**上游**调用 API 制造（例如要库位先造库区、要库区先确认仓库），**不限制递归层数，也不设前置造数总耗时上限**。每条用例的 `fixtures` 阶段不受用例 `timeout` 截断，只受单次 HTTP 请求超时（默认 30s）约束；前置结束后浏览器阶段单独按自身预算计时，后续 `apiAssertions` / `dbAssertions` 不再被前置耗时挤压。
   - **报错处理不盲目死循环**：同一接口返回业务报错（HTTP 200 但 `success=false` 或 4xx 业务拒绝）时，Nova 可根据报错信息修正参数或补上游数据后，通过补跑机制对同一用例最多重试 **1 次**；runner 自身遇到业务报错不重试。网络超时/连接中断/5xx 属于环境抖动，单次 HTTP 请求原地重发最多 **1 次**（不改参数、不计业务修正次数）。
   - **断链如实记 `blocked`**：造数链走不通（如必须线下实物扫码、外部真实第三方回调、硬红线账号操作、修正 1 次后仍失败）时记 `blocked`，在 `note` 与 `blockerChain` 写清调了哪个接口、后端具体报错、还缺什么人工条件，绝不伪造数据、绝不写库（`directWrites` 恒为 `0`）。
   - **禁止写库与 DB 只读兜底标记**：严禁任何数据库写操作。DB 读优先使用 API 查询接口，只有页面与 API 都拿不到所需字段导致用例会阻塞/无法断言时，才允许只读 `SELECT` 兜底，且必须填写 `dbFallbackReason`（说明为什么 API/页面拿不到），执行后在 HTML 和 Markdown 报告中同时打上 **`数据库只读兜底`** 标签并展示原因（列表仍保持 9 列不横向滚动，标签在行内徽标区与详情补充卡片中展示）。
6. 将计划用例与逐项结果、通过/失败/阻塞/未执行计数、API 创建/复用/保留对象数（`createdObjects`/`reusedObjects`/`retainedObjects`）、`directWrites=0`、只读断言数、`dbFallbackCases`/`retriedCases`、每条用例的 `createdObjects`/`reusedObjects`/`repairAttempts`/`attempts`/`dbFallbackUsed`/`dbFallbackReasons`/`blockerChain`、截图（含 `auto-final` 自动兜底截图）与日志计数、证据目录及 `screenshots`（`TC-evidence/<子目录>/<文件>.png`）写入 `<run-dir>/tc-result.json`，格式见 `references/spec-v6.md` §8.6。
7. API 准入策略为 `test-env-business-open-nonbusiness-hardline`：`discover-api` 从后端 Controller 自动发现接口并标注 `intent`（`query`/`create`/`action`/`delete`/`cancel`）、`terminal` 与 `corroborated`（后三者仅作信息参考，不作准入门槛），只把命中非业务硬红线或路由模板无法解析（含 `${`/`#{`/`*`）的接口放进 `blocked`。runner 运行期会对每次调用再次独立执行硬红线与终结归属校验（不单纯依赖静态清单），并允许引用未出现在静态发现清单中的 `/api/` 业务路径。前置已执行但断言与预期不符（含阶段四文档与代码行为/文案冲突）记 `failed` 并在 `note` 写明实测值。
8. 声明式动作除 `goto`/`fill`/`click`/`select`/`wait`/`press`/`snapshot`/`screenshot`/`assertText`/`assertSelector` 外，还支持页面交互与数据校验原语（均编译进 `tc-plan.json` 由执行器统一执行，不得另写独立浏览器脚本）：
   - 页面交互：`fillQueryField`（按查询项 label 填输入框）、`selectQueryOption`（按 label 展开并选 Element Plus 下拉项）、`clickText`（按文本点击，可指定 `scope`）、`clickRowButton`（按 `rowCode` 精确匹配行并点击 `buttonText` 按钮，支持弹窗确认/取消与 toast 捕获）、`clickDialogButton`、`fillDateRange`、`setVar`。
   - 数据提取与断言：`extract`（`mode` 支持 `text`/`texts`/`headers`/`rows`/`rowCells`/`detailRows`/`detailHeaders`/`detailMap`/`formItemMap`/`rowButtons`/`rowButtonClasses`/`sections`/`collapseSections`/`queryLabels`/`queryValues`/`colValues`/`activeTabLabels`/`dropdownOptions`/`paginationTotal`/`toasts`/`toastClasses`/`url`/`value`/`count`/`visibleButtonTexts`/`formLabels` 等）、`assertVar`（Python 侧断言变量，支持 `equals`/`notEquals`/`contains`/`notContains`/`lengthEquals`/`lengthMin`/`lengthMax`/`everyEquals`/`everyContains`/`orderedEquals`/`regex`/`allMatchRegex`/`notEmpty`/`isEmpty`/`numEquals`/`greaterThan`/`greaterOrEqual` 等，可配合 `field` 点路径投影）。
   - 会话内业务请求：`apiRequest`（默认在已登录页面上下文 `fetch` 同源接口并自动携带登录态；`PUT`/`DELETE`/`PATCH` 或 `viaPython: true` 走执行器 Python HTTP 客户端并复用登录 token；业务接口不受白名单限制，支持 POST 查询携带 `body`；支持 `query`/`body`、`concurrency` + `requests` 并发、`saveAs` 保存响应、`expectBusinessError` 断言业务拒绝且错误信息非空；仍受非业务硬红线与终结类限自建归属门约束）。
9. 用例状态与通过率口径：用例级只用 `passed` / `failed` / `blocked` / `not_run`；跑完全部用例即 `execution.tc.status=COMPLETED` 并生成 `tcData`。主通过率保持 `passed / totalCases`（`tcData` 字段契约不变），报告 HTML 与 Markdown 同时并列展示 `passed/failed/blocked/not_run` 原始计数及“已执行通过率 `passed/(passed+failed)`”（分母为 0 显示 `-`），只呈现数据，不输出需求级通过/不通过结论。

10. **AI 诊断后分批补跑（最多修正重跑 1 次）**：只有上一轮 `tc-result.json` 顶层 `status` 为 `COMPLETED` 时才可补跑。若为 `BLOCKED`、`PARTIAL` 或 `FAILED`，保留原进度和证据，先处理执行中断原因。符合补跑条件时，Nova 分析 `blocked` 用例的 `note` 与 `blockerChain`。对可以通过改参数或补上游 API 造数解决的阻塞项，修改 `tc-actions.json` 中**对应 `(documentPath, id)` 用例的执行动作**（`fixtures`/`browser`/`apiAssertions`/`dbAssertions` 内容），然后运行：
    ```powershell
    python scripts\review_runner.py prepare-tc-plan --run <run-dir> --retry --actions <run-dir>\tc-actions.json --config review.config.json --json
    python scripts\review_runner.py execute-tc --run <run-dir> --retry-blocked --config review.config.json --json
    ```
    规则：只重跑上一轮状态为 `blocked` 且执行动作有变化的用例，其余用例（含已通过 `passed`）原样保留并合并结果；仅改 `note`/`blockedReason` 说明文字不算动作变化，不消耗重试次数。`repairAttempts` 已达 `1` 的用例若再次修改动作要求重跑，会以 `REPAIR_LIMIT_EXCEEDED` 拒绝且**不覆盖上一轮 `tc-result.json`**。补跑的旧计划与旧结果备份存放在 `<run-dir>/logs/`（绝不放进 `evidence/tc/`，以免干扰溯源扫描）。

`manifest.execution.tc.requested=false` 时不校验执行前置、不发现 API、不创建数据、不启动 `ego-browser`，也不生成 `tc-result.json`。

TC 环境地址规则（由执行器强制，不需要改 `config/v1_*.yml`）：

- `v1web.base_url` 仍严格要求测试环境纯 origin（如 `https://test.irecircle.com`），`v1_pre` / `v1_prod` 的预发、生产域名不会被放行。
- `v1app.base_url` 允许 `https://apptest.irecircle.com/mobile/#` 这类测试域名下的安全 path + hash 前缀（禁止 query、`..` 路径穿越、非测试 host）；App 端相对路由会自动拼成 `https://apptest.irecircle.com/mobile/#/pages/...`。`{{env.appOrigin}}` 模板变量保留该基址。
- `v1web.base_url`、`v1app.base_url` 可在 `execution.tc.credentialsFile` 的 `v1web.base_url` / `v1app.base_url` 中配置（非空时覆盖 `v1_test.yml`，两个地址与账号可在同一文件中维护），覆盖值同样必须通过上述安全校验。
- `v1app` 仅在本次涉及 `docs/mobile*` 移动端文档或动作含 `origin:"app"` 时强校验；Web 端运行时 `v1app` 非法只记 warning 并将 `appOrigin` 置空，不阻断 Web TC。
- `discover-api` 若环境地址不合法记 `BLOCKED` 且消息以 `TC_ENV_INVALID：` 开头；环境通过但能力扫描异常记 `TC_API_DISCOVERY_FAILED：...`。看到 `TC_ENV_INVALID` 不要重试扫描或绕过校验，应反馈环境配置问题。

### 移动端 TC 设备仿真与 App 会话（执行器自动完成，无需 Nova 手工切模拟器）

- **自动切换移动端仿真**：`goto` 到 `app_origin` 对应路径前缀（如 `https://apptest.irecircle.com/mobile/...`）的地址时，执行器会在 ego Chromium 页面内通过 CDP 自动开启移动端设备仿真：`390×844` 视口、`deviceScaleFactor: 3`、`mobile: true`、触屏模拟（`setTouchEmulationEnabled` / `setEmitTouchEventsForMouse`）和 Android Mobile UA。后续非 `goto` 动作也会按当前页面 URL 判断是否处于 App 域并维持/恢复对应仿真；回到 Web 地址自动恢复 `1600×900` 桌面仿真。这不是另开外部手机模拟器软件，而是浏览器内的设备仿真渲染模式。
- **移动端文档默认路由**：`documentPath` 属于 `docs/mobile*` 的用例，其未显式声明 `origin` 的 `goto` 相对 `path` 默认按 `origin: "app"` 拼到 `v1app.base_url`（例如 `path: "/pages/workbench/index"` 拼为 `https://apptest.irecircle.com/mobile/#/pages/workbench/index`）；显式写 `origin: "web"` 可覆盖回 Web。
- **App 端登录态复用 Web 会话**：进入 App 页面时，执行器自动复用当前专用 profile 已完成 UI 登录、且已切到目标企业 `company_name` 的 Web token，按 uni-app 格式写入 App 域 `localStorage['token']`（`{"token": ..., "loginType": "password"}`），随后通过 CDP `Page.reload`（不支持时回退整页重导航）强制刷新，使 uni-app Pinia `authStore` 重新 hydrate，并清理旧的 `authRedirect` 缓存避免跳转偏移。**不单独调 App 密码登录、不调 `changeTenant`**：避免连续错误锁号，也避免后端 `changeTenant` 因未回传 `clientType` 把 token 归类为 `pc` 而把 Web PC 会话踢下线。token 只通过内部浏览器脚本传递并纳入脱敏，不写入 `tc-result.json`、日志或证据文件。
- **App 页面交互兼容**：`clickText` 除原生 `button` / `.el-button` 外，同时支持 uni-app / uView 按钮（`uni-button`、`u-button`、`up-button`、`.u-button`），并识别 `.u-button--disabled`；`apiRequest` 若在当前页面位于 App 域执行，会自动回退使用当前登录 token 并把相对接口路径指向测试后端 `web_origin`。

### 7. 合并问题并组装报告数据

Nova 合并四个角色的输出：

1. 每个角色的 `checkedScope` 必须存在且真实；没有问题可为空数组，但不得省略范围。
2. 同区域且同根因、受影响需求有交集的问题合并为一条：需求取并集升序，严重度取最高，`needsDecision` 有任一为是则取是，证据按 `ref+quote` 去重，`recommendation`、`fixPlan`、`acceptance` 保持一套一致方案；代码问题保留最直接主视角，其他视角并入 `relatedPerspectives`。
3. 文档问题与代码问题不跨区域合并。
4. 写入 `<run-dir>/merged-issues.json`（问题数组，或 `{"issues":[...]}`）。可保留已给的 `DOC-01…` / `CODE-01…` 编号；缺失时 `build-report` 按区域自动编号并统一排序。
5. **先跑证据预检再 `build-report`**：先对各角色 `agents/<role>.json`（Nova 自己的 `agents/nova.json` 也要跑）执行 `validate --issues` 确认问题来源干净，再对合并结果跑预检；全部 `ok=true` 后才运行 `build-report`。若返回 `quote` 不匹配，按错误中的 `closest match` 到快照原文件复制连续原文修改对应角色的 `quote`（或修正 `ref` 格式），不得保留省略号/改写去硬闯 `build-report`，也不得跳过校验手改产物。

```powershell
python scripts\review_runner.py validate --run <run-dir> --issues <run-dir>\agents\nova.json --json
python scripts\review_runner.py validate --run <run-dir> --issues <run-dir>\agents\atlas.json --json
python scripts\review_runner.py validate --run <run-dir> --issues <run-dir>\agents\bram.json --json
python scripts\review_runner.py validate --run <run-dir> --issues <run-dir>\agents\iris.json --json
python scripts\review_runner.py validate --run <run-dir> --issues <run-dir>\merged-issues.json --json
python scripts\review_runner.py build-report --run <run-dir> --json
python scripts\review_runner.py validate --run <run-dir> --json
```

`validate --issues` 支持角色输出包装对象（含 `id: null`）、`{"issues":[...]}` 或问题数组，一次性给出所有字段与证据错误并附 `closest match`。`build-report` / `validate --run` 同样一次性报告全部字段与证据错误，不再因字段错误而跳过证据校验。所有修正只改源头输入（角色 JSON、`merged-issues.json`、执行结果或上游产物）后重跑对应脚本；禁止直接编辑 `report-data.json`、已渲染 HTML 或用 monkeypatch 绕过 `review_runner.py` 的校验与 Git 操作。

`build-report` 从 `manifest`、`change-set.json`、`docs-index.json` 自动计算需求标题、负责人、每需求代码统计、全局统计和端/模块分组，并读取请求对应的 `ut-result.json` / `tc-result.json`：

- 为 UT 计算 `scopeKey`，扫描本次 `sekeuitest` 快照内已发布报告的 `*-data/report-data.json`，在同一 `scopeKey` 的历史记录中计算基线（首次 v6 执行）与上次（最近一次 v6 执行）；无同范围数据时对应项置空。
- 已请求但缺少结果文件时写 `BLOCKED`，未请求时强制 `SKIPPED_BY_USER` 且数据为 `null`。
- 已请求但状态为 `PARTIAL`、`FAILED` 或 `BLOCKED` 时，保留状态、进度、错误与可用的 `evidence.summary` / `evidence.evidencePath`；`utData` / `tcData` 为 `null`，不生成主指标或空图。UT 为 `PARTIAL` / `FAILED` 且 `ut-result.json` 带 `moduleOutcomes` 时，一并写入 `execution.ut.moduleOutcomes`（已完成模块从 `data.modules` 补充 `sublabel`/`record`/`changed`/`failures`），并在报告「执行范围与结果」模板中展示已完成模块实际结果与未完成模块原因。
- TC 校验计划用例数、明细汇总、`(documentPath, id)` 唯一性、`directWrites=0`、对象数量关系和证据字段；报告“用例执行明细”在 HTML 与 Markdown 中均固定 9 列，常驻包含“归属文档”整列（文档短名）。

最终写入唯一 `<run-dir>/report-data.json`。`validate` 必须 `ok=true`；任何字段、词表、统计、范围、敏感信息或禁用字段校验失败都不得渲染或发布。

`build-report` 同时按 `manifest.created_at`、`merged-issues.json` 最后写入时间、报告生成时刻与 UT/TC 结果计算 `report-data.json` 的 `timings`（详见 spec §9.2），无需手工填写耗时。

### 8. 固定模板渲染

```powershell
python scripts\review_runner.py render --run <run-dir> --json
```

`render` 用 `references/templates/report.template.html`、`report.v6.css`、`report.v6.js` 与固定 Markdown 渲染逻辑，从同一份 `report-data.json` 生成：

- `<run-dir>/rendered/<requirement_key>-<YYYYMMDD-HHmmss>-审查报告.html`
- `<run-dir>/rendered/<requirement_key>-<YYYYMMDD-HHmmss>-data/report-data.json`
- `<run-dir>/rendered/<requirement_key>-审查报告.md`（供发布到 Cumora 当前主文档）

报告固定包含五块：`01 审查概览`、`02 评审问题`、`03 UT 覆盖率`、`04 TC 真实执行`、`05 评审范围`。既有严重度图、区域图、问题 explorer/详情和范围模块结构与交互保持不变。UT/TC 已请求时按状态显示指标或跳过/失败面板；未请求时明确显示“用户选择未执行”，不显示 `0%` 或空图。HTML 与 Markdown 不保存 AI 提示词正文，由渲染器按同一规则实时生成。

顶部元信息在“评审时间”后显示“评审耗时”，`02 评审问题`、`03 UT 覆盖率`、`04 TC 真实执行` 的标题说明末尾附该阶段耗时（`耗时：…`，统一中文格式 `N 秒` / `M 分 S 秒` / `H 小时 M 分钟`；未执行或缺失不追加）。评审问题表格视图最多显示 10 行，超出在表格区域内部纵向滚动；卡片视图与 Markdown 仍全部展示。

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
  <requirement_key>-<YYYYMMDD-HHmmss>-data/TC-evidence/<TC编号或dNN-TC编号>/<截图文件>.png
```

HTML 与 Markdown 明细固定为 9 列（用例、归属文档、需求、优先级、场景与结果说明、负责人、测试数据、状态、证据），“归属文档”常驻显示文档短名并允许换行；HTML 表格列宽按容器 100% 分配、不出现横向滚动条。“证据”列居中显示 `N 张截图` 按钮（无截图时显示“无截图”），不展示耗时与日志（Markdown 对应列同步只写截图数）；点击按钮或整行打开用例详情弹窗，图片通过相对路径加载，下方展示执行状态与耗时、需求、负责人、归属文档、结果说明与测试数据说明，支持多图缩略图与左右键切换、上一条/下一条用例切换，被截断的长文本悬停时显示报告主题色浮窗（不使用原生 `title`）。截图文件写入同次 `-data/TC-evidence/` 并通过相对路径引用；跨文档用例重号时目录名使用 `d01-TC-001` 区分。`evidence-summary.json`、`.log`、`.xml`、覆盖率原文、`tc-plan.json` 与原始 `evidence/` 只保留在本地 run 目录，绝不写入 `sekeuitest` 或推入文档仓库。文档仓库 `.data/` 与 `.staging/` 必须保持在 `.gitignore` 中，不得追踪。

提交信息为 `docs(review): #0000 add <YYYYMMDD-HHmmss>`（用占位 `#0000` 满足文档仓 `commit-msg` hook，且不绑定单一需求号），推送被拒时基于最新远端重放最多 2 次，禁止 force push、禁止改动开发者主工作区、不创建 `index.md`、不把 Markdown 或 manifest 放进 `-data/`。推送后核验远端 commit 与全部已发布文件存在。若用户明确要求不提交，跳过 `publish --yes`（最多 `--dry-run`）。

`publish` 在暂存前严格核对所有路径都属于 `<report_root>/` 下的本次目标文件，随后统一执行普通 `git add -- <paths>`（不使用 `-f`，不覆盖 `.gitignore`，不启用 `core.longpaths=true`），并复核暂存清单严格等于 HTML、`report-data.json` 与 `TC-evidence/**/*.png` 清单（不含 `.data/`、`.staging/`、非 `report-data.json` 的 JSON、`*.xml`、`*.log` 等）。`manifest.publish` 记录 `forcedAdd: false`、`longPaths: false` 及截图目录与数量；发布失败（`publish_pending`）同样记录 `error` 摘要供排查。Agent 不得 monkeypatch `_git_add_paths`、修改 `.gitignore` 或手工执行 `git add` 绕过发布校验。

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
- TC 环境地址不合法（`TC_ENV_INVALID`）与 API 扫描失败（`TC_API_DISCOVERY_FAILED`）区分反馈；若 `doctor` 已提示 `blockingForTc=true`，应在调度前告知用户；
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
