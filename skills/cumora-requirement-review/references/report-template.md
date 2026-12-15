# 需求审查报告模板（v4）

> 读者主要是人。第一屏必须能让人做决定；完整 JSON、日志、用例明细放运行目录。`review_runner.py render` 会自动生成同结构报告，本模板用于评审输出质量。

## 1. 审查结论（AI 建议）

```text
### **无法判定**

- **规则**：R2_UNDETERMINED
- **理由**：...（只列触发规则的事实，不写泛泛而谈）
- **阻断项**：F-... / AC-...
- **范围**：端 `mobile_ai` · 模块 `仓储管理` · requirement_key `4187`
- **基线**：`sha256:...` · change-set：`sha256:...`
```

必须写清：

- 结论只能是 `通过 / 有条件通过 / 不通过 / 无法判定`，对应 `R4_PASS / R3_CONDITIONAL / R1_BLOCKING / R2_UNDETERMINED`；
- “审查结论（AI 建议）”不冒充真人批准；
- 最大未知项、待真人决定事项、放行条件（若有）分别列出；
- 关键 AC 未真人确认、P0/P1 未独立复核、必查项 `not_checked` 时必须体现为“无法判定”，不能包装成通过。

## 2. 关键风险与需求追踪矩阵

### Top 风险

- 只展示有效、证据 `confirmed` 且完成独立复核的 P0/P1；最多 3–5 条，按严重度排序。
- 未完成复核的 P0/P1 单独放“待复核高风险（不计入已确认 Top）”，不得混入已确认 Top。

### 需求追踪矩阵（AC → 设计 → 执行 → 验证）

| AC ID | 关键 | 验收点 | 设计覆盖 | 设计 TC | 执行/验证 | 执行 TC | findings | 来源 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AC-4187-001 | 是 | ... | covered | AOR-12 | passed / unverified / failed | AOR-12 | F-... | 源需求#... |

重点标记：`关键=是`、`failed`、`unverified`、`partial`、`not_checked` 要使用文字 + 图标/颜色双重标记。

## 3. 关键发现

按有效严重度（P0 → P1 → P2 → P3）与稳定 ID 排序：

| ID | 严重度/状态 | 层面 | 标题 | 负责人 | 影响 | 建议 | 证据 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| F-<12位hex> | P1 · 已确认 · 待复核 · 仍存在 | code | ... | ... | ... | ... | path:line — 摘录 |

每条 finding 必须能读出：证据状态（已确认/待确认/未验证）、复核状态（待复核/已复核通过/复核改级/复核驳回）、生命周期（仍存在/已修复/已接受风险/已驳回）、负责人和期限/放行条件（若有）。

## 4. 分维度详情

按 `文档质量 / 代码层 / 链路层 / 模块交互层 / 产品维度层 / 测试质量` 分节，每节包含：

- 检查范围、已检查项、未检查项；
- 对应 findings；
- 检查回执（`review-coverage.json.checks[]`）：`passed` 带证据，`failed` 带 finding，`not_checked`/`not_applicable` 写原因。

文档质量表建议列：

| 需求号 | 阶段 | 类型 | 严重级别 | 证据状态 | 问题 | 判断依据 | 建议 | 负责人 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |

## 5. UT 覆盖率

> 覆盖率不等于质量；整文件口径不能冒充变更行覆盖率。

| 仓库 | 口径 | 状态 | 行覆盖率 | 分支覆盖率 | 说明 |
| --- | --- | --- | --- | --- | --- |
| recircle-platform | changed-production-lines | measured / PARTIAL / not_checked / NO_SOURCE_CHANGES | ... | ... | ... |
| recircle-platform-front | changed-files-full | ... | ... | ... | 整文件口径 |
| recircle-business-mobile | changed-files-full | ... | ... | ... | 整文件口径 |

后端测试失败或无 JaCoCo 时必须写 `not_checked` 并附日志路径，不写伪造百分比。

## 6. TC 执行

主报告只放摘要、关键失败项、无法执行项与未覆盖 AC；完整表放运行目录。

| 用例 ID | AC ID | 优先级 | 状态 | 实测/缺陷号 | 结果来源 | 实际部署版本 |
| --- | --- | --- | --- | --- | --- | --- |

状态使用：`✅ passed`、`❌ failed`、`⛔ blocked`、`⚪ not_run`、`🟠 invalidated`。部署版本缺失或不匹配时必须是 `invalidated`，不能贡献“关键 AC 已通过”。

## 7. 与上次审查的差异

- 新增：
- 已修复：
- 仍存在：
- 回归：

同一根因沿用稳定 `F-<12位hex>` ID 和 `first_seen_run`，不得重新编号造成历史追踪断裂。

## 8. 范围、版本与限制

- 5 仓远端核验 `snapshot_sha` 与 `logical_input_sha`（`sekeuitest` 已排除 `docs/审查报告/`）；
- 文档 blob SHA、源需求 sha256、TC 文档哈希；
- `tc.deployments[]` 逐组件实际部署版本与匹配依据；
- 工具版本、模型/角色版本、OCR 策略（默认 `disabled_by_policy`）；
- 未覆盖项与无法验证原因。

## 9. 执行偏差

- 扫描失败或未命中
- 文档缺失/orphan/格式不一致
- 源需求扫描件未提取（默认不 OCR）
- UT 测试失败/无报告
- TC 环境版本缺失或不匹配
- 疑似未带需求号的修复提交

## 10. 附录

- `run-manifest.json`
- `scan.json`
- `change-set.json`
- `docs-index.json`
- `acceptance-points.json`
- `review-coverage.json`
- `findings/merged.json`、`findings/review-log.json`
- `coverage/`、`tc/`、`logs/`

报告内链接必须是已核验的远端 URL 或指向本次 run 的相对路径；不能包含本地绝对路径、密码、token、Cookie、完整账号、真实手机号或未核验链接。
