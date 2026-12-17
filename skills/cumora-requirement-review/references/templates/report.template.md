# {{requirement_key}} AI审查报告

> Cumora · 需求评审{{#if report_tag}} · {{report_tag}}{{/if}}

| 项目 | 内容 |
| --- | --- |
| 端 / 模块 | {{scope_summary}} |
| 评审时间 | {{review_time}} |
| 覆盖范围 | {{document_count}} 份文档 · {{changed_repo_count}} 仓库 · {{commit_count}} 提交 · {{file_count}} 文件 |

## 01 审查概览

文档质量与代码质量评审的数据汇总，支持单需求与多需求自动适配。

| 指标 | 数值 | 说明 |
| --- | --- | --- |
| 需求数量 | **{{requirement_count}} 个** | {{requirement_ids_note}} |
| 评审问题 | **{{issue_count}} 项** | 文档质量 {{doc_issue_count}} 项 · 代码质量 {{code_issue_count}} 项 |
| 需人工决策 | **{{needs_decision_count}} 项** | 需确认业务口径、归属或数据策略 |
| 评审文档 | **{{document_count}} 份** | {{stage_count}} 个阶段 · {{stage_document_count}} 份阶段文档 + {{source_document_count}} 份源需求 |
| 代码范围 | **{{changed_repo_count}}/{{total_repo_count}} 仓有变更** | {{commit_count}} 个提交 · {{file_count}} 个文件 |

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

统一列出文档与代码问题，按严重度从高到低分组；每个问题包含列表概览与完整详情。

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

## 03 评审范围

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

Cumora 需求审查 · v5 固定报告模板

本报告仅呈现审查数据，最终处置由人工判断。
