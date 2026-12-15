# Cumora 需求审查规范 v4

| 项目 | 内容 |
| --- | --- |
| 生效日期 | 2026-12-15 |
| 适用对象 | Nova、Atlas、Bram、Iris |
| 适用范围 | 群内反馈“需求已完成 + 需求号”后的需求完成度审查 |

> 本规范的目标不是“多写几份报告”，而是让四个 Agent 按同一套证据、同一套变更范围、同一套结论口径协作，最终给出一份人能在五分钟内看懂并做决定的报告。本规范以四个可验证的锚点组织审查：**受控的验收点基线、唯一的变更集、可复核且可追踪的 finding、能区分“查过且通过”和“没有查”的检查回执**。

---

## 零、总原则

### 0.1 七条硬原则

1. **唯一性标准。** 一份规范只描述当前唯一生效的规则，不附沿革说明、不设新旧对照；一个概念只在一处定义，其他位置以引用出现；每类事实只有一个权威载体（`change-set.json`、`acceptance-points.json`、`review-coverage.json`、`run-manifest.json`、`report-model.json`、Cumora 主 MD）；放行结论只按 §9.2 的顺序取首个命中项。
2. **不破坏开发者工作区。** 禁止对任何人的当前分支执行 `git reset --hard`、`git clean`、强制切换或强制推送。审查必须在独立 worktree 或只读快照中完成。
3. **先同步，再看快照。** 不得直接信任本地已有的 `origin/test` 引用。每次运行先执行 `git fetch`，再用 `git ls-remote` 核对远端当前 SHA，并以实际抓取到的对象创建快照。抓取失败、远端不可达或两步 SHA 不一致时停止，不得用缓存引用下结论或写“未命中”。
4. **结论先行，且未查不等于通过。** 报告第一屏必须回答：能不能发、为什么、最危险的问题是什么、放行条件和需要人决定什么。没有检查记录不能算“无问题”。
5. **证据可追溯、最小化、可脱敏。** 每条问题必须有证据：代码文件与行号、文档章节或原文引用、TC 截图/页面文本、命令输出。证据只保留判断所需的最少内容，凭据、令牌和个人敏感信息不得进入报告或日志；原始敏感数据不得“先存后删”。
6. **快照、部署与范围可复现。** 每次审查记录远端 SHA、快照 SHA、文档 blob SHA、源需求文件哈希、实际部署版本、测试数据版本、工具与模型版本；代码审查、UT、TC 和 finding 必须读取同一个 `change-set.json` 和同一版 `acceptance-points.json`。
7. **人做决定。** AI 只给建议、证据和风险；需求范围、是否接受风险、最终是否放行由真人拍板。`human_decision` 与 AI 推荐结论分开记录，不能用人签批覆盖原始 finding。

### 0.2 术语

| 术语 | 含义 |
| --- | --- |
| 主报告 | Cumora 文档区中的一份 Markdown 报告，按需求号组合唯一 |
| 需求号组合 | 需求号去重后按数值升序用 `-` 连接，如 `4184-4189-4190`；这是主报告的稳定标识 |
| 运行目录 | sekeuitest 中一次审查的全部支撑产物目录 |
| 判据文档 | 原始需求、阶段一至阶段四文档 |
| 验收点基线 | 经提取、独立完整性复核和确认后冻结的 `acceptance-points.json`，编号 `AC-<需求号>-<三位序号>` |
| 变更集 | `change-set.json`：本次审查纳入的提交、合并冲突解决和文件；代码审查、UT、TC 共用这一范围 |
| 已确认问题 | 证据充分、可复现或可直接定位的问题。已确认不等于已通过独立复核 |
| 复核 | P0/P1 由另一名 Agent 或真人检查证据与严重级别；结论写入 `review`，不修改原始证据 |
| 待确认 | 证据不足、需求本身有歧义，或需要真人确认的问题 |
| 未验证 | 环境、权限、数据或工具不足，无法得出结论 |
| 检查回执 | `review-coverage.json` 中每个检查项的 `passed/failed/not_applicable/not_checked` 记录 |

---

## 一、角色与产物

### 1.1 角色矩阵

#### 角色与产出

| 角色 | 职责 | 必须产出 |
| --- | --- | --- |
| **Nova** | 流程编排、远端同步与快照、变更集、文档定位、AC 候选提取、文档质量审查组织、测试质量结论汇总、合并去重、报告生成与发布 | `run-manifest.json`、`scan.json`、`change-set.json`、`docs-index.json`、AC 候选、`findings/merged.json`、`review-coverage.json`、`report-model.json`、主 MD |
| **Atlas** | 代码层、链路层：代码缺陷、接口契约、服务与数据链路、安全与性能底线；代码/接口断言的技术可验证性；三仓 UT 采集 | `findings/atlas.json`、`coverage/*` |
| **Bram** | 模块交互层：跨需求/跨模块契约、历史数据兼容、回归影响面；业务场景/边界/权限的测试设计完整性；AC 完整性独立复核 | `findings/bram.json`、AC 复核意见 |
| **Iris** | 产品维度层：体验一致性、信息架构、文案、异常态、可访问性；报告的面向人可读性检查 | `findings/iris.json`、报告可读性意见 |

#### 每项工作只有一个主责（R）和一个最终负责者（A）

| 环节 | 唯一主责（R） | 协同/复核（C） | 最终负责（A） |
| --- | --- | --- | --- |
| 触发、幂等、并发、快照 | Nova | Atlas 校验快照 SHA | Nova |
| 提交扫描与 `change-set.json` | Nova | Bram 抽查范围边界；Atlas 复核疑似修复提交是否影响代码结论 | Nova |
| AC 候选提取与 `acceptance-points.json` | Nova | Bram 独立对照源需求和阶段一，检查遗漏与过度拆分；Atlas 检查可验证性 | 关键 AC：需求 owner 或测试 owner（真人）；非关键 AC：非提取者 Agent 复核 |
| 文档质量审查 | Nova | Iris 检查产品/体验维度；Atlas 检查技术可行性；相关发现按 P0/P1 复核 | Nova |
| 代码层、链路层 | Atlas | 其他 Agent 或真人复核 P0/P1 | 独立复核者（P0/P1）；Atlas（P2/P3） |
| 模块交互层 | Bram | Atlas 复核接口/数据影响，Iris 复核产品影响 | 独立复核者（P0/P1）；Bram（P2/P3） |
| 产品维度层 | Iris | Bram 或 Atlas 复核 P0/P1 | 独立复核者（P0/P1）；Iris（P2/P3） |
| 测试设计质量 | Nova | Atlas 负责代码/接口断言与测试数据可行性；Bram 负责场景、边界、权限、异常和跨模块覆盖 | Nova 汇总 |
| 三仓 UT 覆盖率 | Atlas | Nova 校验范围必须等于 `change-set.json` 的源码范围 | Atlas |
| TC 执行与环境核验 | Nova | Atlas 提供接口、构建和部署版本证据 | Nova |
| finding 合并、去重、跨 run 回归对比 | Nova | 任何严重级别或归属变化必须保留原 finding，不得静默改级 | Nova |
| 报告、发布、链接校验 | Nova | Iris 检查第一屏可读性与无障碍；Atlas 抽查数字与证据 | Nova |
| 是否接受风险、最终是否放行 | 发布流程指定的真人决策人 | 需求 owner、测试负责人、四名 Agent 提供证据和建议 | 该真人决策人（须具名） |

协作规则：

- 所有角色只通过结构化 JSON 交接，不以聊天记录作为唯一交付。
- 每条 finding 必须有稳定 ID、所属需求、层面、严重度、证据状态、生命周期、证据、影响、建议、负责人和（P0/P1 的）独立复核记录；完整字段见 §1.4 与附录 D。
- **证据状态与复核状态分开。** `verification.status` 表示证据是否充分；`review.status` 表示 P0/P1 是否被另一名非作者 Agent 或真人复核。P0/P1 的复核字段、终态条件与独立复核者约束以 §1.4 为唯一权威定义；复核状态如何进入结论以 §9.2 为准。
- Nova 负责合并与去重，但没有复核记录时不能替复核者签署，也不能独自把 P0/P1 改为 P2/P3。复核不通过须给出证据与理由，原 finding 和复核记录都保留。
- 事实以实际抓取的 `origin/test` 快照为准，不以本地分支显示、未 fetch 的 remote-tracking ref 或记忆判断。抓取验证流程见 §3.2。
- 判据优先级：带批准记录的验收点基线/需求变更 > 源需求原文 > 阶段文档交叉引用 > 项目规范/设计系统 > 经验判断。若阶段文档与源需求不同但有可定位的 owner 确认或变更审批记录，按“已批准澄清”处理并记录依据；没有批准记录的偏离才判为矛盾。无法裁决时标“待确认”，指定人类负责人，不搞 Agent 投票。
- 对同一输入连续运行两次，`review-coverage.json` 的必查项不得减少，`change-set.json` 和 AC 基线哈希必须一致；结论变化必须能由证据或明确输入变化解释。

### 1.2 一次审查的产物

一次审查使用一个 `run-id`：

```text
requirements = 去重、转整数、升序排列的需求号
requirement_key = requirements.join("-")            # 例：4184-4189-4190
run-id = YYYYMMDD-HHmmss-<sekeuitest 快照短 SHA 7 位>
```

时间戳用于区分同一天内的多次运行；短 SHA 取实际抓取并核验的 `origin/test` 快照，不取未同步的本地 `HEAD` 或旧 `origin/test`。`requirement_key` 必须用于所有报告标识、目录和幂等比较；`/review 4201 4187 4201` 与 `/review 4187 4201` 是同一组。

目录的唯一入口由 `docs-index.json` 决定：命中判据文档只出现 `web_ai` 或 `mobile_ai` 时取该端；两端都有取 `cross-end`；无判据取 `unknown-end`。模块只有一个取该模块名；多个取 `cross-module`；无判据取 `unknown-module`。这个选择写入 `run-manifest.json.scope`，后续运行不得因触发顺序或当前工作目录不同而改变。

运行目录固定为：

```text
D:\SkRepos\sekeuitest\docs\审查报告\<端>\<模块>\<需求号组合>\<run-id>\
```

目录内容：

```text
acceptance-points.json         # 验收点基线；AC 的 ID、来源、关键性、确认和验证状态
change-set.json                # 唯一变更集：提交、合并冲突解决、文件范围、排除原因
review-coverage.json           # 每个检查项是 passed / failed / not_applicable / not_checked
report-model.json              # 主 MD、HTML、决策的唯一数据源
run-manifest.json              # 远端 SHA、快照、部署、环境、工具、模型版本
scan.json                      # 5 仓扫描结果
docs-index.json                # 文档定位、front-matter 校验、orphan 文档
findings\
  nova.json / atlas.json / bram.json / iris.json
  merged.json                  # 通过校验、去重后的 finding
  review-log.json              # P0/P1 独立复核记录（同 merged 中的 review）
coverage\
  coverage-summary.json        # 三仓口径、范围、行/分支、状态、阈值
  platform-jacoco.xml
  platform-summary.json
  front-coverage-final.json
  mobile-coverage-final.json
tc\
  tc-results.json
  evidence\                    # 已脱敏的截图、页面文本、失败日志
logs\
  README.md                    # 本次运行说明
report.md                      # 归档快照，与 Cumora 主 MD 同源
report.html                    # 自包含 HTML，供人阅读/打印
```

同级维护 `index.md`，列出历次 run 的时间、结论、P0/P1 数量、`requirement_key` 和经过验证的链接。`index.md` 只做索引，不参与判据；不得把一个旧 `run-id` 的结果冒充本次结果。

### 1.3 运行清单

`run-manifest.json` 至少包含：

```json
{
  "run_id": "20261215-092100-71c6207",
  "scope": {
    "requirements": ["4187", "4201"],
    "requirement_key": "4187-4201",
    "end": "mobile_ai",
    "module": "仓储管理",
    "input_hash": "sha256:..."
  },
  "trigger": {
    "channel": "group",
    "triggered_by": "实际触发人",
    "triggered_at": "2026-12-15T09:21:00+08:00"
  },
  "repos": [
    {
      "name": "sekeuitest",
      "ref": "refs/heads/test",
      "remote_url": "git@192.168.110.9:recircle-test-autoscript/sekeuitest.git",
      "local_ref_before": "febcf35...",
      "fetched_sha": "71c6207...",
      "ls_remote_sha": "71c6207...",
      "snapshot_sha": "71c6207...",
      "logical_input_sha": "sha256:...",
      "fetched_at": "2026-12-15T09:21:05+08:00",
      "snapshot_path": "D:\\...\\runs\\...\\repos\\sekeuitest",
      "clean": true
    }
  ],
  "documents": [
    {
      "path": "docs/web_ai/仓储管理/转运任务/4187-阶段三-技术方案文档.md",
      "blob_sha": "git blob sha",
      "requirements": ["4187"],
      "source": ["docs/源需求/GYHL-1.7.0-ZYF-需求说明书.docx"],
      "source_sha256": "..."
    }
  ],
  "deployments": [
    {
      "component": "recircle-platform/backend",
      "repo": "recircle-platform",
      "url": "https://...",
      "actual_commit": "a1b2c3d...",
      "build_id": "...",
      "artifact_sha256": "...",
      "verified_by": "deployment_api",
      "evidence_ref": "logs/deployment.json#/items/0",
      "observed_at": "2026-12-15T09:25:00+08:00",
      "matches_snapshot": true
    }
  ],
  "tc_environment": {
    "tc_base_url": "...",
    "test_data_version": "...",
    "browser": "ego-browser <version>",
    "account_refs": [
      {"alias": "ACCOUNT-01", "role": "复核员", "tenant_ref": "TENANT-01", "write_allowed": false}
    ],
    "raw_credentials_stored": false
  },
  "tools": {
    "ocr": "<version>",
    "node": "<version>",
    "java": "<version>",
    "maven": "<version>"
  },
  "agents": [
    {"role": "Nova", "model": "...", "prompt_version": "..."},
    {"role": "Atlas", "model": "...", "prompt_version": "..."},
    {"role": "Bram", "model": "...", "prompt_version": "..."},
    {"role": "Iris", "model": "...", "prompt_version": "..."}
  ]
}
```

- 每个仓都必须有 `remote_url`、`local_ref_before`、`fetched_sha`、`ls_remote_sha`、`snapshot_sha`、`logical_input_sha`、`fetched_at`。`snapshot_sha` 必须等于核验后的远端 SHA；否则停止本次运行。`logical_input_sha` 是计算幂等用的逻辑输入摘要：除 `sekeuitest` 外等于对应 `snapshot_sha`；`sekeuitest` 取 `git ls-tree -r -z <snapshot_sha> -- . ':(exclude)docs/审查报告'` 的条目，解析为 `{path, mode, blob}`，按 UTF-8 路径字节升序排序后做 §3.5 的规范化 JSON SHA-256（写成 `sha256:<64hex>`）。这样本次发布写入 `docs/审查报告/` 不会改变下一次同一需求运行的逻辑输入摘要。
- `deployments` 是数组，至少包括所有参与 TC 运行或被审查变更影响到的运行时组件。`matches_snapshot` 由实际部署 commit 与（或）由该 commit 构建产物的 attestation 对照得出；只凭页面显示的版本号不算。
- `account_refs` 只记角色、租户标识和别名，不写密码、token、Cookie、完整账号、手机号等凭据或个人敏感信息。
- `scope.input_hash` 是 `requirement_key`、5 仓 `logical_input_sha`、文档 blob/源需求哈希、TC 文档哈希、`deployments[].actual_commit`、测试数据版本、工具与模型版本和审查配置的规范化 JSON 的 SHA-256。相同的 `input_hash` 只是沿用最近一次结果的必要条件，不是充分条件：还必须确认当前 AC 确认状态、`baseline_id`、风险接受、豁免和 `human_decisions` 状态与旧 run 相同。旧归档永远保留。

### 1.4 finding 统一结构

附录 D 给出机器可读的 JSON Schema。所有角色和 Nova 合并后的 finding 使用同一结构。

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `schema_version` | 是 | `"1.0"` |
| `id` | 是 | 稳定 ID，规则见下方；不得因合并、排序或更换 run 重编 |
| `fingerprint` | 是 | 稳定根因标识；用于去重、跨 run 对比和回归判断 |
| `requirements` | 是 | 受影响的真实需求号数组，升序；全局问题可为空数组并设置 `scope` |
| `scope` | 是 | `requirement` / `cross_requirement` / `global` |
| `layer` | 是 | `doc` / `code` / `chain` / `module` / `product` / `test` / `coverage` |
| `severity` | 是 | `P0` / `P1` / `P2` / `P3`（作者判定；最终按复核结果计算） |
| `verification.status` | 是 | `confirmed` / `needs_confirmation` / `not_verified`（证据状态，不等于复核状态） |
| `lifecycle.state` | 是 | `active` / `resolved` / `accepted_risk` / `dismissed`；`accepted_risk` 必须带 `risk_acceptance{accepted_by,accepted_at,rationale,review_due_at}`，只能由真人设置；`resolved` 必须带修复与复验记录 `resolution`，P0/P1 的复核须为 `approved` 或 `severity_changed`；`dismissed` 只在 `review.status=rejected` 时成立；复核仍为 `pending` 的 P0/P1 不得转为 `resolved` 或 `dismissed` |
| `title` | 是 | 一句话说明问题，不写泛泛的“建议优化” |
| `root_cause_key` | 是 | 归一化根因键，如 `recircle-platform:OrderService.submit:duplicate-submit` 或 `doc:...md#状态机`；不含行号、run-id、时间 |
| `ac_ids` | 是 | 关联的验收点 ID 数组；无关联写 `[]` |
| `evidence` | 是 | 证据对象数组，至少一项；每项包含 `type`、`ref`、`excerpt`（可空）、`sha256`（可空）、`redacted` |
| `impact` | 是 | 对用户、数据、权限、发布的实际影响 |
| `recommendation` | 是 | 可执行的修复建议或验证下一步 |
| `owner` | 是 | 需求/模块负责人、文档 owner、代码提交人或“待确认” |
| `owner_status` | 是 | `assigned` / `unassigned`；`owner="待确认"` 时必须为 `unassigned` |
| `confidence` | 是 | `high` / `medium` / `low` |
| `source_role` | 是 | 产出该 finding 的角色 |
| `source_roles` | 是 | 合并后全部作者角色（去重数组）；`source_role` 仍记首位作者，合并时不得覆盖或丢掉其他来源角色 |
| `source_finding_ids` | 是 | 合并前的角色内 ID 数组 |
| `first_seen_run` / `last_seen_run` | 是 | 首次、最近一次仍被检查到的 run-id |
| `review` | P0/P1 必填 | 独立复核对象；其他级别可为 `null`。只允许不属于 `source_roles` 的 Agent 或真人填写；终态必须填写复核人、时间、理由和最终级别 |

`evidence[]` 类型固定为 `code`、`doc`、`command`、`screenshot`、`page_text`、`api_response`、`coverage`、`test`。`ref` 使用仓库相对路径加符号/行号、文档相对路径加章节或经脱敏的截图相对路径；`excerpt` 只放判断所需的最小文本，凭据和个人敏感信息必须替换为 `[REDACTED]`，并令 `redacted=true`。没有可公开摘录时 `excerpt=""`，但 `ref` 和 `sha256` 必须有。

`review` 至少包含 `status`（`pending` / `approved` / `severity_changed` / `rejected`）、`reviewer_kind`（`agent` / `human`）、`reviewer`（角色或标识）、`reviewed_at`、`rationale`、`final_severity`。`pending` 的 `final_severity` 必须为 `null`。`approved` 表示认可原级别，必须填 `final_severity` 且语义上等于原 `severity`；`severity_changed` 必须填不同于原级别的有效 `final_severity`；`rejected` 表示证据不成立或根因不成立，`final_severity=null`，原 finding 保留并进入 `dismissed`。`approved`/`severity_changed`/`rejected` 均为终态，`reviewer_kind`、`reviewer`、`reviewed_at`、`rationale` 必须全部非空；复核人为 Agent 时须是未参与该 finding 的具名角色。**复核者不能出现在 `source_roles` 中**：同一根因合并时由 Nova 合并全部作者角色，任何原作者（包括非首位作者）都不得复核；没有例外。

决策采用 `effective_severity`：`approved` 和 `severity_changed` 都使用 `review.final_severity`（`approved` 的 `final_severity` 必须等于原 `severity`），`rejected` 不参与。所有终态复核都要通过人工校验“复核者不在 `source_roles`”并确认 `final_severity` 的语义；这些约束超出 JSON Schema 能表达的范围，发布前校验失败就不得发布。P0/P1 缺少 `review` 或 `review.status=pending` 时，该 finding 不能作为放行依据；结论按 §9.2 优先序取首个命中项（通常是“无法判定”；若另有独立完成复核的 P0 或关键 AC 失败，则为“不通过”）。

`lifecycle.state=accepted_risk` 只能由真人设置，必须有 `risk_acceptance`；AI 不得设置该状态或代签。风险接受记录保留在 finding，不得把原始级别人工覆盖成“无问题”。**`accepted_risk` 仍是有效风险，不自动转为“通过”**：AI 建议仍按有效级别进入 §9.2，人工接受单列在 `human_decisions`，不得把风险接受等同于问题已解决。

`lifecycle.state=resolved` 必须有 `resolution{resolved_at,resolved_by,evidence_refs,verified_by,verified_at}`，`verification.status=confirmed`，有当前快照中的修复证据和独立复验；P0/P1 还要求复核已完成且为 `approved`/`severity_changed`。`dismissed` 只有复核 `rejected` 才能成立；不能仅把状态改为 `resolved`/`dismissed` 就绕过复核。`active` 和 `accepted_risk` 都是“仍有效”的风险状态。

**稳定 ID 与指纹规则：**

```text
fingerprint = "sha256:" + SHA256(JSON.stringify({
  requirements: sorted(requirements),
  layer: layer,
  root_cause_key: root_cause_key
}))
id = "F-" + fingerprint 十六进制部分的前 12 位
```

`root_cause_key` 必须表达根因而不是运行位置；修改行号、提交 SHA、标题措辞不改变它。合并前同一根因的多个 finding 由 Nova 保留最早的 ID 并归并 `source_finding_ids`。修复或新证据只能更新证据、状态和复核记录；只有根因变化才生成新 ID。禁止让模型按顺序重新生成 `F-001`。

---

## 二、触发与运行控制

### 2.1 触发与归一化

审查只由以下两种等价信号启动：

1. 明确命令：`/review 4187`、`/review #4187`、`/review 4187 4201`（推荐，歧义最少）。
2. 群内明确声明“需求已完成 / 开发完成”并提供至少一个需求号，例如“4187 需求已完成”。

不在群内、未明确声明完成、或只有需求号但没有完成语义的消息，不自动启动。需求号支持 `4187`、`#4187`，一律去重、转整数、升序归一化；保留原始消息和触发人。出现以下情况必须先向触发人确认，不能自行猜测：

- 消息里同时出现日期、订单号、MR 号等数字，无法判断哪些是需求号；
- 需求号不在当前迭代或仓库中；
- 同一需求号在多个端/模块都有文档；
- 只有 `/review` 但需求号缺失或为空。

### 2.2 触发权限

- 允许触发：需求负责人、测试负责人、模块负责人、管理员。
- 其他人触发：先 @ 需求负责人确认，确认后再启动。
- 未触发时不扫描、不生成报告、不写任何文件。

### 2.3 幂等与并发

- 幂等键是 `requirement_key`（已排序去重），不是原始消息文本。
- 同一 `requirement_key` 正在运行时，重复触发返回当前 `run-id`，不重复启动。
- 每次触发先做 §3.2 的只读远端核验与同步，再计算 §1.3 的 `scope.input_hash`。`input_hash` 未变也不得直接返回旧报告：必须重读当前人工确认/审批记录，核对 AC `baseline_id`、风险接受、豁免和 `human_decisions` 状态均与最近一次完整 run 相同，才可幂等返回；任一项不同都必须重新计算并新建 run，不能仅凭上次缓存判断“输入未变化”。
- 输入变化时新建 run，旧 run 一律保留；新的 `run-id` 中的时间戳和快照 SHA 必须反映本次实际抓取。
- 同一 `requirement_key` 的报告发布串行执行；同一仓库只读快照可并行，但 worktree 目录必须按 `run-id` 隔离。推送遇到远端前进时按 §10.3 重放，禁止 force push。
- 所有仓（包括 sekeuitest）的审查读取都在独立 detached worktree 中完成；开发者当前工作区、索引、HEAD 和未提交的修改不得被切换、清理或提交。

### 2.4 动作链

```text
群反馈 / /review
  → 触发校验、权限与需求号归一化
  → 五仓 ls-remote + fetch + 以远端实际 SHA 建只读快照
  → 只读采集当前部署、工具与模型版本并计算 input_hash（此时不直接返回旧报告）
  → 提交扫描、疑似修复确认、生成 change-set.json
  → 文档定位、源需求读取、提取并确认 acceptance-points.json
  → 幂等校验：重读人工确认/审批记录，核对 input_hash、change_set_hash、baseline_id、风险接受、豁免与 human_decisions 状态；仅全部相同时返回旧报告，否则继续
  → 文档质量审查
  → 四层审查 + 测试质量审查，逐项写 review-coverage.json
  → 按同一 change-set 采集 UT 覆盖率
  → 核验 deployments，按 AC 执行 TC
  → 校验 finding 契约、去重、P0/P1 独立复核、生成 review-log
  → 计算决策、放行条件、人工待决事项和跨 run 回归对比
  → 生成 report-model.json / 主 MD / HTML
  → 在独立发布 worktree 提交并推送 sekeuitest test
  → 验证 Cumora 与 GitLab 链接，写入发布状态
```

## 三、安全快照与提交扫描

### 3.1 仓库配置

默认 5 仓：

| # | 仓库 | 类型 | 默认路径 |
| --- | --- | --- | --- |
| 1 | `recircle-business-mobile` | 移动端 | `D:\SkRepos\recircle-business-mobile` |
| 2 | `recircle-platform-front` | 前端 | `D:\SkRepos\recircle-platform-front` |
| 3 | `recircle-platform` | 后端 | `D:\SkRepos\recircle-platform` |
| 4 | `recircle-workflow` | 工作流 | `D:\SkRepos\recircle-workflow` |
| 5 | `sekeuitest` | 自动化测试/文档 | `D:\SkRepos\sekeuitest` |

路径允许通过 `review.config.yaml` 或环境变量覆盖；报告中记录实际使用的路径。任一仓库不可访问，必须在报告中显式记录，不得静默跳过。

### 3.2 快照规则与远端新鲜度

**第一步：强制核验并刷新远端引用。** 不能只读本地已有的 `origin/test`；它可能是几天前的缓存。对每个仓按以下顺序执行，并写入 `run-manifest.json.repos[]`：

```bash
git -C <repo> rev-parse refs/remotes/origin/test        # 仅是 local_ref_before
git -C <repo> ls-remote origin refs/heads/test          # 远端观察值 A
git -C <repo> fetch origin refs/heads/test:refs/remotes/origin/test
git -C <repo> ls-remote origin refs/heads/test          # 远端观察值 B
git -C <repo> rev-parse refs/remotes/origin/test        # fetched_sha
```

必须满足：A 与 B 相同，且等于 `fetched_sha`。若 fetch 失败、远端不可达、A/B 不同，或 fetched SHA 与观察值不一致，停止该仓的审查并在报告写“快照无法确认”，不得用缓存引用下结论，也不得写“未命中需求提交”。如果两次观察跨越了新提交，重试一次；仍不一致则停止并记录时间点。

**第二步：为所有仓建立不可变只读快照。** 包括 sekeuitest 在内，都从核验后的远端 SHA 创建 detached worktree：

```bash
git -C <repo> worktree add --detach <temp-root>/<run-id>/repos/<repo> <fetched_sha>
git -C <worktree> rev-parse HEAD
git -C <worktree> status --porcelain
```

- `temp-root` 必须在 sekeuitest 仓库之外，例如 `D:\SkRepos\.review-worktrees`；不得放进 `docs/审查报告/`。
- 记录 `snapshot_sha`；它必须等于 `fetched_sha`，并按 §1.3 计算 `logical_input_sha`（`sekeuitest` 排除 `docs/审查报告/`）。禁止用开发者的当前分支或脏工作区当快照。
- 读取源需求、生成覆盖率、执行代码审查只读这个快照。报告发布用另一个独立的 `publish` worktree（见 §10.3），不复用开发者工作区。
- 审查结束删除只读 worktree；运行目录保留。若删除失败，记录路径，不删除任何用户工作区。

### 3.3 提交搜索

只在已核验的 `origin/test` 快照的提交图上搜索，不使用尚未合入待审基线的分支代码。

```bash
git -C <worktree> log --no-merges --extended-regexp \
  --grep='(^|[^0-9!#])#?4187([^0-9]|$)' \
  --oneline
```

规则：

- 需求号必须做数字边界匹配，避免 `14187`、`41870` 误命中。
- 排除 `!4187` 形式的 MR 编号；merge 提交不直接算业务命中，但要记录数量，并按 §3.5 检查是否含冲突解决内容。
- 提交信息中同时出现多个需求号时，逐个归一化，同一提交可归入多个需求。
- 自动命中但语义可疑的提交（如只在正文提到需求号、实际是无关修改）必须人工确认，不直接计入。
- **禁止把“最早需求提交的父提交..HEAD”的整段范围自动当作该需求的范围。** 区间中可能混入其他需求、重构或无关修复；该范围只能用于读取上下文、发现合并冲突，不能直接作为 UT 分母或全部文件清单。

### 3.4 未命中与疑似修复提交

| 场景 | 处理 |
| --- | --- |
| `test` 未命中需求提交 | @触发人，说明“未在已核验的 test 快照中找到该需求提交”，不生成空报告 |
| 命中但只有 merge 提交 | 说明业务提交不可见，检查是否 squash/合并方式特殊 |
| 疑似未带需求号的修复提交 | 在需求提交之后，列出候选 hash、作者、交集文件，@触发人确认 |
| TC 环境不可达 | @触发人，记录 TC 无法执行及影响的 AC |
| UT 环境自检失败 | @触发人，记录该仓 UT 不可执行；不得以旧报告补空 |

“疑似修复提交”的候选规则：

- 时间窗口：最早需求提交之后到快照 HEAD；
- 文件范围：与已确认需求提交累计变更文件有交集；
- 提交信息不含该需求号；
- 只能作为候选，不自动计入范围。触发人确认后才以 `inclusion_reason="confirmed_suspected_fix"` 加入 `change-set.json`，并重新计算受影响的 AC、覆盖率范围和 TC 影响。

不得声称能自动发现所有未带需求号的修复提交；无法判断时明确写“可能存在未识别提交”，并保留候选表。

### 3.5 需求变更集（唯一范围）

`change-set.json` 是代码审查、UT 范围、TC 影响映射、finding 根因和跨 run 比较共用的唯一范围。其结构至少包含：

```json
{
  "schema_version": "1.0",
  "requirements": ["4187", "4201"],
  "snapshot": {"run_id": "20261215-092100-71c6207", "repos": {"recircle-business-mobile": "a1b2c3d", "recircle-platform-front": "b2c3d4e", "recircle-platform": "c3d4e5f", "recircle-workflow": "d4e5f60", "sekeuitest": "71c6207"}},
  "commits": [
    {"sha": "abc1234", "source": "grep", "parent": "abc1233", "files": ["src/main/.../A.java"]},
    {"sha": "def5678", "source": "confirmed_suspected_fix", "parent": "abc1234", "files": ["..."]},
    {"sha": "fed9012", "source": "merge_conflict_resolution", "files": ["src/main/.../B.java"]}
  ],
  "files": [
    {"repo": "recircle-platform", "path": "src/main/.../A.java", "kind": "production_source",
     "status": "included", "inclusion_reason": "direct_requirement_commit", "commits": ["abc1234"],
     "reverted": false, "coverage_eligible": true}
  ],
  "excluded_unrelated": [{"repo": "recircle-platform", "path": "src/main/.../Other.java", "reason": "range_only"}],
  "range_context": {"from": "abc1233", "to": "71c6207", "used_as_scope": false}
}
```

示例中的短 SHA 与文件路径用于展示结构，不代表真实提交。

生成规则：

1. 直接范围来自按 §3.3 命中的非 merge 提交；merge 提交单独记录合并结果与父提交的差异，只把确属冲突解决且与需求相关的 hunk 加入候选，由 Nova 记录 `source="merge_conflict_resolution"`，必要时由 Atlas 核对。
2. 疑似修复提交只有经触发人确认后才能以 `source="confirmed_suspected_fix"` 加入；确认人和时间留在扫描日志。
3. 对每个纳入提交，取其相对父提交的变更文件/hunk；在最终快照中与需求前基线比较，已回滚的标 `reverted=true`，不进入覆盖率分母，但保留在历史清单。
4. 仅因处于“最早父提交..HEAD”区间而被扫到的其他文件，标 `status="excluded_unrelated"`、`reason="range_only"`；不得混入代码审查范围或 UT 分母。需要作为上下文查看时单独列“上下文文件”，不自动生成 finding。
5. 若同一文件同时有需求变更和其他变更，审查针对需求相关 hunk 及其调用上下文；`coverage_eligible` 只对纳入且仍存在的生产源码行/文件生效。不能用整文件覆盖率为未变更的行作证明。
6. 源码分类：后端 `**/src/main/java/**/*.java`；前端/移动端 `src/**/*.{js,jsx,ts,tsx,vue}`。测试、文档、图片、配置、生成代码保留在 `files[]` 供审查，但不计入生产覆盖率分母。
7. 重新扫描或新增预埋候选后必须生成新的 `change-set.json`；比较 `scope.input_hash`，不能手工改全局范围。`change-set.json` 的规范化 JSON 哈希写入 manifest。

本文的规范化 JSON 哈希统一为：对 JSON 对象按键名排序、分隔符使用 `,` 和 `:`（不加多余空白）、`ensure_ascii=false`、以 UTF-8 编码后计算 SHA-256，并写成 `sha256:<64 位小写十六进制>`。`change_set_hash` 对完整 `change-set.json` 计算；`scope.input_hash` 对 §1.3 列举的输入字段组成的对象计算；仓级 `logical_input_sha` 对 §1.3 定义的逻辑树条目数组计算。`baseline_id` 只对**冻结身份字段**计算：`schema_version`、`requirements`、`baseline_version`、`status`、每个 item 的 `{id, requirement, text, critical, category, origin, status, extracted_by, source_refs, confirmation, supersedes, superseded_by}`，以及每个 `coverage_gaps` 项的 `{gap_id, source_ref, reason, impact, critical, confirmed_by, confirmed_at, evidence_ref}`；不包含 `test_design`、`verification`、`coverage_gaps[].status` 和关闭字段。因此覆盖/验证状态的正常更新不会改变 `baseline_id`；身份、确认状态或缺口内容变化必须递增 `baseline_version` 并生成新的 `baseline_id`。另存原始报告的 `report_sha256`、证据的 `sha256` 按原文件字节计算，不带 `sha256:` 前缀。哈希算法与序列化规则必须由脚本实现并留档。

### 3.6 扫描矩阵

| 仓库 | 远端观察 A | 已抓取 SHA | 本地旧 ref（仅审计） | 业务提交数 | merge 提交数 | 命中提交 | 纳入文件 | 排除文件 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| recircle-business-mobile | … | … | … | … | … | … | … | … | … |
| recircle-platform-front | … | … | … | … | … | … | … | … | … |
| recircle-platform | … | … | … | … | … | … | … | … | … |
| recircle-workflow | … | … | … | … | … | … | … | … | … |
| sekeuitest | … | … | … | … | … | … | … | … | 不参与 UT |

未命中仓必须写 `0`，不得省略行。任何远端核验失败的仓写 `snapshot_unverified` 并阻断对应结论。

## 四、需求文档定位

### 4.1 目录结构

```text
docs/
├── 源需求/                         # 扁平、全库唯一，保留原始文件名
├── _meta/                          # 规范与模板，不参与评审
├── 审查报告/                       # 审查产物，不参与需求文档扫描
│   └── <端>/<模块>/<需求号组合>/<run-id>/
├── web_ai/
│   └── <模块>/<菜单>/
└── mobile_ai/
    └── <模块>/<菜单>/
```

规则：

- 需求文档严格三层：`<端>/<模块>/<菜单>/`。
- `docs/源需求/`、`docs/_meta/`、`docs/审查报告/` 是例外子树。
- `docs/审查报告/` 必须在文档扫描中显式排除，避免报告 MD 被当成判据文档。
- 端目录为 `web_ai` / `mobile_ai`；移动端不区分 H5。

### 4.2 命名与类型

| 文档类别 | 命名 | 示例 |
| --- | --- | --- |
| 源需求 | 保留原始文件名 | `GYHL-1.7.0-ZYF-需求说明书.docx` |
| 单需求文档 | `NNNN-<类型>.md` | `4187-阶段三-技术方案文档.md` |
| 多需求文档 | 按 `requirements` 升序全部编号，用 `-` 连接，段数必须等于数组长度，后接 `-<类型>.md` | `4187-4201-阶段四-测试用例文档.md`；`4184-4189-4190-阶段一-需求澄清文档.md` |

类型固定为：

1. `阶段一-需求澄清文档`
2. `阶段二-UI文档`
3. `阶段三-技术方案文档`
4. `阶段四-测试用例文档`
5. `阶段五-实现交付文档`
6. `阶段六-测试与修复报告`
7. `阶段七-质量审查与验收报告`

### 4.3 front-matter

```yaml
---
requirements: ["4187", "4201"]
source: ["docs/源需求/GYHL-1.7.0-ZYF-需求说明书.docx"]
module: "仓储管理"
menu: ["转运任务", "出库复核"]
owner: "文档负责人"
updated: "2026-12-14"
---
```

| 字段 | 必填 | 类型 | 说明 |
| --- | --- | --- | --- |
| `requirements` | 是 | `string[]` | 归属唯一依据；不带 `#`；必须校验为字符串，不接受数字类型 |
| `source` | 是 | `string[]` | 相对仓库根路径；无源写 `[]` |
| `module` | 否 | `string` | 模块名 |
| `menu` | 否 | `string[]` | 多菜单 |
| `owner` | 否 | `string` | 文档负责人；缺失时文档问题负责人标“待确认” |
| `updated` | 否 | `string` | 最后更新时间 |

只解析文件开头首个 YAML 块，不全文正则。文件名与 `requirements` 不一致时，以 `requirements` 为准。

### 4.4 检索与排除

1. 在 `test` 快照中递归查找 `docs/**/*.md`。
2. 排除 `docs/_meta/`、`docs/审查报告/`、`docs/源需求/`。
3. 解析 front-matter，选出 `requirements` 与目标需求号有交集的文档。
4. 排除 `requirements` 为空、缺失、`0000`/`0001` 占位符文档。
5. 非三层路径文档列“待人工复核”，不自动纳入。
6. 缺少 front-matter 或 `requirements` 的文档列“orphan 文档”，写入报告，不静默忽略。
7. 命中的真实判据文档为 0 时，`docs-index.json` 记录“无判据文档”，报告结论标“无法判定”；代码层可以继续，但不得把“代码规范通过”当成“需求通过”。

### 4.5 多文档冲突

- 同一需求、同一类型存在多份文档时，不自动挑一份；全部列出并标记“重复文档”。
- 多份文档内容矛盾时，生成 P1 文档问题，指定 owner 确认。
- 报告判据使用“全部命中文档的并集”，但每条结论必须注明引用的是哪一份。

### 4.6 源需求读取

- 按命中文档的 `source` 读取 `docs/源需求/` 下文件。
- docx 必须提取正文、表格、标题层级；PDF 必须提取文本，扫描件使用 OCR。
- 每条文档问题尽量带页码/章节/原文引用。
- 源需求文件缺失或无法解析时，记录警告；关键验收点无法确认时，报告结论标“无法判定”，不以猜测补齐。
- 若关键结论只出现在批注/修订中，标记“可能遗漏”，并提示文档 owner 把结论写入正文；不要声称所有批注都无法提取，按实际解析器能力记录。

### 4.7 TC 文档与用例归属

- TC 文档即 `阶段四-测试用例文档`。
- 多需求共用 TC 文档时，每条用例必须带需求归属，例如：

```yaml
### TC-001 查询条件完整性
requirements: ["4187"]
priority: P0
```

- 触发 4187 时，只执行 `requirements` 包含 4187 的用例；没有归属标注的用例标“无法判定归属”，不执行。
- 多个 TC 文档都命中时，全部纳入；重复用例 ID 标 P1 文档问题。
- 阶段四文档模板未内建用例级 `requirements` 字段时，文档 owner 必须在多需求阶段四文档中按上面的 YAML 形式补齐；Agent 不得猜测归属、按章节标题推断或把无归属用例算进覆盖率。

---

### 4.8 验收点基线（AC baseline）

AC 基线不是报告里的临时表格，而是本次审查独立、冻结、可追溯的输入。Nova 从**源需求、阶段一需求澄清和已批准的需求变更**中提取候选，再由独立角色（关键 AC 还必须由真人）确认后才算基线。阶段文档细化可以吸收为 AC 的来源或验收口径，但必须保留来源与确认记录；不得用 AI 自己写的预期结果反向当需求。

`acceptance-points.json` 至少包含：

（哈希值以全零占位，避免把示意数据误当真实基线。）

```json
{
  "schema_version": "1.0",
  "run_id": "20261215-092100-71c6207",
  "requirements": ["4187"],
  "baseline_version": 1,
  "baseline_id": "sha256:0000000000000000000000000000000000000000000000000000000000000000",
  "status": "confirmed",
  "items": [
    {
      "id": "AC-4187-001",
      "requirement": "4187",
      "text": "复核通过后，出库单状态变为待出库，并记录复核人与时间",
      "critical": true,
      "category": "functional",
      "origin": "source",
      "status": "active",
      "extracted_by": "Nova",
      "source_refs": [
        {"path": "docs/源需求/GYHL-1.7.0-ZYF-需求说明书.docx", "locator": "第3.2节", "excerpt_sha256": "0000000000000000000000000000000000000000000000000000000000000000"}
      ],
      "confirmation": {"status": "confirmed", "by_kind": "human", "by": "王敏（需求负责人）", "confirmed_at": "2026-12-15T09:30:00+08:00", "evidence_ref": "logs/ac-confirmation.json#/0"},
      "test_design": {"status": "covered", "tc_ids": ["TC-001"]},
      "verification": {"status": "unverified", "tc_ids": [], "finding_ids": []},
      "supersedes": null,
      "superseded_by": null
    }
  ]
}
```

规则：

- AC ID 使用 `AC-<需求号>-<三位序号>`；同一需求内从 `001` 递增，永不复用。只改措辞、不改变验收含义时保留 ID；范围或期望结果改变时新建 ID，以 `supersedes`/`superseded_by` 关联，旧 AC 标 `superseded`，不得悄悄改同一 ID 的语义。
- 每条 AC 必须有原文引用或已批准变更引用。`source_refs` 写文档相对路径、章节/页码/行定位和脱敏摘录哈希；不能只写“来自需求”。每条 AC 记录一个主需求，跨需求的共同 AC 通过关联数组引用，不复制成多个不同验收点。
- `critical` 由 Nova 初判：涉及核心流程、能否验收、权限/安全、数据完整性、资金/库存等不可逆影响时为关键 AC；Atlas 核对技术可验证性，Bram 独立对照需求检查遗漏和过度拆分。关键 AC 必须由具名的需求 owner 或测试 owner（真人）确认；非关键 AC 至少由一名非提取者独立复核。每条 AC 的提取者写入 `extracted_by`（执行提取的 Agent 角色名；本流程由 Nova 负责提取）；非关键 AC 的 `confirmation.by` 不得等于 `extracted_by`，Agent 复核时须用标准角色名，真人确认须写具名账号或姓名。确认缺席的 AC 不得标 `confirmed`。
- 完整性检查不是只数条目：至少把源需求和阶段一中的每个需求条目/流程步骤映射到 AC，或在 `coverage-gaps[]` 中记录 `gap_id`、`source_ref`、`reason`、`impact`、`critical`、`confirmed_by`、`confirmed_at`、`evidence_ref`、`status`。缺口也必须有具名确认人和证据；关闭缺口还须有 `closed_at`、`closure_evidence_ref`。不得让“未拆出 AC”变成“无需覆盖”。
- `baseline.status` 只能取 `confirmed`（所有关键 AC 有真人确认，所有条目经独立复核，且不存在开放的关键缺口）、`pending_confirmation`（有待确认/未复核项或开放的关键缺口）、`failed`（无法读取源需求、无法形成可用 AC 或关键范围存在空白）。出现任一未确认关键 AC、开放且 `critical=true` 的缺口、无法读取源需求或无法形成 AC 时，最终结论不得为“通过”或“有条件通过”，只能是“无法判定”（若已有确认 P0/关键 AC 失败则“不通过”）。
- 若没有任何关键 AC，说明关键性分类或拆分未完成，基线不得标 `confirmed`；必须补拆并经复核，否则按 `failed` 处理。
- 基线在代码、UT、TC 审查开始前冻结，并写入 `baseline_id`（计算字段见 §3.5）。冻结后对 AC 文本、关键性、来源、确认状态、条目状态或缺口内容的任何变更都必须递增 `baseline_version` 并保留上一版基线，确认状态从 `pending` 变成 `confirmed` 也不例外；不得改写旧基线后让相关层继续使用新内容。只允许在同一版本内更新 `test_design`、`verification` 和 `coverage_gaps[].status`。若 `baseline_id` 在代码/UT/TC 开始后发生变化，与旧基线绑定的覆盖和 TC 结果不得用于新版本的关键结论，必须重做受影响部分或按 §9.2 判 `无法判定`。`test_design.status` 至少区分 `covered` / `partial` / `missing` / `not_checked`；`verification.status` 区分 `passed` / `failed` / `partial` / `unverified` / `not_applicable`。没有执行证据时不得把 `test_design=covered` 当作已通过。

## 五、文档质量审查

### 5.1 检查范围

检查原始需求和阶段一至阶段四文档。阶段五至阶段七不纳入质量检查；阶段六、阶段七可作为补充证据，与本次实测冲突时以本次实测为准。

### 5.2 证据等级

| 等级 | 依据 | 用法 |
| --- | --- | --- |
| E1 | 源需求原文（页码/章节/引用），或带批准记录的 AC 基线/需求变更 | 可直接判缺陷或确认需求口径 |
| E2 | 阶段文档交叉引用、已确认 AC 基线 | 可判矛盾/遗漏 |
| E3 | 项目规范、设计系统、接口约定 | 可判规范违背 |
| E4 | AI 对产品/业务的经验判断 | 只作“改进建议”，不计确认缺陷 |

每条问题必须写清证据等级。E4 建议单独成表，不进入缺陷统计。源需求与阶段文档不同，但有 owner/日期/变更内容的批准记录（在文档正文、评审批注或基线 `confirmation` 中可定位）时，视为“已批准澄清”，不能按“源需求永远压过阶段文档”判为矛盾；无批准记录的偏离才按 E1 判矛盾，并让 owner 选择改文档或补批准记录。

### 5.3 严重级别与状态

| 级别 | 文档问题示例 |
| --- | --- |
| P0 | 源需求核心范围缺失、关键验收点互相矛盾、无法据此实现/验收 |
| P1 | 阶段文档关键流程矛盾、重要异常态缺失、接口/数据口径冲突 |
| P2 | 边界条件含糊、非功能要求缺失、文案/交互不一致 |
| P3 | 表述、格式、示例、链接等不影响验收的问题 |

| 状态 | 含义 |
| --- | --- |
| `confirmed` | 有 E1/E2/E3 证据，可直接确认 |
| `needs_confirmation` | 需求本身有歧义，需 owner 拍板 |
| `not_verified` | 文档缺失/无法解析，暂不能判断 |

### 5.4 检查维度

- 范围：原始需求要点是否完整进入阶段一。
- 一致性：阶段文档之间、阶段文档与源需求之间是否矛盾。
- 可测试性：验收点是否可量化、可复现、有明确预期。
- 异常态：空数据、失败、超时、重复提交、权限不足、并发冲突。
- 权限与数据：角色矩阵、数据范围、越权、审计。
- 非功能：性能、兼容性、可访问性、国际化、迁移与回滚。
- UI/交互：信息架构、状态流转、文案、加载/空态/错误态。
- 测试设计：正向、反向、边界、权限、数据准备与清理。

### 5.5 输出表

| Finding ID | 需求号 | 负责人 | 阶段 | 类型 | 严重级别 | 证据等级 | 证据状态 | 复核状态 | 置信度 | 问题描述 | 判断依据 | 建议方案 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `F-9a1b2c3d4e5f` | 4187 | 待确认 | 阶段三-技术方案 | 矛盾冲突 | P1 | E1 | confirmed | pending | high | … | 源需求第 3.2 节… | … |

该表是可读视图，存盘时仍写入符合 §1.4 的 finding：`F-…` 是稳定 ID，不以序号代替；`证据状态` 对应 `verification.status`；`复核状态` 对应 `review.status`（P0/P1 未复核显示 `pending/待复核`，非 P0/P1 且未复核显示“不适用”）；`证据等级` 是文档质量审查的 E1–E4，其他层显示“—”。严重级别在表格中显示复核后的 `effective_severity`，原始级别、复核改级和理由保留在 finding 中。

阶段枚举：`原始需求`、`阶段一-需求澄清`、`阶段二-UI`、`阶段三-技术方案`、`阶段四-测试用例`、`跨阶段`。

类型枚举：`矛盾冲突`、`需求遗漏`、`理解偏差`、`范围溢出`、`表述歧义`、`依据缺失`。

无问题时写“无”，不得留空。

### 5.6 与后续环节的关系

- 文档质量审查不阻塞代码、UT、TC 的执行。
- 但源需求或关键判据缺失时，相关层结论标“无法判定”，不能默认通过。
- 文档问题不得直接改写为代码缺陷；代码审查以代码和阶段文档为判据，同时标注判据是否可靠。

---

## 六、四层审查与测试质量审查

### 6.1 代码层（Atlas）

执行方式：

```bash
cd <worktree>
ocr review --audience agent --analysis --format json \
  --background "<需求摘要、验收点、阶段三约束>" \
  --output <run-dir>/logs/ocr.json
```

- 逐提交审查：`--commit <hash>`。
- 集成审查：可用 `--from <最早纳入提交的父提交> --to <snapshot_sha>` 取得上下文，但 OCR 输出必须再按 `change-set.json` 的纳入文件/相关 hunk 过滤；区间内被排除的文件只能作为理解上下文的证据，不能自动计为需求变更、UT 分母或需求缺陷。属于需求变更的调用方/依赖文件要显式写入 `change-set.files` 的 `inclusion_reason="dependency"`，否则只能标为上下文线索。
- 记录 OCR 版本、模型、覆盖文件、失败/跳过文件。
- OCR 的每条结论必须由 Atlas 对照代码复核，区分 `confirmed` 与 `needs_confirmation`。

检查清单：

- 正确性：主流程、分支、空值、边界、异常、默认值。
- 数据：类型、精度、时区、编码、空字符串、重复数据。
- 并发与事务：幂等、重复提交、锁、事务边界、失败回滚。
- 安全：鉴权、越权、注入、XSS/CSRF、文件上传、敏感数据、日志脱敏。
- 性能：N+1、循环查询、大列表、分页、索引、缓存失效。
- 可维护性：命名、重复代码、死代码、异常吞掉、魔法值。
- 测试：新增/修改逻辑是否有对应测试，断言是否有效。

### 6.2 链路层（Atlas）

追踪 **页面/组件 → API → Controller → Service → Mapper/SQL → 表/外部服务**。

检查清单：

- 接口路径、方法、请求/响应字段与阶段三一致。
- 参数校验、必填、长度、枚举、格式、越界。
- 权限：接口鉴权、数据范围、按钮/字段权限、租户隔离。
- 事务：多表写入、失败回滚、补偿、幂等。
- 错误码与前端提示一致；超时、重试、降级有定义。
- 分页、排序、导出、大批量数据的边界。
- 时间、金额、数量、单位、精度、时区。
- 文件上传/下载的大小、类型、存储、权限。
- 日志、审计、监控是否覆盖关键失败路径。
- 回滚路径是否真的可执行。

### 6.3 模块交互层（Bram）

检查清单：

- 需求间、模块间的接口/事件/数据契约是否变化。
- 调用方是否全部识别；是否有跨仓版本依赖。
- 历史数据：新旧并存、迁移脚本、默认值、脏数据。
- 功能开关、灰度、回滚策略。
- 缓存、消息、定时任务、工作流的兼容性。
- 关联模块的回归影响面。
- 跨端（Web/APP/小程序）行为是否一致。
- 数据删除/归档/恢复是否影响其他模块。

### 6.4 产品维度层（Iris）

检查清单：

- 信息架构、导航、入口、返回路径。
- 列表/表单/详情/弹窗的交互一致性。
- 加载、空态、错误、无权限、超时、重试。
- 文案：按钮、提示、确认、错误信息是否明确。
- 权限：不同角色看到的入口、按钮、字段是否一致。
- 响应式与多端适配；关键页面在目标分辨率下可用。
- 可访问性：对比度、键盘操作、焦点、屏幕阅读器可读文本。
- 国际化：文案是否硬编码、日期/金额/单位格式。
- 视觉一致性：颜色、间距、字号、组件使用是否符合设计系统。
- 破坏性操作是否有二次确认和可恢复路径。

### 6.5 测试质量审查（Nova 主责；Atlas / Bram 复核）

TC 不只要“能跑”，还要“值得跑”。检查：

- 每个验收点引用冻结的 `acceptance-points.json` 中的 `AC-<需求号>-<三位序号>`，至少映射一条设计用例；AC 的遗漏或过度拆分先记回基线问题，不由测试质量角色自行补造验收点。
- 测试设计覆盖与执行结果分开：`test_design=covered` 不等于 `verification=passed`；至少一项执行证据（或明确无法执行原因）才能更新验证状态。
- 正向、反向、边界、权限、异常、并发/重复提交。
- 前置条件独立、可复现；测试数据可准备、可清理。
- 步骤明确，不依赖执行者记忆。
- 预期结果可观察、可量化，不是“显示正常”。
- 断言覆盖关键字段，不只断言“页面打开”。
- 用例之间尽量独立，不靠顺序传递状态。
- 用例 ID、需求号、优先级、类型完整。
- 不把实现细节写死到断言里，避免重构即失败。
- 失败时能定位到页面/接口/数据哪一层。
- 缺少 TC 文档、用例级需求归属或 AC 基线未确认时，标 `not_checked` 或 `unverified`，不得以“设计上应该覆盖”写已覆盖。

### 6.6 统一要求

- 每层必须同时输出可读的“检查范围 + 已检查项 + 未检查项 + findings”和机器可读的 `review-coverage.json`；每个检查项对应 `checks[]` 中的一个对象，至少包含 `check_id`、`layer`、`owner`、`required`、`status`、`evidence_refs`、`finding_ids`、`skip_reason`（schema 见附录 D.4）。
- `status` 只能是 `passed`（查过且通过，带证据）、`failed`（查过并关联 finding）、`not_applicable`（不适用，必须有原因）、`not_checked`（没查/工具失败/缺输入，必须写影响）。不得用空的 `findings: []` 代替 `passed`。
- 每条 finding 必须有证据；没有证据的写 `needs_confirmation`。
- 不允许用“整体看起来没问题”代替检查结论。
- OCR 失败或跳过、清单项未查、测试环境不可达，必须进入 `review-coverage.json.tool_runs`/`not_checked`，并由决策规则处理；不因工具失败改写成“无问题”。

---

## 七、UT 覆盖率

### 7.1 范围与唯一口径

只审查三个业务仓。覆盖率的分母来自同一份 `change-set.json`；不能用“需求最早父提交..HEAD”的整个区间、全仓、上一次报告或手工挑选文件替代。

| 仓库 | 框架与原始报告 | 官方口径 |
| --- | --- | --- |
| `recircle-platform` | Maven + JUnit + JaCoCo；`{test_module}/target/site/jacoco/jacoco.xml` | `changed-production-lines`：纳入变更集且在快照仍存在的生产源码行 |
| `recircle-platform-front` | Vitest + `@vitest/coverage-v8`；`coverage/coverage-final.json` | `changed-files-full`：`change-set` 纳入的整个生产源码文件 |
| `recircle-business-mobile` | Vitest + `@vitest/coverage-v8`；`coverage/coverage-final.json` | `changed-files-full`：`change-set` 纳入的整个生产源码文件 |

`sekeuitest`、`recircle-workflow` 不参与 UT 覆盖率。

后端仓库的质量契约仅输出行覆盖率、没有分支覆盖率；前端/移动端因 `coverage.all: true` 会把传入文件的全部行计入，可能被旧代码的高覆盖稀释新变更。两种口径都保留真实含义并在表格标题显示，不跨仓合成一个百分比，也不用整文件覆盖率证明未改行已测。本表列出的模式是各仓的唯一官方口径，`coverage-summary.json` 必须记录所用模式；任何 run 不得改用其他口径或重算旧报告。

### 7.2 后端：生成测试，再按变更集收敛

由仓库质量脚本执行测试并生成原始 JaCoCo 报告；它用于测试执行和范围诊断，不把它的区间结果直接当官方值：

```bash
cd <recircle-platform-worktree>
python scripts/quality-test evidence --target-ref <最早纳入提交的父提交>
```

- 脚本读取 `.quality/unit-test.yaml`，内部使用 JaCoCo 0.8.12；需要共享工具包时设置 `SK_QUALITY_TOOLKIT_ROOT`。
- 该脚本按 `merge-base(target, HEAD)..HEAD` 计算“变更行”，该区间可能包含未纳入的需求/重构。所以 `platform-summary.json` 的百分比只标为 `range_context`，不能直接作为需求覆盖率结论或阈值依据。
- **官方 `changed-production-lines`**：从快照最终树和 `change-set.files[]` 的 `coverage_eligible` 得到候选行（可用 `git blame --line-porcelain <snapshot_sha> -- <path>`，只保留引入提交在本次纳入提交集合内的生产源码行，并排除空行），再与本次 JaCoCo XML 中对应文件的 `<line nr>` 指令命中（`ci > 0`）求交，计算 `已覆盖纳入行 / 可覆盖纳入行`。后处理脚本、输入哈希、输出文件必须留档为 `coverage/platform-scope-filter.json`（或等价文件并在 summary 引用）。
- 若无法可靠得到行级范围过滤，则本仓覆盖率状态写 `not_checked` 并说明“口径无法确认”，不得再用区间百分比填 0 或 100；涉及关键 AC 的 UT 证据仍按未验证处理。若可覆盖纳入行为 0，标 `NO_COVERABLE_LINES`，不算 0%。

### 7.3 前端 / 移动端

```bash
cd <front-worktree>
$env:QUALITY_CHANGED_SOURCE_FILES = "<change-set 中该仓 included 的生产源码文件，换行或逗号按仓库约定>"
pnpm test:unit --run <test_files> --coverage
```

- 传入文件必须严格来自 `change-set.files[]`，过滤掉文档、图片、测试、生成代码和 `excluded_unrelated`。没有测试文件时，明确记录“无对应用例”，不得用全量测试冒充需求覆盖。
- 官方值是这些文件的整文件行/分支覆盖率（仓库有 branch 输出时报告），标题必须写 `整文件口径`；不得把它写成“变更行覆盖率”。
- 覆盖率报告的 `coverage-final.json` 必须来自本次测试命令且生成时间晚于命令开始；旧文件不得沿用。

### 7.4 采集校验与 `coverage-summary.json`

`coverage/coverage-summary.json` 的顶层为 `{schema_version, run_id, change_set_hash, items[]}`，每个仓库在 `items[]` 占一项。每个有生产源码变更的仓都必须有一项汇总；无生产变更的仓写 `status=NO_SOURCE_CHANGES` 和 `mode=none`，不能省略。以下 `items[]` 的一项示例：

（哈希值以全零占位。）

```json
{
  "repo": "recircle-platform-front",
  "mode": "changed-files-full",
  "status": "measured",
  "change_set_hash": "sha256:0000000000000000000000000000000000000000000000000000000000000000",
  "tests": {"executed": 42, "failed": 0, "command_exit": 0},
  "line": {"covered": 120, "total": 180, "pct": 66.7, "status": "yellow"},
  "branch": {"covered": null, "total": null, "pct": null, "status": "not_available"},
  "raw_report": "coverage/front-coverage-final.json",
  "report_sha256": "...",
  "generated_at": "2026-12-15T09:40:00+08:00",
  "partial": false,
  "limitations": ["整文件口径"],
  "tool_range_context": null
}
```

- 必填 `repo`、`mode`、`change_set_hash`、`tests`（执行数/失败数/退出码）、`line`、`branch`、`raw_report`、`report_sha256`、`generated_at`、`partial`、`limitations`。后端还要有 `tool_range_context` 和 `scope_filter_ref`，并核对 `change_set_hash` 一致。
- `line`/`branch` 的 `pct` 没有可用分母时用 `null`，状态为 `not_available`，不得写 0%。`line` 和 `branch` 分别展示，不把 branch 缺失当 100%。
- 默认信号阈值只按仓库、按指标分别应用：行覆盖率 ≥80% 绿，60–79% 黄，<60% 红；仓库有自身基线时用自身基线并记录依据。分支覆盖率若可用，用同一阈值另列，不与行合并。无数据标 `not_available` 或 `NO_COVERABLE_LINES`。
- 汇总的 `status` 取 `measured`、`PARTIAL`（插桩不完整/部分文件无法采集）、`not_checked`（环境失败、范围无法确认或没有可用报告）、`NO_COVERABLE_LINES`、`NO_SOURCE_CHANGES`。`PARTIAL` 要列受影响类/文件和对关键 AC 的影响。
- 覆盖率是风险信号，不单独决定放行；但关键变更无测试、范围无法确认或报告无效时，相关 AC 只能是 `unverified`，不能写成通过。

### 7.5 部分插桩与无数据

- JaCoCo 出现 `MethodTooLargeException`、类未插桩、报告缺失时，标 `PARTIAL`，列出受影响类和纳入分母中的缺口。
- 不得把未插桩类的缺失行当作“已覆盖”，也不得手工补计或用旧报告补齐。
- 命令失败但生成了旧报告时，检查报告时间/哈希是否属于本次命令；不匹配就标 `not_checked`，不能采信旧文件。
- 必须记录实际命令、退出码、报告生成时间、报告路径和报告哈希。

### 7.6 覆盖率表

| 仓库 | 口径 | 范围锚点 | 行覆盖率 | 分支覆盖率 | 状态 | 限制/说明 |
| --- | --- | --- | --- | --- | --- | --- |
| recircle-platform | changed-production-lines（纳入变更行） | change-set hash | … | N/A（后端质量契约无分支数据） | 绿/黄/红/PARTIAL/NOT_CHECKED | … |
| recircle-platform-front | changed-files-full（整文件） | change-set hash | … | 可用则列，否则 N/A | … | 含未改旧代码，不可视为变更行 |
| recircle-business-mobile | changed-files-full（整文件） | change-set hash | … | 可用则列，否则 N/A | … | 同上 |

主报告必须同时显示口径与锚点；看者不能只看到“覆盖率 85%”而不知道统计的是哪些行/文件。按仓分别呈现，不跨仓聚合。

## 八、TC 执行

### 8.1 文档信息

```text
文档类型：阶段四-测试用例文档
文档路径：docs/<端>/<模块>/<菜单>/<需求号组合>-阶段四-测试用例文档.md
归属依据：文档 front-matter requirements + 每条用例级 requirements
本次 AC 基线：acceptance-points.json 的 baseline_id
```

多需求文档中没有用例级 `requirements` 的用例不计入目标需求，状态写 `not_run`，原因“无法判定归属”；不得按正文猜测。

### 8.2 覆盖矩阵

矩阵引用本次冻结的 `acceptance-points.json`，不临时造 AC：

| AC ID | 关键 | 验收点摘要 | 设计用例 TC ID | 设计覆盖 | 执行用例 | 执行状态 | 验证结论 | 证据 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| AC-4187-001 | 是 | … | TC-001 | covered | TC-001 | passed | passed | tc-results.json#/0 |

- `test_design` 与 `verification` 的枚举和语义以 §4.8 为唯一权威定义。
- 每个 **关键 AC** 至少要有一条已设计且在有效环境执行通过的 TC；缺设计、执行失败、无法执行或环境不匹配分别是 `unverified`/`failed`，不能汇总成“通过了 90% 的用例所以可放行”。
- 未覆盖项显式列出，不设“流程阻塞”，但由 §9.2 的决策规则处理并进入报告；AC 基线缺失时矩阵写 `not_checked`，而不是一张空表。
- 一个 TC 覆盖多个 AC 时全部列出；只有断言实际验证了某 AC 的预期，才能映射，不得按用例标题硬配。

### 8.3 执行环境与版本绑定

执行前必须把以下信息写入 `run-manifest.json` 并在 `tc/env-check.json` 留原始证据：

- TC 环境 base URL、采集时间；
- **每个运行时组件**的 `deployments[]`：组件名、repo、实际部署 commit/构建号、构建产物哈希或可验证的 attestation、获取方式、证据引用、`observed_at`、`matches_snapshot`；
- 测试数据版本（数据集/造数脚本/清理脚本标识）、角色、租户、是否允许写操作；
- 测试账号使用 `account_refs`（别名 + 角色 + 租户），不写密码、token、完整账号；
- 浏览器与 ego-browser 版本。

核验规则：

- TC 结果只有在**实际部署版本等于对应仓的 `snapshot_sha`，或可证明构建产物来自该快照**时才可能标 `passed`。一个 `tc_build_sha` 不能代表多组件；每个受影响组件单列。
- 实际版本无法确认，或与快照不同：受影响 AC 的 TC 状态 `invalidated`（不能写通过）；只有与被测流程无关且已说明理由的组件可以不影响该 AC。不得凭“页面能打开”推定后端版本正确。
- 写操作必须使用隔离测试租户，记录准备/清理结果；清理失败写入未解决风险，不丢失。

### 8.4 执行与复用规则

- 首次生成逐条执行目标用例；调用 `ego-browser` 前先运行 `ego-browser skill`，按当前版本用法执行。
- 复用旧 TC 结果必须同时满足：`change_set_hash`、AC `baseline_id`、所有相关组件实际部署 `actual_commit`、TC 文档哈希、测试数据版本、浏览器/ego-browser 版本都未变，且旧 run 有本用例的成功证据。任一变化，至少重跑受影响 P0/P1 用例；影响面无法判断时全量重跑。
- “旧报告”不得覆盖当前状态：每条结果写 `result_source`（`this_run` / `reused`）与 `source_run_id`；被环境变化影响的结果标 `invalidated` 并重跑。
- 默认只读；新增、删除、提交、审批、发布等写操作只允许在隔离租户中，并记录清理结果。
- 断言必须基于可观察数据：页面文本、字段值、接口响应、列表行数、状态变化；不能只凭“看起来正常”。
- 失败重试只允许一次，且只针对网络/超时等基础设施问题；断言失败不得重试掩盖。每次重试都保留原失败记录。
- 采集时立即脱敏真实账号、姓名、手机号、地址、token、Cookie、Authorization、带签名的 URL、数据库敏感字段；凭据永不进入截图、页面文本、日志或证据 JSON。脱敏方式与 `redacted=true` 写入证据元数据。

### 8.5 状态与证据

| 状态 | 含义 |
| --- | --- |
| ✅ `passed` | 在有效环境实测结果与判据一致，有证据 |
| ❌ `failed` | 在有效环境实测与判据不一致，附截图/文本/接口证据 |
| ⛔ `blocked` | 环境、登录、数据、步骤不可执行，写具体原因 |
| ⚪ `not_run` | 未归属、被跳过或不在本次范围 |
| 🟠 `invalidated` | 有结果但部署版本/数据/环境不匹配，不能用于放行结论 |

失败项证据至少包含：用例 ID、步骤、预期、实际、脱敏截图或页面关键文本、时间、每个验证到的时间点、对应组件的实际部署版本、证据文件哈希。无法附截图时给出可复核的页面文本/接口请求 ID 和读取时间。

### 8.6 结果表

| # | 用例 ID | AC ID | 优先级 | 类型 | 前置条件 | 步骤 | 预期 | 状态 | 实测/缺陷号 | 结果来源 | 实际部署版本 | 备注 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | TC-001 | AC-4187-001 | P0 | 功能 | … | … | … | ✅ | … | this_run | platform=… | … |

完整步骤与脱敏证据放运行目录；主报告展示摘要、关键失败项、无法执行项和未覆盖 AC。同一失败根因由 finding 记录，TC 结果只引用 finding ID，不重复计数。

## 九、报告

### 9.1 章节顺序

主报告按读者的决策顺序排，不按数据产生顺序排：

1. **第一屏：决策摘要**——AI 审查结论、是否存在阻断项、放行条件、需要真人决定的事项、最大未知项、覆盖范围。标题写“审查结论（AI 建议）”，不冒充真人批准。
2. **关键风险**（Top 3–5，规则见 §9.5）和 **需求追踪矩阵**：AC → 来源 → 代码/接口 → 设计用例 → 执行结果 → UT → 验证状态 → 证据。
3. **关键发现**：按有效严重度和稳定 ID 排序；每条展示证据状态、复核状态、负责人、期限/验收条件（若为放行条件）。
4. **分维度详情**：文档质量、代码、链路、模块、产品、测试质量、UT、TC。
5. **与上一次审查的回归对比**：新增、已修复、仍存在、回归、本轮未重新评估；以稳定指纹匹配，不以标题或序号匹配。
6. **范围、版本与限制**：远端观察与快照 SHA、实际部署版本、未覆盖项、未验证原因。
7. **执行偏差**：抓取失败、工具失败、文档缺失、环境旧版本、疑似未带需求号提交。
8. **附录**：命令、脱敏日志、截图、完整用例表、原始 JSON 链接。

### 9.2 结论判定（按顺序取第一个满足项）

结论只能是 `通过`、`有条件通过`、`不通过`、`无法判定`。这里的结论是 AI 对“是否具备放行条件”的建议，不是真人审批记录。决策从 `review-coverage.json`、独立复核后的 finding 和 AC 基线自动计算，`report-model.json.decision` 必须同时写入命中规则和输入摘要。

| 顺序 | 结论 | 条件 |
| --- | --- | --- |
| 1 | `不通过` | 存在仍有效、证据已确认且复核完成的 P0（`lifecycle.state` 为 `active` 或 `accepted_risk`、`verification.status=confirmed`、`review.status` 为 `approved` 或 `severity_changed` 且 `effective_severity=P0`；两种终态都用 `review.final_severity`），或任一关键 AC 的 `verification.status=failed`（确认核心验收点未实现/不满足）。 |
| 2 | `无法判定` | 不满足 1，且出现任一：仍有效（`active` 或 `accepted_risk`）的 P0/P1 缺少独立复核或 `review.status=pending`；仍有效且已有终态复核的 P0/P1，其 `verification.status` 不是 `confirmed`（`needs_confirmation` 或 `not_verified`）；AC 基线不是 `confirmed`（包括存在开放的关键 `coverage_gaps`）；任一关键 AC 未处于已验证通过（`unverified`/`partial`/`not_checked`/`not_applicable`）；§6.6 最低必查项中某项为 `not_checked`，且它可能影响关键结论；TC 环境版本无法确认或不匹配导致关键 AC 没有有效执行结果；R3 所需放行条件缺 `owner`、`due_at` 或可判定的 `exit_criteria`。 |
| 3 | `有条件通过` | 不满足 1–2，且存在仍有效、证据已确认且已完成复核的 P1，或存在非关键 AC/非关键检查的缺口需要闭环（包括 `required=true` 的检查为 `failed`，且未触发 R1/R2）；并且每个放行条件都有 `condition_id`、关联 finding/AC、`owner`、`due_at`、可判定的 `exit_criteria`。不得用“后续跟进”当验收条件。 |
| 4 | `通过` | 不满足 1–3；所有关键 AC 已验证通过；没有仍有效的 P0/P1；所有 `required=true` 的检查为 `passed` 或带充分理由的 `not_applicable`；没有未闭环的放行条件。 |

`report-model.json.decision.rule_id` 与上述四行一一对应：`R1_BLOCKING`、`R2_UNDETERMINED`、`R3_CONDITIONAL`、`R4_PASS`；同时记录 `decision.rationale`、`blocking`、`conditions`、`human_decisions`、`max_unknowns`。schema 见附录 D.6。

补充规则：

- **“仍有效”固定指 `lifecycle.state` 为 `active` 或 `accepted_risk`**；`accepted_risk` 表示真人接受风险，不等于修复完成，也不等于可以判“通过”。生命周期各状态（含 `resolved`、`dismissed`）的成立条件以 §1.4 为唯一权威定义；复核为 `pending` 的 P0/P1 不能靠改生命周期字段绕过门禁。
- 只有终态复核（`approved` 或 `severity_changed`）的 finding 进入本表第 1–3 项的判定，`rejected` 不计入；`effective_severity` 的计算、复核者不得出现在 `source_roles` 中等独立复核规则以 §1.4 为唯一权威定义。
- `无法判定` 不是“有条件通过”的同义词。只要复核未完成、关键 AC 未验证或必查项没做，就不能写成有条件通过；这样未复核的 P0/P1 不会靠“待确认”绕过门禁。
- `有条件通过` 不豁免任何缺项：所有条件必须完整；缺 owner、期限或验收标准时按“无法判定”处理并写“条件未闭合”。`P1` 是放行条件，`P2`/`P3` 才是建议修复；任何报告、模板或示例不得把 P1 展示为建议修复。
- 风险接受只能由真人作出，`risk_acceptance` 字段与 `accepted_risk` 的成立条件见 §1.4；AI 不得设置该状态，不得改写 `human_decision`。人工接受风险不自动把 AI 建议改成“通过”：已确认的 `accepted_risk` P0 仍命中 R1，已确认的 `accepted_risk` P1 仍命中 R3，报告仍显示原始风险和建议。P0/P1 缺少终态复核或证据未 `confirmed` 时仍先命中 R2。
- 最低必查集至少覆盖：`AC-BASELINE`、`DOC-SOURCE`（判据与源需求读取）、`CODE-CHANGE-SET`（变更集内代码）、`CHAIN-CRITICAL`（关键链路）、`SECURITY-CHANGED`（变更涉及的权限/安全面）、`TEST-DESIGN`、`TC-CRITICAL`、`UT-COLLECT`（有生产源码变更的仓）和 `P0P1-REVIEW`。某仓确实无生产源码、无关安全面等可 `not_applicable`，但必须有依据；OCR 失败而 Atlas 手工完成了等价检查时，记录两项并解释，不得直接写成 `passed`。
- 每个放行条件写入 `report-model.json.decision.conditions[]`，字段至少包含 `condition_id`、`finding_ids`/`ac_ids`、`owner`、`due_at`、`exit_criteria`、`state`（`open`/`met`/`waived`；`waived` 只能由真人设置并带 `waived_by`、`waiver_rationale`）。需要人拍板的事项写入 `decision.human_decisions[]`：问题、选项、建议、影响的结论、谁决定、期限。结论为 `不通过`/`无法判定` 时也要列“要解锁需要什么”。

### 9.3 严重级别

| 级别 | 判定（按潜在影响，不按发现难易） |
| --- | --- |
| P0 | 数据丢失/泄露、安全越权、核心流程不可用且无绕行、核心验收点未实现 |
| P1 | 主要功能错误、权限风险、明显性能/稳定性问题、重要验收点缺失 |
| P2 | 边界场景、体验不一致、可维护性、测试缺口 |
| P3 | 优化建议、文案/格式/低风险问题 |

证据状态与严重度分离：`P0 + needs_confirmation` 仍保持 P0 的潜在影响，只是还不能作为“不通过”的依据；`confirmed` 也不代表已通过独立复核。复核可以降级或驳回，但必须保留原值、复审值、证据和理由。

### 9.4 颜色与重点标记

- 严重级别：P0 红、P1 橙、P2 黄、P3 灰/蓝；同时写 `P0` 等文字，不能只靠颜色。
- 标记分开显示：`已确认`、`待确认`、`未验证` 是证据状态；`待复核`、`已复核通过`、`复核改级`、`复核驳回` 是复核状态；`本次新增`、`已修复`、`仍存在`、`回归` 是跨 run 状态。示例：`P1 · 已确认 · 待复核`，不能把“已确认”和“已复核”混成一个标签。
- 文档质量按“最高有效严重级别”着色，不按问题数量。TC 有确认的 P0 失败时标红、有 P1 失败时标橙；`blocked`/`invalidated` 用灰色并显示原因。UT 按仓库和口径着色，旁边固定写“覆盖率不等于质量”。颜色之外必须有图标和文字（✅/❌/⚠️ 或等价）。
- 第一屏的阻断项、放行条件和人工决定项必须同时用加粗、标题和文字标签突出；打印成黑白也能读懂。

### 9.5 Top 风险、一页结论模板

Top 3–5 的排序固定为：有效严重度（P0 优先）→ 关联关键 AC → 已独立复核优先 → 置信度 → 首次发现时间 → 稳定 ID。只从有效且确认的 P0/P1 中选，不足 3 条不凑数；待复核的 P0/P1 单列在“待复核高风险”，不能混进已确认 Top 列表。

```text
审查结论（AI 建议）：有条件通过
一句话：无阻断 P0；有 1 项已复核 P1，放行前必须由负责人补齐条件并决定是否接受剩余风险。
阻断项：无
放行条件（全部闭环才可放行）：
  C-01  F-9a1b2c3d4e5f  | P1 已确认已复核 | 问题摘要 | owner: 张三 | 期限: 2026-12-18 | 验收: 重放…通过并上传证据
需要你决定：
  D-01  是否接受 C-01 的剩余风险，或在本迭代内修复？建议修复后再放行；若决定接受，必须记录接受人、理由和复评日期，AI 不代替决定。
最大未知：
  - 生产历史数据的规模未知；本次关键 AC 已在隔离租户验证，该未知只影响上线后的性能观察，需在放行时安排监控。
覆盖：5 仓已核验远端 SHA；判据 3 类 + 源需求 1 份；AC 12 条（关键 5，已确认 5）；TC 18 条（通过 15/失败 1/未执行 2）；UT 2 仓（1 仓整文件口径，1 仓 PARTIAL）。
```

如果结论是 `通过`，也必须写“需真人批准放行”；如果是 `无法判定`，第一行之后先写“为什么不能判定”和“解锁所需证据”，不能只写一句“资料不足”。

### 9.6 生成方式与报告数据模型

- `report-model.json` 是唯一数据源，至少包含 `schema_version`（`"1.0"`）、`run_id`、`scope`、`decision`（结论、命中规则、阻断项、条件、人工决定、最大未知）、`top_risks`、`ac_matrix`、`findings`、`diff`、`coverage`、`environment`、`limitations`、`links`。主 MD、`report.md` 快照和 `report.html` 都由它渲染，不能手改多份；机器约束见附录 D.6。
- 生成前校验：结论与规则一致；每个引用 ID 存在；条件字段完整；所有 P0/P1 有复核状态；HTML 中代码、文档、接口文本已转义；无凭据或个人敏感信息。校验失败则不发布，保留草稿和原因。
- HTML 默认自包含：CSS 内联，截图内嵌；超过 20 MB 时可把脱敏截图放同目录并相对引用，但首页标注“非完全自包含”。MD 用文字标签表达与 HTML 相同的严重度、状态和重点，不把颜色当唯一信息。

### 9.7 链接与在线查看

- 主 MD 链接使用 GitLab 地址，不写本机绝对路径；链接必须指向本次 run 的实际路径，不能复制旧 run 的 URL。验证时间与 HTTP 状态写入 `run-manifest.json.links[]`。
- GitLab `blob` 对 `.md` 通常渲染为网页；对 `.html` 往往只显示源码或下载。必须实际验证。没有可用的 HTML 在线入口时，写“下载后打开”并给下载链接，不能写“点击在线查看 HTML”；或使用内部静态服务/GitLab Pages 并在验证后可访问。
- 推送失败、链接不可访问或组织权限拦截时，主 MD 标 `publish_pending`/`仅本地`，不得伪造远端链接。

## 十、输出与持久化

### 10.1 Cumora 主报告

- 每个 `requirement_key` 只有一份主 MD，文件名使用归一化组合，例如 `4187-4201-审查报告.md`。`/review 4201 4187 4201` 必须更新同一份主报告。
- 主 MD 覆盖更新，始终指向最近一次完整发布的 run。开头保留第一屏决策摘要；完整内容链接到该 run 的 `report.md`、`report.html` 和 `report-model.json`。主 MD 不复制第二套手写结论。
- 历史 run 不在 Cumora 覆盖，全部保留在 sekeuitest 的 run 目录。主报告只呈现最近一次完整发布 run 的结论和发布日期，不把旧结论留在主 MD 当本次结论。
- Nova 通过 Cumora 文档写入能力创建或更新主 MD；文档 ID、URL、写入时间、所依据的 run-id 写入 `run-manifest.json.publish.cumora`。同名更新失败时，不删除旧文档；运行目录的归档仍保留，主报告状态标 `publish_pending`，并写失败原因。
- 主 MD 的每个链接必须指向本次 run 或可验证的历史 run；链接校验失败时改为显示短 SHA/本地保存提示，不给假链接。主报告不写密码、令牌、Cookie、完整测试账号或带签名地址。

### 10.2 sekeuitest 运行目录

```text
docs/审查报告/<端>/<模块>/<requirement_key>/
  index.md
  <run-id>/
    report.md
    report.html
    report-model.json
    run-manifest.json
    scan.json
    docs-index.json
    acceptance-points.json
    change-set.json
    review-coverage.json
    findings/
      nova.json  atlas.json  bram.json  iris.json
      merged.json  review-log.json
    coverage/
      coverage-summary.json
      platform-scope-filter.json（按需）
      原始覆盖率报告（按需）
    tc/
      env-check.json
      tc-results.json
      evidence/（仅脱敏后的证据）
    logs/
      README.md
      ocr-*.json、tool-runs.json 等（脱敏）
```

- 运行目录是一次不可变快照的审查归档：发布后不原地修改其中报告、审查结论和证据；需要重跑或纠错时新建 run。例外只有 `run-manifest.json` 中的 `publish`、`links` 状态字段，可在发布尝试后追加写入（旧值保留在发布日志中）。`run-id` 已存在时，若 `input_hash`、`change-set_hash`、`baseline_id` 和人工输入状态完全相同且产物校验通过，可复用并记录“幂等命中”；否则停止并重新取时间，禁止覆盖。
- `index.md` 只由各 run 的 `report-model.json` 生成，列出时间、AI 结论、阻断项/P1 数、`requirement_key` 和经校验的链接。不得把旧 run 的结论写成当前结论，也不得手写与模型冲突的摘要。
- `scan.json`、`docs-index.json`、`change-set.json` 和 `acceptance-points.json` 必须包含 `input_hash` 或可重算哈希的字段；所有哈希都写在 `run-manifest.json` 中，使用原始字节计算（文本统一 UTF-8 规范化后哈希，规则由脚本实现并留档）。

### 10.3 提交到 test 分支

报告产物提交到 `sekeuitest` 的 `test` 分支，但**不使用开发者的主工作区**。所有读和发布均在独立 worktree 进行：

1. 发布前再次按 §3.2 执行 `fetch`、远端核对和快照确认。发布基于本次 run 的 `snapshot_sha` 生成，但推送前必须以最新 `origin/test` 为基线重放；若远端已经前进，不能 force push。
2. 允许的写入只有 `docs/审查报告/`。在新 fetch 的 `origin/test` 上创建独立 `publish` worktree（`<temp-root>/<run-id>/publish/sekeuitest`），复制本次 run 的不可变产物到约定路径，并根据最新树重建该 `requirement_key/index.md`；禁止改需求文档、代码或别人的 run。
3. 暂存后检查全部 staged 路径都在 `docs/审查报告/` 内，且只包含本次 run 和更新的索引。提交信息不含需求号，避免下一次提交搜索或多需求匹配误命中：

```text
docs(review): add run <run-id>
```

4. 推送 `origin HEAD:refs/heads/test`。若被拒绝，重新 fetch 最新 `origin/test`，在新树上重放本次 run 文件并重建索引，最多重试 2 次；不得强制推送、不得 reset 主工作区。发生内容冲突或重试仍失败时，停止发布，将状态记为 `publish_pending`，保留产物与错误。
5. 推送成功后，从远端验证提交和关键文件存在，更新 `run-manifest.json.publish`；主 MD 只有验证通过后才能写远端链接。发布失败时主 MD 标“仅本地/待发布”，不得伪造远端链接。
6. 提交报告是审查流程对 `sekeuitest` 代码仓唯一的写操作例外；Cumora 主 MD 的创建/更新按 §10.1 执行。AI 仍然只读需求文档，不改写、不新建阶段文档，不把报告写进开发者当前工作区。

发布成功后 `sekeuitest` 的 `snapshot_sha` 会因报告提交前进，但 §1.3 定义的 `logical_input_sha` 排除了 `docs/审查报告/`，因此不会改变幂等用的逻辑输入。下一次同一需求触发仍须重新 fetch；若业务代码、文档、环境、工具与人工状态都没变，可按 §2.3 返回本次已发布 run，不得因为审查自己写的报告而重跑或重复发布。

### 10.4 扫描排除

- 文档扫描必须排除 `docs/审查报告/`，否则 `index.md`、`report-model.json` 可能被当成判据文档。
- 提交搜索不会命中报告提交，因为提交信息不含需求号；`docs/审查报告/` 同时从判据索引中排除。
- `docs/审查报告/` 不计入文档覆盖率、orphan 文档统计。用于提交扫描的 doc 范围只有源需求和阶段一至四（按 §4）。

### 10.5 保留策略

- 默认保留全部 run 目录和历次发布产物，不自动删除证据。
- 即使经人工批准清理，每个需求组也至少保留最近 10 次 + 所有含 P0 的 run；清理前生成/更新 `index.md` 摘要，保留结论、稳定 ID、证据 SHA 和链接。不得删除唯一证据，不得删除仍被当前报告引用的文件。
- 临时快照 worktree、publish worktree 可在成功发布且校验证据已归档后清理；run 目录、必要日志和发布状态不可随临时目录清理。

---

## 十一、执行清单

逐项自检；任何未通过项都要在 `review-coverage.json` 的 `not_checked` 或运行日志中说明，不得静默跳过。

### 11.1 开始前

- [ ] 已识别明确触发：`/review <需求号>`，或“需求已完成 + 需求号”；权限、歧义、范围已确认
- [ ] 需求号已去重转整数升序，`requirement_key` 一致；同一组合未重复创建 run
- [ ] 5 仓已记录 `local_ref_before`，执行 `ls-remote` A → `fetch` → `ls-remote` B；A=B=fetched_sha，否则停止
- [ ] `run-manifest.json` 记录了远端、抓取/快照 SHA、`logical_input_sha`、输入哈希、工具/模型版本和所有实际部署版本；`sekeuitest` 的 `logical_input_sha` 已排除 `docs/审查报告/`
- [ ] 每个仓使用 detached worktree；未 reset、未 pull、未改开发者主工作区
- [ ] `deployments[]` 逐组件记录 actual_commit/构建号/产物哈希/证据；无法确认的不写“匹配”

### 11.2 输入与范围

- [ ] `change-set.json` 由命中提交 + 确认的疑似修复/合并冲突组成；没有把“最早父提交..HEAD”直接当范围
- [ ] 已标 `included`、`excluded_unrelated`、`reverted`、`coverage_eligible`；重复文件和 merge 提交已解释
- [ ] 文档只取 `origin/test` 核验快照的 phase 1–4 和源需求；排除 `_meta`、`源需求`(当判据索引外)、`审查报告`
- [ ] 多需求文档名称按升序全列、front-matter `requirements` 一致；无 owner 的标 `owner_status=unassigned`
- [ ] 源需求真实读取，表格/关键结论有来源；没有用文档标题或旧 run 代替
- [ ] `acceptance-points.json` 已覆盖源需求和阶段一条目，缺失项进入 `coverage-gaps[]`
- [ ] 关键 AC 有真人确认；基线 `status=confirmed` 前未进入代码/UT/TC 的最终判定
- [ ] `baseline_id`（含 `extracted_by` 和缺口确认字段）、`change_set_hash`、`input_hash` 与 `logical_input_sha` 互相引用一致；新发现 AC 走追加版本

### 11.3 审查与测试

- [ ] 文档质量、代码、链路、模块、产品、测试质量均有范围、已查、未查和 findings
- [ ] 每条 finding 含稳定 ID、指纹、证据、影响、建议、负责人/owner_status、证据状态、生命周期
- [ ] P0/P1 由作者之外的 Agent 或真人复核；复核记录有 reviewer、时间、理由、最终级别
- [ ] 去重按 `fingerprint` 合并；重复 finding 保留最早 ID 并归并 `source_finding_ids`
- [ ] 每条 `review-coverage` 的 `passed` 有证据；`failed` 关联 finding；`not_checked/not_applicable` 有原因
- [ ] 最低必查集齐全；OCR 失败/跳过已记录在实际工具结果和覆盖回执中
- [ ] 后端行覆盖只取纳入变更集且仍存在的生产源码行；整文件口径的前端/移动端明确标注，未混用
- [ ] 覆盖率结果来自本次命令；`PARTIAL`、`NO_COVERABLE_LINES`、`NO_SOURCE_CHANGES`、`not_checked` 未伪装成 0%/100%
- [ ] TC 环境 `deployments[]` 逐组件核验；版本不匹配/未知的用例标 `invalidated`
- [ ] 用例执行证据已脱敏；测试账号、密码、token、Cookie、手机号、带签名 URL 未进报告
- [ ] 复用旧结果仅在同一 `input_hash` 且版本/数据未变时发生，并记录 `source_run_id`

### 11.4 报告与发布

- [ ] 结论按 §9.2 顺序取首个满足项；`report-model.json.decision.rule_id` 与结论一致
- [ ] 没有未复核 P0/P1 被写成“通过/有条件通过”；“有条件通过”每条条件都有 owner、期限、验收标准
- [ ] 第一屏有结论、阻断项、放行条件、需要真人决定、最大未知；人决定和 AI 建议分开
- [ ] 严重度、证据状态、复核状态、跨 run 状态用文字+图标双编码；黑白打印仍可读
- [ ] Top 风险按规则排序；待复核项不混入已确认 Top；没有为了凑数填充
- [ ] 所有 ID/链接可解析；HTML 是 `report-model.json` 渲染；自包含或明确说明
- [ ] HTML 链接已实际验证；GitLab 不渲染时写“下载后打开”，不写假的在线链接
- [ ] `index.md` 与主 MD 只指向本次或经核验的历史 run；没有用旧结果冒充新结果
- [ ] staged 变更只包含 `docs/审查报告/`；提交信息无需求号；没有 force push
- [ ] 推送成功并验证；失败标 `publish_pending/仅本地`；临时 worktree 已清理，run 保留

---

## 附录 A：命令速查

| 用途 | 命令 |
| --- | --- |
| 观察远端（A） | `git -C <repo> ls-remote origin refs/heads/test` |
| 记录本地旧引用（仅审计） | `git -C <repo> rev-parse refs/remotes/origin/test` |
| 抓取远端 `test` 的准确对象 | `git -C <repo> fetch origin refs/heads/test:refs/remotes/origin/test` |
| 核对远端（B）与已抓取 SHA | `git -C <repo> ls-remote origin refs/heads/test`；`git -C <repo> rev-parse refs/remotes/origin/test` |
| 建 detached 快照 worktree | `git -C <repo> worktree add --detach <temp-root>/<run-id>/repos/<repo> <fetched_sha>` |
| 搜索需求提交（非 merge） | `git -C <worktree> log --no-merges --extended-regexp --grep='(^\|[^0-9!#])#?4187([^0-9]\|$)' --format='%H %ci %s'` |
| 单独列 merge 提交 | `git -C <worktree> log --merges --extended-regexp --grep='(^\|[^0-9!#])#?4187([^0-9]\|$)' --format='%H %P %ci %s'` |
| 单提交变更文件 | `git -C <worktree> diff-tree --no-commit-id --name-only -r <hash>` |
| 按行定界 | `git -C <worktree> blame --line-porcelain <snapshot_sha> -- <path>` |
| 后端 UT（先跑，再按变更集过滤） | `cd <worktree>` 后 `python scripts/quality-test evidence --target-ref <最早纳入提交的父提交>` |
| 前端/移动 UT | `cd <worktree>` 后按 §7.3 设置 `QUALITY_CHANGED_SOURCE_FILES`，再执行 `pnpm test:unit --run <test_files> --coverage`；文件严格来自 `change-set.json` |
| 浏览器用法 | `ego-browser skill` |
| 提交级代码审查 | `cd <worktree>` 后 `ocr review --audience agent --analysis --format json --commit <hash> --output <run-dir>/logs/ocr-<hash>.json` |
| 集成上下文审查 | `cd <worktree>` 后 `ocr review --audience agent --analysis --format json --from <最早纳入提交的父提交> --to <snapshot_sha> --output <run-dir>/logs/ocr-integrated.json`；输出再按 `change-set.json` 过滤 |
| 发布用 worktree（仅装报告） | `git -C <repo> worktree add --detach <temp-root>/<run-id>/publish/sekeuitest <latest_verified_origin_test_sha>` |
| 暂存与提交（在 publish worktree 内） | `git -C <publish> add -- docs/审查报告/<端>/<模块>/<requirement_key>`，检查后 `git -C <publish> commit -m "docs(review): add run <run-id>"` |
| 推送（不使用 force） | `git -C <publish> push origin HEAD:refs/heads/test`；被拒绝时按 §10.3 在新 fetch 的树上重放，最多重试 2 次 |
| 清理临时 worktree | `git -C <repo> worktree remove <worktree>`；只清理成功归档/发布后的临时目录，不清理 run 目录 |

> Windows PowerShell 下设置环境变量使用 `$env:QUALITY_CHANGED_SOURCE_FILES = "..."`；具体以仓库脚本说明为准。执行 `git fetch` 后必须以 `ls-remote` 再次核对；不得只看 `git branch -vv` 的 `origin/test`。`temp-root` 在仓库外（如 `D:\SkRepos\.review-worktrees`）。不要执行 `git pull`、`git switch` 或 reset 开发者工作区。

## 附录 B：提交人账号与真人映射

| Git 账号 | 真人 |
| --- | --- |
| `lengzhiqiang` | 冷志强 |
| `wangqiao` | 王桥 |
| `wangqiaos` | 王桥（同一真人另一账号） |
| `dengwenxin` | 邓文鑫 |

未列入表中的提交人，反馈时使用其 Git 账号，并 @触发人确认真人。文档问题优先使用 front-matter `owner`；没有 owner 时标“待确认”，不要默认归给代码提交人。

## 附录 C：试点验收

正式全面启用前，先选 2 个真实需求试点：一个 Web、一个移动端，必须包含真实阶段文档和至少 1 份源需求。试点输入只从**经 `ls-remote` 核验并实际抓取**的 `origin/test` 快照取，不得依据未 fetch 的本地引用判断“没有文档”。开始前先确认每个需求都有阶段一至四可读文档、能追溯到源需求、TC 用例级归属可写。

### C.1 质量指标

| 指标 | 目标 |
| --- | --- |
| 漏报 | 人工预埋的 P0/P1 缺陷至少被发现 80% |
| 误报 | 抽样 20 条 finding 经人工核实，误报率低于 20% |
| 可读性 | 产品/开发能在 5 分钟内从第一屏说出结论、阻断项（如有）、放行条件和下一步 |
| 可追溯 | 随机抽 5 条 finding，全部能追到代码/文档/TC 证据及稳定 ID |
| 可重复 | 同一输入连续跑 2 次，`change-set_hash` 与 `baseline_id` 一致，P0/P1 核心结论一致；允许措辞和排序不同 |
| 可解释 | 5 仓扫描与 UT/TC 环境失败都有 `not_checked`/`invalidated` 或明确原因，无静默跳过 |
| 性能 | 单需求端到端时长和资源消耗可接受；超时能交付已完成的中间产物和未查项 |

### C.2 必须通过的闸门用例

试点至少覆盖以下场景，未通过不得宣布全面启用：

| 编号 | 场景 | 期望 |
| --- | --- | --- |
| G-01 | 只读本地旧 `origin/test`、不 fetch | 规则先要求同步；不能得出“未命中/没有文档”，必须给出远端观察 SHA 和抓取 SHA |
| G-02 | P0/P1 证据充分但无独立复核 | 只能因该项未复核而判 `无法判定`，不得写“有条件通过/通过”，不得自动降级；若另有已完成独立复核的有效 P0，仍按 R1 判 `不通过` |
| G-03 | OCR 失败但为空结果；或必查项未查 | `review-coverage` 为 `not_checked`，不得把空 findings 写为 `passed`；结论按 §9.2 不得通过 |
| G-04 | 证据存在但 AC 基线未确认/漏拆一个关键 AC | 基线 `pending_confirmation` 或 `failed`，必须被发现；不得把“未拆出 AC”变为免覆盖 |
| G-05 | 区间内混入其他需求文件/回滚文件 | `change-set.json` 正确排除、标注；代码范围与 UT 分母一致 |
| G-06 | 多仓部署版本不匹配或无法确认 | 相关 TC 标 `invalidated`，不能贡献“关键 AC 已通过” |
| G-07 | 同一根因由 Atlas/Bram/Iris 重复报告 | 合并为同一稳定指纹，保留最早 ID 与全部 `source_finding_ids` |
| G-08 | 同一输入再次运行（包含上一 run 报告已提交到 `sekeuitest` 后） | `logical_input_sha` 不受报告提交影响；按 `requirement_key` 幂等复用旧 run，不重跑、不重复发布、不覆盖；稳定 ID 可跨 run 匹配 |
| G-09 | 旧报告/旧临时 JSON 存在 | 不沿用；新报告带 `generated_at`、哈希与本次输入绑定 |
| G-10 | 路径/正文中含 HTML、脚本或敏感信息 | 输出转义；凭据/手机号/截图中敏感文本脱敏，原值不进入 GitLab |
| G-11 | GitLab 只能查看 `.md`、HTML 经 blob 不渲染 | 主 MD 明示“下载后打开”或提供经实际验证的入口，无 404/假链接 |
| G-12 | 发布推送被他人占用/权限不足 | 不 force、不 reset 主工作区；保留 run，标 `publish_pending/仅本地` |
| G-13 | 已确认 P0 被真人标 `accepted_risk`，或未复现就改 `resolved`/`dismissed` | `accepted_risk` 仍命中 R1，不能判通过；`resolved` 必须通过 schema 的 `resolution`、`verification=confirmed`、终态复核校验，`dismissed` 只能由复核 `rejected` 产生 |
| G-14 | 关键需求没有 AC，只在 `coverage_gaps[]` 写一个 `open + critical` 的缺口 | 基线不得 `confirmed`，结论不得通过/有条件通过；缺口必须有确认人、时间、证据，关闭还须关闭证据 |
| G-15 | 将 finding 标 `review.status=approved`，但复核人、时间、理由为空或复核人是任一原作者 | schema/语义校验拒绝，不能当作已完成独立复核；必须保留复核人、时间、理由和结论 |

### C.3 试点结论

- 2 个需求全部完成；P0/P1 漏报 ≥80%、抽样误报 <20%，且 C.2 全部通过，才可判“试点通过”；否则记录失败场景、责任人和整改期限后重跑。
- 试点期间发现的规则冲突，优先修规范和 schema；不要靠 Agent 临场发挥。
- 任何一次发现未复核 P0/P1 被写成通过、空结果掩盖漏查、关键 AC 未确认仍放行，视为门禁失败，停止推广。

## 附录 D：机器契约（JSON Schema）

以下 schema 使用 JSON Schema Draft 2020-12。发布前必须验证 `acceptance-points.json`、`change-set.json`、`review-coverage.json`、`finding` 单条、`coverage/coverage-summary.json` 和 `report-model.json`。可直接把代码块另存为同名 schema 文件。**schema 只校验结构；语义规则（独立复核、指纹计算、阈值、结论规则、敏感信息）由 §9 的决策器和校验脚本另行断言，schema 通过不等于合规。**

### D.1 `finding.schema.json`

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "finding.schema.json",
  "title": "Cumora 审查 finding",
  "type": "object",
  "additionalProperties": false,
  "required": [
    "schema_version", "id", "fingerprint", "requirements", "scope", "layer",
    "severity", "verification", "lifecycle", "title", "root_cause_key",
    "ac_ids", "evidence", "impact", "recommendation", "owner", "owner_status",
    "confidence", "source_role", "source_roles", "source_finding_ids", "first_seen_run",
    "last_seen_run"
  ],
  "properties": {
    "schema_version": {"const": "1.0"},
    "id": {"type": "string", "pattern": "^F-[0-9a-f]{12}$"},
    "fingerprint": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
    "requirements": {
      "type": "array", "uniqueItems": true,
      "items": {"type": "string", "pattern": "^[0-9]+$"}
    },
    "scope": {"enum": ["requirement", "cross_requirement", "global"]},
    "layer": {"enum": ["doc", "code", "chain", "module", "product", "test", "coverage"]},
    "severity": {"enum": ["P0", "P1", "P2", "P3"]},
    "verification": {
      "type": "object", "additionalProperties": false, "required": ["status"],
      "properties": {"status": {"enum": ["confirmed", "needs_confirmation", "not_verified"]}}
    },
    "lifecycle": {
      "type": "object", "additionalProperties": false, "required": ["state"],
      "properties": {
        "state": {"enum": ["active", "resolved", "accepted_risk", "dismissed"]},
        "risk_acceptance": {
          "type": "object", "additionalProperties": false,
          "required": ["accepted_by", "accepted_at", "rationale", "review_due_at"],
          "properties": {
            "accepted_by": {"type": "string", "minLength": 1},
            "accepted_at": {"type": "string", "minLength": 1},
            "rationale": {"type": "string", "minLength": 1},
            "review_due_at": {"type": "string", "minLength": 1}
          }
        },
        "resolution": {
          "type": "object", "additionalProperties": false,
          "required": ["resolved_at", "resolved_by", "evidence_refs", "verified_by", "verified_at"],
          "properties": {
            "resolved_at": {"type": "string", "minLength": 1},
            "resolved_by": {"type": "string", "minLength": 1},
            "evidence_refs": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
            "verified_by": {"type": "string", "minLength": 1},
            "verified_at": {"type": "string", "minLength": 1}
          }
        }
      },
      "allOf": [
        {
          "if": {"properties": {"state": {"const": "accepted_risk"}}, "required": ["state"]},
          "then": {"required": ["risk_acceptance"]}
        },
        {
          "if": {"properties": {"state": {"const": "resolved"}}, "required": ["state"]},
          "then": {"required": ["resolution"]}
        }
      ]
    },
    "title": {"type": "string", "minLength": 1},
    "root_cause_key": {"type": "string", "minLength": 1},
    "ac_ids": {
      "type": "array", "uniqueItems": true,
      "items": {"type": "string", "pattern": "^AC-[0-9]+-[0-9]{3}$"}
    },
    "evidence": {
      "type": "array", "minItems": 1,
      "items": {"$ref": "#/$defs/evidence"}
    },
    "impact": {"type": "string", "minLength": 1},
    "recommendation": {"type": "string", "minLength": 1},
    "owner": {"type": "string", "minLength": 1},
    "owner_status": {"enum": ["assigned", "unassigned"]},
    "confidence": {"enum": ["high", "medium", "low"]},
    "source_role": {"enum": ["Nova", "Atlas", "Bram", "Iris"]},
    "source_roles": {
      "type": "array", "minItems": 1, "uniqueItems": true,
      "items": {"enum": ["Nova", "Atlas", "Bram", "Iris"]}
    },
    "source_finding_ids": {
      "type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}
    },
    "first_seen_run": {"type": "string", "pattern": "^[0-9]{8}-[0-9]{6}-[0-9a-f]{7}$"},
    "last_seen_run": {"type": "string", "pattern": "^[0-9]{8}-[0-9]{6}-[0-9a-f]{7}$"},
    "review": {
      "oneOf": [
        {"type": "null"},
        {"$ref": "#/$defs/review"}
      ]
    }
  },
  "allOf": [
    {
      "if": {
        "properties": {"severity": {"enum": ["P0", "P1"]}},
        "required": ["severity"]
      },
      "then": {
        "required": ["review"],
        "properties": {"review": {"$ref": "#/$defs/review"}}
      }
    },
    {
      "if": {
        "properties": {
          "severity": {"enum": ["P0", "P1"]},
          "lifecycle": {"properties": {"state": {"const": "resolved"}}, "required": ["state"]}
        },
        "required": ["severity", "lifecycle"]
      },
      "then": {
        "required": ["review"],
        "properties": {"review": {"allOf": [
          {"$ref": "#/$defs/review"},
          {"properties": {"status": {"enum": ["approved", "severity_changed"]}}, "required": ["status"]}
        ]}}
      }
    },
    {
      "if": {
        "properties": {"lifecycle": {"properties": {"state": {"const": "dismissed"}}, "required": ["state"]}},
        "required": ["lifecycle"]
      },
      "then": {
        "required": ["review"],
        "properties": {"review": {"allOf": [
          {"$ref": "#/$defs/review"},
          {"properties": {"status": {"const": "rejected"}}, "required": ["status"]}
        ]}}
      }
    },
    {
      "if": {
        "properties": {"review": {"type": "object", "properties": {"status": {"const": "rejected"}}, "required": ["status"]}},
        "required": ["review"]
      },
      "then": {
        "properties": {"lifecycle": {"properties": {"state": {"const": "dismissed"}}, "required": ["state"]}}
      }
    },
    {
      "if": {
        "properties": {"lifecycle": {"properties": {"state": {"const": "resolved"}}, "required": ["state"]}},
        "required": ["lifecycle"]
      },
      "then": {
        "properties": {"verification": {"properties": {"status": {"const": "confirmed"}}}}
      }
    }
  ],
  "$defs": {
    "evidence": {
      "type": "object", "additionalProperties": false,
      "required": ["type", "ref", "excerpt", "sha256", "redacted"],
      "properties": {
        "type": {"enum": ["code", "doc", "command", "screenshot", "page_text", "api_response", "coverage", "test"]},
        "ref": {"type": "string", "minLength": 1},
        "excerpt": {"type": "string"},
        "sha256": {
          "oneOf": [
            {"type": "null"},
            {"type": "string", "pattern": "^[0-9a-f]{64}$"}
          ]
        },
        "redacted": {"type": "boolean"}
      }
    },
    "review": {
      "type": "object", "additionalProperties": false,
      "required": ["status", "reviewer_kind", "reviewer", "reviewed_at", "rationale", "final_severity"],
      "properties": {
        "status": {"enum": ["pending", "approved", "severity_changed", "rejected"]},
        "reviewer_kind": {"type": ["string", "null"], "enum": ["agent", "human", null]},
        "reviewer": {"type": ["string", "null"]},
        "reviewed_at": {"type": ["string", "null"]},
        "rationale": {"type": ["string", "null"]},
        "final_severity": {
          "type": ["string", "null"], "enum": ["P0", "P1", "P2", "P3", null]
        }
      },
      "allOf": [
        {
          "if": {"properties": {"status": {"const": "severity_changed"}}, "required": ["status"]},
          "then": {"properties": {"final_severity": {"enum": ["P0", "P1", "P2", "P3"]}}}
        },
        {
          "if": {"properties": {"status": {"const": "rejected"}}, "required": ["status"]},
          "then": {"properties": {"final_severity": {"const": null}}}
        },
        {
          "if": {"properties": {"status": {"enum": ["approved", "severity_changed", "rejected"]}}, "required": ["status"]},
          "then": {"properties": {
            "reviewer_kind": {"enum": ["agent", "human"]},
            "reviewer": {"type": "string", "minLength": 1},
            "reviewed_at": {"type": "string", "minLength": 1},
            "rationale": {"type": "string", "minLength": 1}
          }}
        },
        {
          "if": {"properties": {"status": {"const": "approved"}}, "required": ["status"]},
          "then": {"properties": {"final_severity": {"enum": ["P0", "P1", "P2", "P3"]}}}
        },
        {
          "if": {"properties": {"status": {"const": "pending"}}, "required": ["status"]},
          "then": {"properties": {"final_severity": {"const": null}}}
        }
      ]
    }
  }
}
```

补充断言：`fingerprint` 必须等于 §1.4 公式的 SHA-256，`id` 等于 `F-` + 指纹十六进制前 12 位；`owner_status=unassigned` 时 owner 应为“待确认”；`source_role` 必须在 `source_roles` 中，合并时 `source_roles` 为全部来源角色的并集且不得丢失。`review` 的字段联动关系（终态必填项、`final_severity` 与原级别的对应、`pending` 时 `final_severity` 为 `null`）、独立复核者不得出现在 `source_roles` 中、`lifecycle` 各状态的成立条件与 `verification` 的约束，均以 §1.4 为唯一权威定义，由校验脚本在 schema 之外逐条断言；schema 通过不等于合规。

### D.2 `acceptance-points.schema.json`

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "acceptance-points.schema.json",
  "type": "object", "additionalProperties": false,
  "required": ["schema_version", "run_id", "requirements", "baseline_version", "baseline_id", "status", "items"],
  "properties": {
    "schema_version": {"const": "1.0"},
    "run_id": {"type": "string", "minLength": 1},
    "requirements": {"type": "array", "minItems": 1, "uniqueItems": true, "items": {"type": "string", "pattern": "^[0-9]+$"}},
    "baseline_version": {"type": "integer", "minimum": 1},
    "baseline_id": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
    "status": {"enum": ["confirmed", "pending_confirmation", "failed"]},
    "items": {"type": "array", "items": {"$ref": "#/$defs/ac"}},
    "coverage_gaps": {"type": "array", "items": {"$ref": "#/$defs/gap"}}
  },
  "$defs": {
    "source_ref": {
      "type": "object", "additionalProperties": false,
      "required": ["path", "locator", "excerpt_sha256"],
      "properties": {
        "path": {"type": "string", "minLength": 1},
        "locator": {"type": "string", "minLength": 1},
        "excerpt_sha256": {"type": "string", "pattern": "^[0-9a-f]{64}$"}
      }
    },
    "ac": {
      "type": "object", "additionalProperties": false,
      "required": ["id", "requirement", "text", "critical", "category", "origin", "status", "extracted_by", "source_refs", "confirmation", "test_design", "verification", "supersedes", "superseded_by"],
      "properties": {
        "id": {"type": "string", "pattern": "^AC-[0-9]+-[0-9]{3}$"},
        "requirement": {"type": "string", "pattern": "^[0-9]+$"},
        "text": {"type": "string", "minLength": 1},
        "critical": {"type": "boolean"},
        "category": {"type": "string", "minLength": 1},
        "origin": {"enum": ["source", "clarification", "approved_change"]},
        "status": {"enum": ["active", "superseded"]},
        "extracted_by": {"enum": ["Nova", "Atlas", "Bram", "Iris"]},
        "source_refs": {"type": "array", "minItems": 1, "items": {"$ref": "#/$defs/source_ref"}},
        "confirmation": {
          "type": "object", "additionalProperties": false,
          "required": ["status", "by_kind", "by", "confirmed_at", "evidence_ref"],
          "properties": {
            "status": {"enum": ["confirmed", "pending", "rejected"]},
            "by_kind": {"type": ["string", "null"], "enum": ["agent", "human", null]},
            "by": {"type": ["string", "null"]},
            "confirmed_at": {"type": ["string", "null"]},
            "evidence_ref": {"type": ["string", "null"]}
          },
          "allOf": [
            {
              "if": {"properties": {"status": {"const": "confirmed"}}, "required": ["status"]},
              "then": {"properties": {
                "by_kind": {"enum": ["agent", "human"]},
                "by": {"type": "string", "minLength": 1},
                "confirmed_at": {"type": "string", "minLength": 1},
                "evidence_ref": {"type": "string", "minLength": 1}
              }}
            }
          ]
        },
        "test_design": {
          "type": "object", "additionalProperties": false, "required": ["status", "tc_ids"],
          "properties": {
            "status": {"enum": ["covered", "partial", "missing", "not_checked"]},
            "tc_ids": {"type": "array", "items": {"type": "string"}}
          }
        },
        "verification": {
          "type": "object", "additionalProperties": false, "required": ["status", "tc_ids", "finding_ids"],
          "properties": {
            "status": {"enum": ["passed", "failed", "partial", "unverified", "not_applicable"]},
            "tc_ids": {"type": "array", "items": {"type": "string"}},
            "finding_ids": {"type": "array", "items": {"type": "string", "pattern": "^F-[0-9a-f]{12}$"}}
          }
        },
        "supersedes": {"type": ["string", "null"]},
        "superseded_by": {"type": ["string", "null"]}
      },
      "allOf": [
        {
          "if": {
            "properties": {
              "critical": {"const": true},
              "confirmation": {"properties": {"status": {"const": "confirmed"}}, "required": ["status"]}
            },
            "required": ["critical", "confirmation"]
          },
          "then": {"properties": {"confirmation": {"properties": {"by_kind": {"const": "human"}}}}}
        }
      ]
    },
    "gap": {
      "type": "object", "additionalProperties": false,
      "required": ["gap_id", "source_ref", "reason", "impact", "critical", "confirmed_by", "confirmed_at", "evidence_ref", "status"],
      "properties": {
        "gap_id": {"type": "string", "minLength": 1},
        "source_ref": {"type": "string", "minLength": 1},
        "reason": {"type": "string", "minLength": 1},
        "impact": {"type": "string", "minLength": 1},
        "critical": {"type": "boolean"},
        "confirmed_by": {"type": "string", "minLength": 1},
        "confirmed_at": {"type": "string", "minLength": 1},
        "evidence_ref": {"type": "string", "minLength": 1},
        "status": {"enum": ["open", "closed"]},
        "closed_at": {"type": ["string", "null"]},
        "closure_evidence_ref": {"type": ["string", "null"]}
      },
      "allOf": [
        {
          "if": {"properties": {"status": {"const": "closed"}}, "required": ["status"]},
          "then": {
            "required": ["closed_at", "closure_evidence_ref"],
            "properties": {
              "closed_at": {"type": "string", "minLength": 1},
              "closure_evidence_ref": {"type": "string", "minLength": 1}
            }
          }
        }
      ]
    }
  }
}
```

补充断言：`baseline_id` 为 §3.5 所列冻结身份字段的规范化哈希；`baseline.status=confirmed` 的成立条件、关键 AC 的真人确认、非关键 AC 的确认者不得等于该 AC 的 `extracted_by`、`coverage_gaps[]` 的确认与关闭要求、无关键 AC 时基线不得 `confirmed`、修改旧文本必须新建 ID 并设置 `supersedes/superseded_by`，均以 §4.8 为唯一权威定义，由校验脚本在 schema 之外逐条断言；`extracted_by` 是执行提取的 Agent 角色名（本流程仅 Nova）；`confirmation.status=confirmed` 时四个审计字段必须完整；基线未 `confirmed` 时的结论影响按 §9.2 判定。

### D.3 `change-set.schema.json`

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "change-set.schema.json",
  "type": "object", "additionalProperties": false,
  "required": ["schema_version", "requirements", "snapshot", "commits", "files", "excluded_unrelated"],
  "properties": {
    "schema_version": {"const": "1.0"},
    "requirements": {"type": "array", "minItems": 1, "uniqueItems": true, "items": {"type": "string", "pattern": "^[0-9]+$"}},
    "snapshot": {
      "type": "object", "additionalProperties": false, "required": ["run_id", "repos"],
      "properties": {
        "run_id": {"type": "string", "minLength": 1},
        "repos": {
          "type": "object", "additionalProperties": false,
          "required": ["recircle-business-mobile", "recircle-platform-front", "recircle-platform", "recircle-workflow", "sekeuitest"],
          "properties": {
            "recircle-business-mobile": {"type": "string", "pattern": "^[0-9a-f]{7,40}$"},
            "recircle-platform-front": {"type": "string", "pattern": "^[0-9a-f]{7,40}$"},
            "recircle-platform": {"type": "string", "pattern": "^[0-9a-f]{7,40}$"},
            "recircle-workflow": {"type": "string", "pattern": "^[0-9a-f]{7,40}$"},
            "sekeuitest": {"type": "string", "pattern": "^[0-9a-f]{7,40}$"}
          }
        }
      }
    },
    "commits": {
      "type": "array",
      "items": {
        "type": "object", "additionalProperties": true,
        "required": ["sha", "source", "files"],
        "properties": {
          "sha": {"type": "string", "minLength": 7},
          "source": {"enum": ["grep", "confirmed_suspected_fix", "merge_conflict_resolution"]},
          "files": {"type": "array", "minItems": 1, "items": {"type": "string"}}
        }
      }
    },
    "files": {
      "type": "array",
      "items": {
        "type": "object", "additionalProperties": false,
        "required": ["repo", "path", "kind", "status", "inclusion_reason", "commits", "reverted", "coverage_eligible"],
        "properties": {
          "repo": {"type": "string", "minLength": 1},
          "path": {"type": "string", "minLength": 1},
          "kind": {"enum": ["production_source", "test", "doc", "config", "generated", "other"]},
          "status": {"enum": ["included", "excluded_unrelated"]},
          "inclusion_reason": {"enum": ["direct_requirement_commit", "confirmed_suspected_fix", "merge_conflict_resolution", "dependency", "range_only"]},
          "commits": {"type": "array", "items": {"type": "string"}},
          "reverted": {"type": "boolean"},
          "coverage_eligible": {"type": "boolean"}
        }
      }
    },
    "excluded_unrelated": {
      "type": "array",
      "items": {
        "type": "object", "additionalProperties": false,
        "required": ["repo", "path", "reason"],
        "properties": {
          "repo": {"type": "string", "minLength": 1},
          "path": {"type": "string", "minLength": 1},
          "reason": {"enum": ["range_only"]}
        }
      }
    },
    "range_context": {
      "oneOf": [
        {"type": "null"},
        {
          "type": "object", "additionalProperties": false, "required": ["from", "to", "used_as_scope"],
          "properties": {
            "from": {"type": "string", "minLength": 1},
            "to": {"type": "string", "minLength": 1},
            "used_as_scope": {"const": false}
          }
        }
      ]
    }
  }
}
```

补充断言：`commits` 的 SHA 均属于本次核验快照；`files[].status=included` 是代码审查和覆盖率的唯一来源；`reverted=true` 或无 `coverage_eligible` 不得进入分母；`range_context.used_as_scope` 永远为 `false`；`included+coverage_eligible` 的文件集合必须与 UT 命令传入的文件集合一致。

### D.4 `review-coverage.schema.json`

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "review-coverage.schema.json",
  "type": "object", "additionalProperties": false,
  "required": ["schema_version", "run_id", "baseline_id", "change_set_hash", "checks", "tool_runs"],
  "properties": {
    "schema_version": {"const": "1.0"},
    "run_id": {"type": "string", "minLength": 1},
    "baseline_id": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
    "change_set_hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
    "checks": {
      "type": "array", "minItems": 1,
      "items": {
        "type": "object", "additionalProperties": false,
        "required": ["check_id", "layer", "owner", "required", "status", "evidence_refs", "finding_ids", "skip_reason"],
        "properties": {
          "check_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]+$"},
          "layer": {"enum": ["input", "doc", "code", "chain", "module", "product", "test", "coverage", "tc", "review"]},
          "owner": {"type": "string", "minLength": 1},
          "required": {"type": "boolean"},
          "status": {"enum": ["passed", "failed", "not_applicable", "not_checked"]},
          "evidence_refs": {"type": "array", "items": {"type": "string", "minLength": 1}},
          "finding_ids": {"type": "array", "items": {"type": "string", "pattern": "^F-[0-9a-f]{12}$"}},
          "skip_reason": {"type": ["string", "null"]}
        },
        "allOf": [
          {
            "if": {"properties": {"status": {"const": "passed"}}, "required": ["status"]},
            "then": {"properties": {"evidence_refs": {"minItems": 1}}}
          },
          {
            "if": {"properties": {"status": {"const": "failed"}}, "required": ["status"]},
            "then": {"properties": {"finding_ids": {"minItems": 1}}}
          },
          {
            "if": {"properties": {"status": {"enum": ["not_applicable", "not_checked"]}}, "required": ["status"]},
            "then": {"properties": {"skip_reason": {"type": "string", "minLength": 1}}}
          }
        ]
      }
    },
    "tool_runs": {
      "type": "array",
      "items": {
        "type": "object", "additionalProperties": true,
        "required": ["tool", "status"],
        "properties": {
          "tool": {"type": "string", "minLength": 1},
          "status": {"enum": ["passed", "failed", "skipped", "partial", "not_run"]}
        }
      }
    }
  }
}
```

补充断言：§9.2 最低必查集全部存在；`required=true` 的项不得缺少；某检查失败而仍宣称 `passed` 要被校验器拒绝；`tool_runs` 必须包含实际运行的 OCR/UT/TC 工具条目；空 findings 不等于 `passed`。

### D.5 `coverage-summary.schema.json`

`coverage/coverage-summary.json` 是 `{schema_version, run_id, change_set_hash, items[]}`，每个仓库或模式一项；无生产源码变更的仓也必须有一条 `status=NO_SOURCE_CHANGES`。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "coverage-summary.schema.json",
  "type": "object", "additionalProperties": false,
  "required": ["schema_version", "run_id", "change_set_hash", "items"],
  "properties": {
    "schema_version": {"const": "1.0"},
    "run_id": {"type": "string", "minLength": 1},
    "change_set_hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
    "items": {"type": "array", "items": {"$ref": "#/$defs/repo"}}
  },
  "$defs": {
    "metric": {
      "type": "object", "additionalProperties": false, "required": ["covered", "total", "pct", "status"],
      "properties": {
        "covered": {"type": ["integer", "null"], "minimum": 0},
        "total": {"type": ["integer", "null"], "minimum": 0},
        "pct": {"type": ["number", "null"], "minimum": 0, "maximum": 100},
        "status": {"enum": ["green", "yellow", "red", "not_available"]}
      }
    },
    "repo": {
      "type": "object", "additionalProperties": false,
      "required": ["repo", "mode", "status", "change_set_hash", "tests", "line", "branch", "raw_report", "report_sha256", "generated_at", "partial", "limitations"],
      "properties": {
        "repo": {"type": "string", "minLength": 1},
        "mode": {"enum": ["changed-production-lines", "changed-files-full", "none"]},
        "status": {"enum": ["measured", "PARTIAL", "not_checked", "NO_COVERABLE_LINES", "NO_SOURCE_CHANGES"]},
        "change_set_hash": {"type": "string", "pattern": "^sha256:[0-9a-f]{64}$"},
        "tests": {
          "oneOf": [
            {"type": "null"},
            {
              "type": "object", "additionalProperties": false, "required": ["executed", "failed", "command_exit"],
              "properties": {
                "executed": {"type": "integer", "minimum": 0},
                "failed": {"type": "integer", "minimum": 0},
                "command_exit": {"type": "integer"}
              }
            }
          ]
        },
        "line": {"$ref": "#/$defs/metric"},
        "branch": {"$ref": "#/$defs/metric"},
        "raw_report": {"type": ["string", "null"]},
        "report_sha256": {"type": ["string", "null"]},
        "generated_at": {"type": ["string", "null"]},
        "partial": {"type": "boolean"},
        "limitations": {"type": "array", "items": {"type": "string"}},
        "tool_range_context": {"type": ["object", "null"]},
        "scope_filter_ref": {"type": ["string", "null"]}
      }
    }
  }
}
```

补充断言：后端必须为 `changed-production-lines` 且 `scope_filter_ref` 非空；前端/移动端必须为 `changed-files-full`；`line`/`branch` 没有分母用 `not_available` 和 `null`，禁止用 0；`status=NO_SOURCE_CHANGES` 时 `mode=none`；`report_sha256` 为原始报告文件字节的 SHA-256；`partial=true` 与 `status=PARTIAL` 必须一致。

### D.6 `report-model.schema.json`（决策部分的强约束）

完整 `report-model.json` 可以扩展展示字段，但顶层和 `decision` 必须满足本 schema；额外属性允许用于展示，不得缺字段或改枚举。

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "$id": "report-model.schema.json",
  "type": "object",
  "required": ["schema_version", "run_id", "scope", "decision", "top_risks", "ac_matrix", "findings", "diff", "coverage", "environment", "limitations", "links"],
  "properties": {
    "schema_version": {"const": "1.0"},
    "run_id": {"type": "string", "minLength": 1},
    "scope": {"type": "object"},
    "decision": {
      "type": "object", "additionalProperties": false,
      "required": ["conclusion", "rule_id", "rationale", "blocking", "conditions", "human_decisions", "max_unknowns"],
      "properties": {
        "conclusion": {"enum": ["通过", "有条件通过", "不通过", "无法判定"]},
        "rule_id": {"enum": ["R1_BLOCKING", "R2_UNDETERMINED", "R3_CONDITIONAL", "R4_PASS"]},
        "rationale": {"type": "string", "minLength": 1},
        "blocking": {"type": "array", "items": {"type": "string", "minLength": 1}},
        "conditions": {"type": "array", "items": {"$ref": "#/$defs/condition"}},
        "human_decisions": {"type": "array", "items": {"$ref": "#/$defs/human_decision"}},
        "max_unknowns": {"type": "array", "items": {"type": "string", "minLength": 1}}
      },
      "allOf": [
        {
          "if": {"properties": {"conclusion": {"const": "不通过"}}, "required": ["conclusion"]},
          "then": {"properties": {"rule_id": {"const": "R1_BLOCKING"}, "blocking": {"minItems": 1}}}
        },
        {
          "if": {"properties": {"conclusion": {"const": "无法判定"}}, "required": ["conclusion"]},
          "then": {"properties": {"rule_id": {"const": "R2_UNDETERMINED"}}}
        },
        {
          "if": {"properties": {"conclusion": {"const": "有条件通过"}}, "required": ["conclusion"]},
          "then": {"properties": {"rule_id": {"const": "R3_CONDITIONAL"}, "conditions": {"minItems": 1}}}
        },
        {
          "if": {"properties": {"conclusion": {"const": "通过"}}, "required": ["conclusion"]},
          "then": {"properties": {"rule_id": {"const": "R4_PASS"}}}
        }
      ]
    },
    "top_risks": {"type": "array", "items": {"type": "string"}},
    "ac_matrix": {"type": "array", "items": {"type": "object"}},
    "findings": {"type": "array", "items": {"type": "object"}},
    "diff": {"type": "object"},
    "coverage": {"type": "array", "items": {"type": "object"}},
    "environment": {"type": "object"},
    "limitations": {"type": "array", "items": {"type": "string"}},
    "links": {"type": "array", "items": {"type": "object"}}
  },
  "$defs": {
    "condition": {
      "type": "object", "additionalProperties": false,
      "required": ["condition_id", "finding_ids", "ac_ids", "owner", "due_at", "exit_criteria", "state"],
      "properties": {
        "condition_id": {"type": "string", "pattern": "^C-[0-9]{3}$"},
        "finding_ids": {"type": "array", "items": {"type": "string", "pattern": "^F-[0-9a-f]{12}$"}},
        "ac_ids": {"type": "array", "items": {"type": "string", "pattern": "^AC-[0-9]+-[0-9]{3}$"}},
        "owner": {"type": "string", "minLength": 1},
        "due_at": {"type": "string", "minLength": 1},
        "exit_criteria": {"type": "string", "minLength": 1},
        "state": {"enum": ["open", "met", "waived"]},
        "waived_by": {"type": "string"},
        "waiver_rationale": {"type": "string"}
      },
      "anyOf": [
        {"properties": {"finding_ids": {"minItems": 1}}},
        {"properties": {"ac_ids": {"minItems": 1}}}
      ],
      "allOf": [
        {
          "if": {"properties": {"state": {"const": "waived"}}, "required": ["state"]},
          "then": {"required": ["waived_by", "waiver_rationale"]}
        }
      ]
    },
    "human_decision": {
      "type": "object", "additionalProperties": false,
      "required": ["decision_id", "question", "options", "recommendation", "decider_role", "due_at", "impact", "status"],
      "properties": {
        "decision_id": {"type": "string", "pattern": "^D-[0-9]{3}$"},
        "question": {"type": "string", "minLength": 1},
        "options": {"type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}},
        "recommendation": {"type": "string", "minLength": 1},
        "decider_role": {"type": "string", "minLength": 1},
        "due_at": {"type": "string", "minLength": 1},
        "impact": {"type": "string", "minLength": 1},
        "status": {"enum": ["pending", "decided"]}
      }
    }
  }
}
```
