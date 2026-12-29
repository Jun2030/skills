# {{requirement_key}} AI审查报告

> Cumora · 需求评审{{#if report_tag}} · {{report_tag}}{{/if}}
> 本文件记录 v6 固定 Markdown 结构与字段；实际 Markdown 由 `review_report.py` 从同一份 `report-data.json` 确定性生成。

| 项目 | 内容 |
| --- | --- |
| 端 / 模块 | {{scope_summary}} |
| 评审时间 | {{review_time}} |
| 评审耗时 | {{review_duration}} |
| 覆盖范围 | {{document_count}} 份文档 · {{changed_repo_count}} 仓库 · {{commit_count}} 提交 · {{file_count}} 文件 |
| 执行组合 | {{execution_combo}} |

## 01 审查概览

文档质量与代码质量评审的数据汇总，支持单需求与多需求自动适配。

| 指标 | 数值 | 说明 |
| --- | --- | --- |
| 需求数量 | **{{requirement_count}} 个** | {{requirement_ids_note}} |
| 评审问题 | **{{issue_count}} 项** | 文档质量 {{doc_issue_count}} 项 · 代码质量 {{code_issue_count}} 项 |
| 需人工决策 | **{{needs_decision_count}} 项** | 需确认业务口径、归属或数据策略 |
| UT覆盖率 | **{{ut_summary}}** | {{ut_note}} |
| TC通过率 | **{{tc_summary}}** | {{tc_note}} |

### 严重度分布

<!-- 多需求：按需求分列，表头为 {{#each requirements}}{{id}} | {{/each}} -->
按需求堆叠（主需求归属：跨需求问题计入其首个需求，保证图表总数与评审问题总数一致）。

| 严重度 | {{#each requirements}}{{id}} | {{/each}}合计 |
| --- | {{#each requirements}}---: | {{/each}}---: |
| P0 严重 | {{#each requirements}}{{p0_primary_count}} | {{/each}}{{p0_count}} |
| P1 较高 | {{#each requirements}}{{p1_primary_count}} | {{/each}}{{p1_count}} |
| P2 一般 | {{#each requirements}}{{p2_primary_count}} | {{/each}}{{p2_count}} |
| P3 建议 | {{#each requirements}}{{p3_primary_count}} | {{/each}}{{p3_count}} |
| **合计** | {{#each requirements}}{{primary_issue_count}} | {{/each}}{{issue_count}} |

{{#each requirements}}
- {{id}}：{{title}}（主需求归属 {{primary_issue_count}} 项）
{{/each}}

<!-- 单需求：不使用需求分列，改为 -->
<!-- | 严重度 | 问题数 | 占全部 | -->
<!-- | --- | ---: | ---: | -->
<!-- | P0 严重 | {{p0_count}} | {{p0_share}} | -->

### 评审区域构成

| 评审区域 | 问题数 | 占全部 | P0 | P1 | P2 | P3 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 文档质量 | {{doc_issue_count}} | {{doc_issue_share}} | {{doc_p0_count}} | {{doc_p1_count}} | {{doc_p2_count}} | {{doc_p3_count}} |
| 代码质量 | {{code_issue_count}} | {{code_issue_share}} | {{code_p0_count}} | {{code_p1_count}} | {{code_p2_count}} | {{code_p3_count}} |

## 02 评审问题

统一列出文档与代码问题，按严重度从高到低分组；每个问题包含列表概览与完整详情。{{issues_duration_suffix}}

<!-- 以下按 P0 严重 → P1 较高 → P2 一般 → P3 建议 依次生成；级别内按需人工决策优先，再按编号排序 -->
### {{severity}} {{severity_name}}（{{severity_issue_count}} 项）

| 编号 | 需求 | 需人工决策 | 区域 / 类别 | 问题与影响 | 负责人 |
| --- | --- | --- | --- | --- | --- |
{{#each severity_issues}}
| {{id}} | {{requirements_joined}} | {{needs_decision_label}} | {{area_label}} / {{dimension_label}} | **{{title}}**；影响：{{impact}} | {{owner_label}} |
{{/each}}

### 问题详情

#### {{severity}} {{severity_name}}

{{#each severity_issues}}
##### {{id}} · {{title}}

- **标签**：{{severity}} {{severity_name}} · {{decision_tag}} · {{area_label}} · {{id}}
- **涉及需求**：{{requirements_joined}}
- **负责人**：{{owner_detail}}
- **评审区域**：{{area_label}}
- **文档阶段 / 审查视角**：{{dimension_value}}
- **审查维度**：{{dimensions_joined}}
- **关联视角**：{{related_perspectives_joined}}（无则不输出此行）
- **证据等级 / 涉及仓库**：{{evidence_level_or_repo}}
- **评审角色**：{{recorder}}
- **问题描述**：{{description}}
- **影响**：{{impact}}
- **建议动作**：{{recommendation}}
- **证据与引用**：
  - `{{evidence_ref}}`：“{{evidence_quote}}”

###### {{ai_prompt_title}}

```text
{{ai_prompt}}
```

{{/each}}

## 03 UT 覆盖率

耗时：{{ut_duration_display}}

### 核心指标 · 需求变更

| 指标 | 当前 | 较基线 | 较上次 | 覆盖明细 |
| --- | ---: | ---: | ---: | --- |
| 变更行覆盖率 | {{line_rate}} | {{baseline_line_delta}} | {{previous_line_delta}} | {{line_covered}} / {{line_total}} 变更行被覆盖 |
| 变更分支覆盖率 | {{branch_rate}} | {{baseline_branch_delta}} | {{previous_branch_delta}} | {{branch_covered}} / {{branch_total}} 变更分支被覆盖 |

> 较基线是指这批需求对比首次跑完的覆盖率。
> 较上次是指这批需求对比上次跑完的覆盖率。
> 无历史数据或统计范围不一致时，对应对比项留空，不生成占位百分比。

### 执行范围与结果

- **模块数**：{{ut_module_count}} 个
- **单测数**：{{ut_tests_total}} 项
- **失败数**：{{ut_tests_failed}} 项
- **总耗时**：{{ut_duration}}

| 模块 / 仓库 | 执行记录 | 变更行 · 覆盖率 | 变更分支 · 覆盖率 | 整模块 · 行覆盖率 | 整模块 · 分支覆盖率 | 单测 | 通过 / 失败 | 耗时 | 状态 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
{{#each ut_modules}}
| {{name}} / {{sublabel}} | {{record}} · {{evidence_path}} | {{changed_line_rate}} | {{changed_branch_rate}} | {{line_rate}} | {{branch_rate}} | {{tests_total}} | {{tests_passed}} / {{tests_failed}} | {{duration}} | 已完成 |
{{/each}}

{{#if ut_failure_summary}}
单测失败 {{ut_tests_failed}} 项：{{ut_failure_summary}}。
{{/if}}

> 当 `execution.ut.status` 为 `SKIPPED_BY_USER`、`PARTIAL`、`FAILED` 或 `BLOCKED` 时，本节只展示状态、请求来源、原因、进度与已保留证据摘要（如有），不生成指标、空图或 `0%`。

## 04 TC 真实执行

### 执行范围与结果

阶段四文档全部用例由 `ego-browser` 真实执行；测试对象仅经业务 API 创建并保留。{{tc_duration_suffix}}

| 项目 | 结果 |
| --- | --- |
| 阶段四文档 | {{stage4_docs}} 份 · {{planned_cases}} 条用例 |
| 用例总数 | {{total_cases}} 条（无优先级筛选） |
| TC 通过率 | **{{tc_pass_rate}}** · {{tc_passed}} 通过 / {{tc_failed}} 失败{{tc_extra_statuses}} |
| API 造数 | {{api_capabilities}} 个 API · 创建 {{created_objects}} 个对象 · 保留 {{retained_objects}} · 移除 {{removed_objects}} · 直接写库 0 次 |
| 执行证据 | {{screenshots}} 张截图 · {{read_only_assertions}} 次只读断言 |
| TaskSpace 会话 | `{{session}}` |
| 测试数据前缀 | `{{object_prefix}}` |
| 证据目录 | `{{evidence_path}}` |

### 用例执行明细

| 用例 | 归属文档 | 需求 | 优先级 | 场景与结果说明 | 负责人 | 测试数据 | 状态 | 证据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
{{#each tc_cases}}
| {{id}} | {{document_short_name}} | {{requirements_joined}} | {{priority}} | {{title}}；{{result_note}} | {{owner_label}} | {{data}} | {{status_label}} | {{evidence_label}} |
{{/each}}

> “归属文档”为常驻列，固定放在“用例”后，整列填充各用例的文档短名（`documentPath` basename 去掉 `.md` 与 `-阶段四-测试用例文档` 后缀）；HTML 与 Markdown 固定 9 列一致。“证据”列只写 `N 张截图` 或 `无截图`，不拼耗时；耗时仅在 HTML 详情弹窗中展示。

> 当 `execution.tc.status` 为 `SKIPPED_BY_USER`、`PARTIAL`、`FAILED` 或 `BLOCKED` 时，本节只展示状态、请求来源、原因、进度与已保留证据摘要（如有），不生成通过率、空图或伪造明细。阶段四规范不合格时保留 `DOC_SCHEMA_INVALID` 与具体错误，且只阻断 TC。

## 05 评审范围

文档评审覆盖源需求与阶段一至四，代码评审按四个视角汇总。

### 文档评审范围

{{stage_count}} 个阶段 · {{stage_document_count}} 份阶段文档{{#if source_document_count}} + {{source_document_count}} 份源需求{{/if}}

#### 源需求 · 输入文档

源需求文档 · {{source_document_count}} 份

| 文档 | 路径 | 需求 |
| --- | --- | --- |
{{#each source_documents}}
| {{name}} | `{{path}}` | {{requirements_joined}} |
{{/each}}

<!-- 以下按阶段一至阶段四依次生成 -->
#### {{stage_no}} · {{stage_name}}

- **文档口径**：{{document_mode}}｜{{stage_issue_count_text}}｜{{stage_highest_severity_text}}

| 文档 | 路径 | 需求 |
| --- | --- | --- |
{{#each stage_documents}}
| {{name}} | `{{path}}` | {{requirements_joined}} |
{{/each}}

### 代码评审范围

{{changed_repo_count}} / {{total_repo_count}} 仓有变更 · {{commit_count}} 提交 · {{file_count}} 文件

#### 审查视角

| 视角 | 问题数 | 占全部代码问题 | 最高严重度 | 严重度构成 |
| --- | ---: | ---: | --- | --- |
{{#each perspectives}}
| {{index}} {{name}} | {{issue_count}} 项问题 | {{share}} | {{highest_severity}} | {{severity_breakdown}} |
{{/each}}

> 占比 = 该视角问题数 / 全部代码质量问题数（{{code_issue_count}} 项）。

#### 需求代码范围

{{requirement_count}} 个需求 · 按需求关联统计

| 需求 | 提交 | 代码文件 | 提交人 | 涉及仓库 |
| --- | ---: | ---: | --- | --- |
{{#each requirements}}
| {{id}} · {{title}} | {{commits}} | {{files}} | {{committers_joined}} | {{repos_joined}} |
{{/each}}

> 按需求分别统计关联的提交数量、代码文件、提交人与仓库；同一提交同时服务多个需求时会在各需求下分别计入，因此各需求之和可能大于报告顶部去重后的总数。

#### 范围信息

##### 评审判据

- 提交代码：{{changed_repo_count}} 仓 · {{commit_count}} 提交 · {{file_count}} 文件
- 源需求：{{source_document_count}} 份
<!-- 按阶段循环 -->
- {{stage_no}} {{stage_name}}：{{stage_document_count}} 份

源需求文档：{{source_document_names}}；阶段一至阶段四文档明细见“文档评审范围”。

##### 仓库与快照

- **有变更**：{{changed_repos_joined}}
- **未变更基线**：{{unchanged_repos_joined}}

##### 覆盖范围

{{scope_note}}

---

Cumora 需求审查 · v6 固定报告模板

本报告仅呈现审查数据，最终处置由人工判断。
