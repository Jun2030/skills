---
name: cumora-requirement-review
description: Cumora 群内出现“需求已完成 + 需求号”、/review 4187、#4187 完成、或要求审查需求代码/文档/测试用例/测试覆盖率时使用。按 v4 规范组织 Nova、Atlas、Bram、Iris：先从远端核验 5 仓快照并生成唯一 change-set，再审查文档、AC 基线、代码链路、测试设计与 UT/TC，生成结论先行的面向人的报告，产物提交到 sekeuitest 的 test 分支；Cumora 只保留一份主 MD。默认不启用 OCR。只要用户提到 Cumora 需求完成、需求审查、审查报告、测试覆盖率、TC 执行，就应使用本技能，即使用户没有明确说“skill”。不要把它用于普通 PR 审查；普通 PR 不走本流程。
compatibility: Windows 10/11; Python 3.10+ (jsonschema, PyYAML, python-docx, pypdf); Git; Cumora agent with local repo access; Node/pnpm; JDK/Maven; ego-browser. OCR 可选，默认禁用（code_review.ocr_enabled=false）。
---

# Cumora Requirement Review (v4)

把 v4 需求审查规范变成可执行流程。完整规范在 `references/spec-v4.md`；本文件只放触发、主流程、角色交接和硬约束。两者冲突时，本部署已确认的默认策略（默认不使用 OCR、简化产物直接提交到 `sekeuitest/test`、Cumora 只留一份主 MD）优先；其余以 `spec-v4.md` 为准。

## 先理解边界

- **Skill 不会自己监听群消息。** 它只在 Nova 被唤醒并加载后执行。要实现“需求完成就自动跑”，还需要 Cumora 的消息唤醒或本地 dispatcher 把消息变成 Nova 任务；没有触发器时只能由人发 `/review 4187` 或明确要求 Nova 使用本技能。
- **只有一个角色启动 run：Nova。** Atlas、Bram、Iris 收到同一条群消息时不要各自建 run；等 Nova 分派任务。
- **只读被审查对象。** 不修改业务代码、需求文档或阶段文档；唯一写操作是通过 `review_runner.py publish` 写 `sekeuitest/docs/审查报告/`，以及 Nova 通过 Cumora 文档能力维护每个 `requirement_key` 的唯一主 MD。
- **默认不启用 OCR。** `code_review.ocr_enabled=false` 时 Atlas 直接基于 `change-set.json`、快照 diff、文档与代码上下文审查；`review-coverage.json.tool_runs` 记 `ocr: skipped (reason=disabled_by_policy)`，不得因 OCR 未安装或未登录阻塞审查。只有配置显式设为 `true` 才尝试 `ocr`；即便启用后失败，也回退人工审查并如实记录，不能写成“已查且通过”。
- **结论必须由证据和门禁计算。** 不使用“整体感觉”“代码看起来没问题”作为通过依据；没有检查就记 `not_checked`，不能把空结果写成通过。

## 触发契约

直接触发：

```text
/review 4187
/review #4187
/review 4187 4201
4187 需求已完成
#4187 已完成
```

以下情况先确认，不直接跑：

- 消息里同时有日期、订单号、MR 号，无法判断哪些是需求号；
- 需求号在多个端/模块都有文档；
- 同一需求组已有 `status=running` 的 run；
- 触发人不是需求负责人、测试负责人、模块负责人或管理员。

MR 编号 `!4187` 不是需求号，不触发。需求号归一化为去重、转整数、升序组合（例如 `4184-4189-4190`）。

## 安装与自检

本文件中的 `scripts/...`、`references/...`、`config/...` 都相对技能根目录。安装后通常在 Agent home 下的 `.claude\skills\cumora-requirement-review`、`.opencode\skills\...` 或 `.agents\skills\...`；不要把 Cumora 工作区当成技能根目录。

```powershell
.\scripts\install.ps1 -AgentHome C:\Users\zijun\.cumora\agents\nova-16f4 -Flavor auto -Force
```

`install.ps1` 只写入该 Agent home 的 skills 目录，更新时保留已有的 `review.config.json`。没有配置时会从 `config/review.config.example.json` 创建。

从技能根目录执行自检：

```powershell
python scripts\review_runner.py doctor --config review.config.json --json
```

`doctor` 检查 Python 依赖、Git、5 仓远端可达性与 `test` ref、`sekeuitest` 分支/工作区、`ocr` 策略、`ego-browser`、TC 环境配置（不输出凭据）和 `tc.deployments`。`errors` 非空时停止；`warnings` 可继续，但必须写入报告“执行偏差”。

配置优先级：`--config <path>` → 环境变量 `REVIEW_CONFIG` → 技能根目录 `review.config.json` → `config/review.config.example.json`。运行环境变量还包括 `REVIEW_TEMP_ROOT`、`REVIEW_SEKEUITEST_PATH`、`REVIEW_SEKEUITEST_BRANCH`、`REVIEW_TC_ENV`、`SK_QUALITY_TOOLKIT_ROOT`。

关键配置块：

- `repos[]`：5 个仓（`sekeuitest`、`recircle-business-mobile`、`recircle-platform-front`、`recircle-platform`、`recircle-workflow`）及 `branch=test`；
- `code_review.ocr_enabled=false`；
- `quality_toolkit_root`：后端质量测试脚本所在工作区；为空时自动查找 `sk-space-v1` / `new-v1-space`；
- `tc.env=v1_test`、`tc.test_data_version`、`tc.write_allowed`、`tc.account_refs`（只写别名/角色/租户，不写密码或完整账号）；
- `tc.deployments[]`：每个运行时组件的 `component`、`repo`、`url`、`actual_commit`、`build_id`、`artifact_sha256`、`verified_by`、`evidence_ref`、`observed_at`；
- `owners`（可选）：需求/测试 owner 名单；配置后关键 AC 的真人确认人必须属于该名单，未配置时仍校验具名真人；
- `gitlab.web_url`：可选；为空时从 Git 远端推导，链接未通过 HTTP 校验时不得写进报告；
- `agents[]`：Nova/Atlas/Bram/Iris 的 model 与 `prompt_version="v4"`。

## 主流程

以下 `<run-dir>` 由 `init-run` 输出。所有命令都可加 `--json`。

### 1. 创建已核验快照与 run

```powershell
python scripts\review_runner.py init-run --requirements 4187 4201 --config review.config.json
```

`init-run` 会：

- 对 5 仓分别执行 `git ls-remote` → `git fetch` → 再次 `ls-remote`，核对抓取结果与远端一致，禁止用本地脏工作区或旧 `origin/test` 当快照；
- 生成 `run-id = YYYYMMDD-HHmmss-<sekeuitest 快照短 SHA 7 位>`，在 `<temp_root>/<run-id>/repos/<repo>` 创建 detached worktree；
- 在 `<temp_root>/<run-id>/run/` 创建运行目录并写入 `run-manifest.json`、骨架 `scan.json`、`docs-index.json`、`acceptance-points.json`、`review-coverage.json`、`tc/tc-results.json`、空角色 findings；
- 计算 `sekeuitest.logical_input_sha` 时排除 `docs/审查报告/`，保证发布报告不会改变下一次同一需求的逻辑输入；其他仓 `logical_input_sha = snapshot_sha`；
- 解析 `sekeuitest/config/<env>.yml` 的 TC 环境地址与公司名，不写入任何凭据。

`init-run` 先执行 G-08 幂等检查：在同一 `requirement_key` 的已 `validated`/`published` 历史 run 中，只有 `input_hash`（含 5 仓逻辑输入、已索引文档、部署版本、测试数据版本、工具/模型/审查配置与 owners）、`change_set_hash`、`baseline_id` 和人工确认/风险接受/放行条件等 `human_state_hash` 全部一致时才返回 `reused=true`，不新建 run、不重复发布。`run-id` 已存在或同一 `requirement_key` 已有 `status=running` 的 run 时停止，不覆盖、不 reset、不 clean。`--end`/`--module` 不是脚本参数：端和模块由 `index-docs` 根据判据文档路径推导（单端/模块取实际值，双端 `cross-end`，多模块 `cross-module`，无判据 `unknown-end`/`unknown-module`）。

### 2. 扫描提交并形成唯一变更集

```powershell
python scripts\review_runner.py scan --run <run-dir> --config review.config.json
```

输出 `scan.json` 和 `change-set.json`：记录每仓需求提交、merge 提交、疑似修复候选、纳入/排除文件、回滚状态与 `change_set_hash`。

- **`change-set.json` 是后续代码审查、UT 新增分母与 finding 范围的唯一依据**；集成 diff 或历史区间只能作上下文，`range_context.used_as_scope=false`。
- 正文里出现需求号但提交标题未明确归属的提交标为 `suspicious`，不自动纳入；需要人工确认后用 `--confirmed-grep <repo:sha>`、`--confirmed-suspected <repo:sha>`、`--confirmed-by <name>` 显式认可。
- merge 提交的冲突解决文件只有在与直接需求提交文件有交集时才自动纳入；其余记录在 `excluded_unconfirmed_files` / `requires_relevance_confirmation`，人工确认与需求相关后用 `--confirmed-merge <repo:sha>` 纳入。
- 需求改动实际依赖的调用方/契约文件用 `--dependency <repo>:<path>` 显式纳入；不得把无关文件混进需求范围。
- 全部仓都 `not_found` 时脚本返回 `ok=false` 并停止，不生成空报告；仅 merge 命中时标 `merge_only`，需人工确认合并前提交范围。

### 3. 定位文档、解析 TC 与提取源需求文本

```powershell
python scripts\review_runner.py index-docs --run <run-dir> --config review.config.json
python scripts\review_runner.py source-text --run <run-dir>
```

`index-docs` 读取 `sekeuitest` 快照，产出 `docs-index.json`：

- 校验 front-matter `requirements` 必须是 string 数组，排除 `_meta/审查报告/源需求`；
- 匹配阶段一至阶段七文档，记录缺失阶段、orphan、非三层路径、文件名与 front-matter 不一致、重复文档、源需求哈希；
- 解析阶段四 TC 用例（`### TC-xxx` 下的 `requirements:`/`priority:`，以及含用例 ID 列的 Markdown 表格）。多需求文档中没有用例级归属的用例进入 `unowned_cases`，不得猜归属。

`source-text` 用 `python-docx` / `pypdf` / `pymupdf` 提取正文、表格、标题到 `logs/source-text/`。**默认不 OCR**：扫描件 PDF 返回 `no_text_or_scanned`，来源读取记为未验证/阻断项，不阻塞其余审查；除非用户明确要求且配置开启 OCR，否则不要调用 OCR。判据文档为 0 时最终结论必须为 `无法判定`，不得用“代码规范通过”冒充“需求通过”。

### 4. 建立并冻结 AC 基线

Nova 基于源需求、阶段一/三/四提取 `acceptance-points.json`（schema 见 `references/schemas/acceptance-points.schema.json`）：

- 每条 AC 必须有 `id`（`AC-<需求号>-<3位序号>`）、`requirement`、`text`、`critical`、`category`、`origin`、`status`、`extracted_by`、至少一条带 `excerpt_sha256` 的 `source_refs`、`confirmation`、`test_design`、`verification`、`supersedes`、`superseded_by`；
- **关键 AC（`critical=true`）完成确认必须是具名真人（`confirmation.status=confirmed`、`by_kind=human`、`by` 为真人姓名、`confirmed_at`、`evidence_ref`）**；非关键 AC 至少由非提取者的具名复核者确认（`by != extracted_by`）；
- 修改 AC 文本不得覆盖旧条目，必须新建 ID 并用 `supersedes`/`superseded_by` 关联；
- 存在未确认关键 AC、未独立复核 AC 或开放的关键 `coverage_gaps` 时，基线保持 `pending_confirmation`。

```powershell
python scripts\review_runner.py baseline --run <run-dir>
```

`baseline` 校验 schema 与确认硬门禁，计算 `baseline_id`；身份字段或确认状态变化时自动递增 `baseline_version` 并归档旧版到 `logs/acceptance-versions/`。若基线在覆盖率/TC/AC 验证之后发生变化，脚本会把 `coverage/baseline-binding.json` 标为 `stale`、把 `tc-results.json` 旧结果标为 `invalidated`、把已 `passed` 的 AC 验证降回 `unverified`，并清空受影响的 AC/UT/TC 检查回执，必须重跑。未完成确认的基线可以继续审查，但最终不能给出“通过/有条件通过”。

### 5. 分派 Atlas / Bram / Iris

Nova 先读四个角色文件：

- `references/roles/nova.md`
- `references/roles/atlas.md`
- `references/roles/bram.md`
- `references/roles/iris.md`

分派优先用 Cumora 卡片/任务；没有卡片时发一条结构化任务，必须包含：

```text
run-id: <id>
requirements: 4187, 4201
role: Atlas / Bram / Iris
inputs: run-manifest.json, change-set.json, docs-index.json, acceptance-points.json
output: findings/<role>.json
```

每个角色只写自己的 `findings/<role>.json`，不得修改其他角色产物或审查对象。角色输出数组（或 `{"findings":[]}`），每条至少包含：

- `title`、`root_cause_key`（同根因用同一个稳定 key）、`layer`（`doc/code/chain/module/product/test/coverage`）、`severity`（`P0-P3`）、`verification.status`（`confirmed/needs_confirmation/not_verified`）；
- `evidence[]`（每项含 `type`、`ref`、`excerpt`；`type` 取 `code/doc/command/screenshot/page_text/api_response/coverage/test`）；
- `impact`、`recommendation`、`owner`（未知写 `待确认`）、`confidence`、`ac_ids`；
- `id` 可留空或写角色内编号，合并脚本会按 `root_cause_key` 生成稳定 fingerprint 与 `F-<12位hex>` ID；跨 run 同一根因保持同一 ID。

**P0/P1 独立复核硬门禁**：P0/P1 必须由不在 `source_roles` 内的另一名 Agent 或具名真人完成终态复核（`review.status` 为 `approved`/`severity_changed`/`rejected`），并写全 `reviewer_kind`、`reviewer`、`reviewed_at`、`rationale`、`final_severity`。未复核时 `merge-findings` 保持 `pending`，最终结论不得为“通过”或“有条件通过”；不得自动降级或把“待复核”写成“已确认”。只有具名真人可把 finding 标为 `accepted_risk`，且 P0/已复核 P1 仍分别命中 R1/R3。

合并：

```powershell
python scripts\review_runner.py merge-findings --run <run-dir>
```

输出 `findings/merged.json` 和 `findings/review-log.json`，按根因 fingerprint 去重，保留 `source_roles`、`source_finding_ids`、证据并集和跨 run 的 `first_seen_run`。直接运行 `render` 会从 artifacts 自动生成 `report-model.json`；如需写放行条件或人工决策，可先放一份只含 `decision.conditions` / `decision.human_decisions` 的 `report-model.json`，`render` 会保留这些字段并补齐其余部分。

### 6. 执行代码审查

Atlas 对 `change-set.json` 纳入的文件和 hunk 进行逐提交与集成审查，并追踪链路：

`页面/组件 → API → Controller → Service → Mapper/SQL → 表/外部服务`

必查：字段/参数校验、鉴权与数据范围、事务与回滚、幂等与并发、错误码、分页、时间/金额精度、上传、日志/审计、注入与敏感数据、性能、测试质量。merge 冲突解决也必须看。

**默认不跑 OCR**：`code_review.ocr_enabled=false` 时跳过 OCR，在 `review-coverage.json.tool_runs` 写入：

```json
{"tool": "ocr", "status": "skipped", "reason": "disabled_by_policy"}
```

不要因 OCR 未安装、未登录或失败停止审查。只有配置显式启用时才可按需运行：

```powershell
ocr review --audience agent --analysis --format json `
  --background "<需求摘要 + AC 列表 + 阶段三约束>" `
  --output <run-dir>\logs\ocr.json
```

OCR 输出仍须由 Atlas 对照代码复核并按 `change-set.json` 过滤，不能直接当结论；失败或跳过记入 `tool_runs`。

### 7. 采集 UT 覆盖率

```powershell
python scripts\review_runner.py coverage --run <run-dir> --config review.config.json
```

该命令按 v4 口径采集三仓覆盖率，固定生成 `coverage/coverage-summary.json`（三仓各一项），并保存原始报告与 sha256：

- **后端 `recircle-platform`**：`changed-production-lines`；自动定位 `quality_toolkit_root`（优先配置，其次 `SK_QUALITY_TOOLKIT_ROOT`，再 `main_repo.parent` 下的 `sk-space-v1` / `new-v1-space`），通过 `backend_quality_test.py` 在快照执行 `evidence --target-ref <最早纳入提交的父提交> --test-file <变更集内后端测试文件>`；只把 `git blame` 归属到纳入提交的非空行与 JaCoCo `<line ci>` 求交。测试失败或无报告时标 `not_checked`/`PARTIAL`，保留 `coverage/platform-tool.log`，不得伪造覆盖率。
- **前端/移动端**：`changed-files-full`（整文件口径，含未改旧代码，不能冒充变更行覆盖率）；通过 `QUALITY_CHANGED_SOURCE_FILES` 传入变更集内生产源码，只跑 change-set 中的测试文件（可叠加 `--test-file repo:path`），用 pnpm 执行 `test:unit --run <test_files> --coverage`，从 `coverage-final.json` 提取 statement/branch。无测试文件/无源码变更分别记 `not_checked`/`NO_SOURCE_CHANGES`。
- 可选：`--repo <name>` 只跑指定仓，`--test-file <repo:path>` 增加测试，`--no-run` 只生成骨架。

每次 `coverage` 会写 `coverage/baseline-binding.json` 绑定当前 `baseline_id`、`change_set_hash` 与汇总哈希，并向 `review-coverage.json.tool_runs` 追加/更新每仓 `tool=ut` 条目（含状态、口径、原因与证据）。

覆盖率不等于质量；任一仓 `not_checked` 会导致最终结论无法直接通过，必须如实说明原因。

### 8. 核验 TC 部署版本与执行 TC

先运行：

```powershell
python scripts\review_runner.py tc-env --run <run-dir> --config review.config.json
ego-browser skill
```

`tc-env` 按 `tc.deployments[]` 与实际 `snapshot_sha` 计算每个运行时组件的 `matches_snapshot`，输出 `tc/env-check.json` 并更新 manifest。规则：

- 每个参与 TC 或被变更影响的运行时组件都要单列实际 commit/构建号/产物哈希/证据；页面显示的版本号不算证据；
- 缺失 `deployments` 写 `issues: ["missing_deployments"]`；组件不匹配或无法确认时，受影响 TC 状态必须为 `invalidated`，不能用于关键 AC 通过；
- `environment_verified` 只有在所有相关组件均匹配时才可为 `true`。
- 同步更新 `review-coverage.json.tool_runs` 的 `tool=tc-env` 条目（`passed`/`failed`、issues 与证据）。

TC 执行：

- 只从 `sekeuitest/config/<env>.yml` 的 `user` 节点在运行时读取账号，**不得把账号、密码、token、Cookie、手机号写进 manifest、报告、日志、证据或群消息**；证据必须脱敏（`redacted=true`）并记录 sha256。
- 写操作仅在 `tc.write_allowed=true` 且使用隔离测试租户时允许，记录准备/清理结果；清理失败写入未解决风险。
- 默认只读；先冒烟再执行关键路径；失败重试只允许一次且仅限网络/超时等基础设施问题，断言失败不得重试掩盖。
- 状态用 `passed`/`failed`/`blocked`/`not_run`/`invalidated`；每条写 `result_source`（`this_run`/`reused`）与 `source_run_id`；复用旧结果必须 change-set、baseline、相关组件部署版本、TC 文档哈希、测试数据版本、浏览器/ego 版本均未变。

结果写入 `tc/tc-results.json`，包含 `environment_verified` 与 `items[]`（至少 `case_id`、`ac_ids`、`priority`、`status`、`evidence_refs`、`result_source`、`actual_deployments`、`notes`）；原始脱敏证据放 `tc/evidence/`。关键 AC 标 `verification.status=passed` 时必须引用本次 `tc-results.json` 中状态为 `passed` 的用例 ID，且 TC 环境版本核验通过。

### 9. 填写检查回执与 AC 验证结果

把实际检查写入 `review-coverage.json`，必须包含以下最低必查集（缺项校验器会拒绝）：

`AC-BASELINE`、`DOC-SOURCE`、`CODE-CHANGE-SET`、`CHAIN-CRITICAL`、`SECURITY-CHANGED`、`TEST-DESIGN`、`TC-CRITICAL`、`UT-COLLECT`、`P0P1-REVIEW`。

每项含 `check_id`、`layer`、`owner`、`required`、`status`（`passed/failed/not_applicable/not_checked`）、`evidence_refs`、`finding_ids`、`skip_reason`：

- `passed` 必须有 `evidence_refs`；`failed` 必须有 `finding_ids`；`not_checked`/`not_applicable` 必须写 `skip_reason`；
- 工具执行记录写入 `tool_runs`（至少包含 `ocr` 的 skipped 条目、UT 采集、TC 环境核验/执行）；空 findings 不等于 `passed`。

随后把 AC 的 `test_design.status`、`verification.status`（`passed/failed/partial/unverified/not_applicable`）、`verification.tc_ids`、`finding_ids` 更新回 `acceptance-points.json`，再执行一次 `baseline --run <run-dir>` 计算基线同步状态（只改验证/设计字段不会改变 `baseline_id`）。

### 10. 生成报告、校验与发布

```powershell
python scripts\review_runner.py render --run <run-dir>
python scripts\review_runner.py validate --run <run-dir>
python scripts\review_runner.py publish --run <run-dir> --dry-run --config review.config.json
python scripts\review_runner.py publish --run <run-dir> --yes --config review.config.json
```

`render` 从 artifacts 生成：

- `report-model.json`（唯一数据源）
- `report.md`（归档快照）
- `report.html`（自包含、可打印、面向人重点标记）
- 同级 `index.md` 索引

结论计算顺序（按规范取第一个满足项）：

1. `R1_BLOCKING` → `不通过`：存在有效、确认且已复核的 P0，或关键 AC 验证失败；
2. `R2_UNDETERMINED` → `无法判定`：P0/P1 未独立复核或复核后证据未确认；AC 基线非 `confirmed`（含关键 AC 无真人确认、开放关键缺口、无关键 AC）；关键 AC 未验证通过；最低必查项 `not_checked`；TC 环境版本不匹配导致关键 AC 无有效执行；R3 所需放行条件不完整；
3. `R3_CONDITIONAL` → `有条件通过`：存在有效、确认且已复核的 P1、必查项失败（未触发 R1/R2）或非关键 AC 缺口，且每个放行条件都有 `condition_id`、关联 finding/AC、`owner`、`due_at`、可判定的 `exit_criteria`；
4. `R4_PASS` → `通过`：以上都不满足。

脚本采用比标准更保守的确定性门禁：任一最低必查项为 `not_checked`，或任一需采集 UT 的仓库为 `not_checked`，均视为“可能影响关键结论”并进入 R2；如需排除，必须补齐证据或按规范判 `not_applicable` 并写明原因。

报告硬约束：

- 标题写“审查结论（AI 建议）”，不冒充真人批准；
- 第一屏给结论、Top 3–5 风险、必须修复、待确认/未验证、覆盖范围与最大未知；
- `P0`、`待确认`、`未验证`、`invalidated` 必须同时使用文字标签 + 图标/颜色，颜色只做辅助；
- 报告不写密码、token、Cookie、完整测试账号、真实手机号或本地绝对路径链接；
- 完整数据放运行目录，主报告只保留决策所需摘要、关键矩阵和可点击链接。

`validate` 必须 `ok=true`（errors 为空）；warnings 要写入执行偏差。`publish --dry-run` 不写 manifest，只输出计划路径与 commit message；确认只改 `docs/审查报告/` 后才用 `--yes`。

`publish --yes` 会：重新核验远端 → 在 `<temp-root>/<run-id>/publish/sekeuitest` 创建独立 detached worktree → 复制 run 到 `docs/审查报告/<端>/<模块>/<requirement_key>/<run-id>/` 并重建组 `index.md` → 只 stage `docs/审查报告/` → 提交 `docs(review): add run <run-id>`（不含需求号）→ 推送 `origin HEAD:refs/heads/test`；被拒时基于最新 `origin/test` 重放，最多重试 2 次，不 force push、不改主工作区。成功后从远端核对 commit 与关键文件，更新本地 `run-manifest.json.publish`/`links`；失败记 `publish_pending`，不伪造链接。需要本地保留不推送时可用 `--no-push`，但不得写成已发布。

按 `references/cumora-doc-template.md` 通过 Cumora 文档能力创建或覆盖更新每个 `requirement_key` 的唯一主 MD，链接必须指向本次已核验的 run 或历史 run；主报告状态和链接依据写入 manifest。

### 清理临时工作区

```powershell
python scripts\review_runner.py cleanup --run <run-dir> --dry-run
python scripts\review_runner.py cleanup --run <run-dir> --yes
```

清理只移除本次 run 的临时 `repos/` 与 `publish/` worktree，不删除 run 目录与已归档证据。`--delete-run` 仅允许删除 `temp_root` 内的 run，且遵守保留策略：每个需求至少保留最近 10 次 run，所有含 P0 的 run 永不删除；默认保留全部历史 run。

## 角色交接

| 角色 | 读取 | 产出 | 不能做什么 |
| --- | --- | --- | --- |
| Nova | 全部输入 | run 目录、`acceptance-points.json`、`review-coverage.json`、`findings/merged.json`、`report-model.json`、主报告与发布 | 不能独自完成关键 AC 真人确认；不能替其他角色编造结论；不能改需求文档/代码 |
| Atlas | 代码、change-set、阶段三、AC、UT/TC 证据 | `findings/atlas.json`、代码层/链路层与安全面检查 | 不能把 OCR 原文或猜测当结论；不能改代码；P0/P1 不能自己复核自己 |
| Bram | 阶段一/三、接口/事件/表、调用方、迁移脚本、change-set | `findings/bram.json`、模块交互与兼容性检查 | 不能跳过跨模块影响面；不能把无证据的“可能影响”写成确认缺陷 |
| Iris | 源需求、阶段一/二/四、页面、TC 文档 | `findings/iris.json`、产品/体验/TC 设计完整性检查 | 不能用“整体感觉”代替证据；E4 建议不能混进确认缺陷 |

## 停止条件

遇到以下情况停止并回群，不要硬跑：

- `doctor` 有阻断错误，或任一仓远端核验失败；
- 同一 `requirement_key` 已有 `status=running` 的 run，或 `run-id` 已存在；
- 全部 5 仓未命中需求提交；
- 判据文档为 0（可继续只读审查，但结论只能是“无法判定”，并在回群说明）；
- 需要给出通过/不通过结论，但 `tc.deployments` 无法核验或与快照不匹配；
- `publish` 校验发现 `docs/审查报告/` 之外的改动，或远端冲突重试仍失败。

停止时只发一条消息，列出：run-id、停止环节、原因、需要谁处理。不要连发多条。

## Cumora 协作

- 回长消息用 Cumora 运行时提供的回复工具（如 `cumora reply <conversationId> --file <path>`，以当前 standing prompt 为准）；避免 shell 拼接 backtick、代码或长文本。
- `message_id` 只作为触发溯源记录，不单独作为幂等依据；同一条消息重复唤醒时由 `init-run` 按 G-08 核对 `input_hash`、`change_set_hash`、`baseline_id` 与 `human_state_hash`，全部一致才返回已有 run-id。
- 只有 Nova 建 run；其他 Agent 看到同一条群消息时等任务。
- 状态更新用短消息；不要每一步刷群。
- 回群只发：结论、Top 风险、run-id、主报告链接、运行目录链接（均已核验）；不要贴完整日志、命令输出或凭证。
- 机器离线、Cumora daemon 未运行、Agent 无 host access 时自动化不会发生；这不是 Skill 能修复的。

## 参考

- 完整规范：`references/spec-v4.md`
- 角色提示：`references/roles/nova.md`、`atlas.md`、`bram.md`、`iris.md`
- 报告模板：`references/report-template.md`
- Cumora 主文档模板：`references/cumora-doc-template.md`
- JSON schema：`references/schemas/*.json`
- 配置示例：`config/review.config.example.json`
- 安装脚本：`scripts/install.ps1`
