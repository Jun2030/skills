# Cumora Requirement Review v6 规范

| 项目 | 内容 |
| --- | --- |
| 适用对象 | Nova、Atlas、Bram、Iris |
| 适用范围 | 群内明确反馈“需求已完成 / 开发完成 + 需求号”，或执行 `/review <需求号...>` 后，对单个或多个需求完成文档质量与代码质量审查，并按执行组合运行 UT 覆盖率与阶段四 TC 真实执行 |
| 报告数据契约 | `report-data.json`（由固定报告模板和渲染脚本消费） |
| 结构化契约 | 字段类型、必填项与条件约束以 `references/schemas/*.schema.json` 为准；业务语义与执行边界以本规范为准 |

本规范是当前唯一审查规范，自包含定义核心审查、UT 覆盖率、TC 真实执行、报告、Runner、发布与完成检查。报告只呈现审查与执行数据，不输出通过 / 不通过结论；最终处置由人判断。

---

## 一、审查边界与原则

### 1.1 审查对象与明确不做的内容

- **文档质量审查**：审查与目标需求关联的源需求文档，以及阶段一至阶段四文档。
- **代码质量审查**：审查与目标需求关联的提交代码及理解这些改动所必需的上下文，按代码实现、接口与链路、模块交互、产品体验四个视角展开。
- **UT 覆盖率与 TC 真实执行**：是核心审查之外的两个独立执行扩展，默认执行，可由用户显式跳过；由 Nova 统一调度的受控执行器完成，不由 Atlas、Bram、Iris 直接执行，也不作为审查问题由 AI 判定通过或不通过。
- **不在范围内**：部署环境核验，以及验收点基线、独立复核、问题状态与生命周期、检查回执、Top 风险、放行条件和自动通过结论。
- **呈现边界**：报告呈现审查事实、执行结果与证据，不给出 AI 总结结论，不替人决定是否接受风险或是否放行。

### 1.2 执行原则

1. **只读审查。** 四角色不修改需求文档、业务代码或开发者工作区；所有审查读取都来自本次核验后建立的只读快照。受控测试环境中的业务测试数据优先复用已有，缺失时经业务 API 逐级造数；除本用例自建对象的终结操作外不删除已有数据；直接写库必须为 0。
2. **先核验，再取数。** 不信任未同步的本地引用或旧报告；远端无法核验时中止，不生成残缺报告。
3. **范围唯一。** 一份报告只使用本次确定的需求集合、文档范围、关联提交和快照 SHA；同一事实不在多处各自计算。
4. **证据可定位。** 每条问题至少有一处文档或代码证据，能回到具体路径和位置；不写无依据的猜测。
5. **四视角覆盖，分工不重复。** 每个范围有明确主审角色；其他角色在阅读判据时发现的问题也可记录，但不组织跨角色复核。
6. **默认全跑，扩展隔离。** `/review` 默认执行四角色审查、UT 覆盖率与阶段四 TC 真实执行。UT 或 TC 失败不阻断核心审查，也不互相阻断；已请求但未完成时不得静默改写成“用户选择未执行”。
7. **模板固定，数据驱动。** Agent 只产出审查数据、阶段四声明式动作与归一化输入；`build-report`、`validate`、`render` 统一计算统计并用固定 v6 模板生成 HTML 与 Markdown。不得手写版式、伪造指标或绕过校验。
8. **人做决定。** 能直接由文档和代码定位的问题正常记录；仅靠材料无法处置、需要确认业务口径、归属或历史数据策略的问题，标记为“需人工决策”。

### 1.3 术语

| 术语 | 含义 |
| --- | --- |
| 需求集合 | 本次一次审查包含的去重、按数值升序排列的需求号列表，可包含 1 到多个需求 |
| `requirement_key` | 需求集合用 `-` 连接形成的稳定标识，例如 `4187-4189` |
| 阶段文档 | 与目标需求关联的阶段一至阶段四文档 |
| 源需求文档 | 被命中的阶段文档通过 `source` 引用、放在 `docs/源需求/` 下的原始需求材料 |
| 关联提交 | 已核验业务仓快照中，标题按数字边界命中目标需求号的非合并提交 |
| 评审问题 | 最终进入报告的文档质量问题或代码质量问题 |
| UT 覆盖率 | 受影响模块完整单测执行得到的行覆盖率、分支覆盖率、单测计数与证据 |
| TC 真实执行 | 按阶段四测试用例文档的全部用例编译声明式计划，并在本地可见 `ego-browser` TaskSpace 中真实执行的结果 |
| 主口径 | `核心指标 · 需求变更` 的行覆盖率与分支覆盖率，用于概览和基线 / 上次对比 |

---

## 二、触发与审查范围

### 2.1 触发与需求号归一化

审查只由以下两类明确信号启动：

1. 命令：`/review 4187`、`/review #4187`、`/review 4187 4201`，以及带执行开关的 `/review 4187 4201 --no-ut`、`/review 4187 4201 --no-tc`、`/review 4187 4201 --no-ut --no-tc`。
2. 群内明确表达“需求已完成 / 开发完成”，并给出至少一个需求号，例如“4187 需求已完成”。

只有需求号、没有完成语义的消息不自动启动。需求号支持带 `#`，统一去重、转为整数表示、按数值升序排列。以下情况先向触发人确认，不得自行猜测：

- 消息中混有日期、订单号、MR 号等数字，无法判断哪些是需求号；
- 缺少需求号，或需求号在当前配置和文档中不存在；
- 同一需求号对应多个无法合并的业务范围。

### 2.2 一次审查对应一个需求集合

- 单个审查任务可以包含 1 个或多个需求号，始终只生成一份报告，不按需求拆成多份重复报告。
- `requirement_key` 使用排序后的需求号组合。`/review 4201 4187 4201` 与 `/review 4187 4201` 属于同一需求集合。
- 同一文档或同一提交同时服务多个需求时只读取、审查一次，并在问题和范围中标注全部涉及需求。
- 报告中的需求维度图表按“主需求归属”处理：每个问题的 `requirements` 升序排列，首个需求为主需求；跨需求问题在按需求统计图里只计入主需求一次，在总问题数、需人工决策数中只算一次，在列表、筛选与详情中显示全部涉及需求。

### 2.3 输入前置条件与失败处理

- 代码仓库与文档仓库使用技能配置中的仓库清单与分支，默认核对 `origin/test`。仓库路径与清单由配置决定，不在每次审查中临时猜测。
- 每个配置仓库都必须完成远端核验并建立只读快照。远端不可达、`fetch` 失败、前后两次远端 SHA 不一致，或快照 SHA 无法确认时，**中止审查并反馈触发人，不生成报告**。
- 目标需求集合在所有代码仓库中没有任何关联提交、完全没有命中的阶段文档，或已被阶段文档引用的源需求文件不存在 / 无法读取时，**中止审查并反馈触发人，不生成空报告或残缺报告**。
- 某些仓库没有目标需求的关联提交属于正常情况，在报告中记为“未变更基线”；需求集合中个别需求没有关联提交也允许，其提交数、文件数显示 0，负责人显示“未指定”。
- 个别阶段文档缺失属于评审对象本身的问题：可以生成报告，并由文档主审角色作为文档问题呈现，写明缺失阶段、检查路径和实际影响。
- 提交中的单元测试或测试脚本计入提交和文件范围；四角色只在测试文件影响生产代码行为或判据理解时将其作为上下文证据，不直接执行测试。UT 扩展按 §7 对受影响模块执行完整单测并采集覆盖率；TC 扩展按 §8 执行阶段四有效文档中的全部用例。
- 某扩展已请求但失败时，按 §11 记录对应扩展状态并保留已有证据，不阻断核心审查和另一个扩展。

### 2.4 端 / 模块与报告落库位置

报告中的“端 / 模块”和仓库存放目录只从命中的阶段文档路径 `docs/<端>/<模块>/...` 推导，不根据仓库名猜业务模块，也不使用源需求路径充当端 / 模块。

- 同一次审查只写一份报告。
- 单个端、单个模块：`<端>/<模块>/`。
- 单个端、多个模块：`<端>/跨模块/`。
- 多个端、单个模块：`跨端/<模块>/`。
- 多个端、多个模块：`跨端/跨模块/`。

“端 / 模块”直接用于报告顶部显示与仓库目录分桶；多个需求取并集，保持去重。

### 2.5 执行组合与跳过状态

| 命令 | 四角色审查 | UT 覆盖率 | TC 真实执行 |
| --- | --- | --- | --- |
| `/review 4187 4201` | 执行 | 执行 | 执行 |
| `/review 4187 4201 --no-ut` | 执行 | 用户选择未执行 | 执行 |
| `/review 4187 4201 --no-tc` | 执行 | 执行 | 用户选择未执行 |
| `/review 4187 4201 --no-ut --no-tc` | 执行 | 用户选择未执行 | 用户选择未执行 |

规则：

- `--no-ut`、`--no-tc` 只在本次 run 生效，不修改用户默认配置。
- 未请求的扩展在 `execution` 中记录 `requested=false`、`status=SKIPPED_BY_USER`：命令行显式关闭时 `requestSource` 为 `command:--no-ut` 或 `command:--no-tc`，配置默认关闭时为 `config:enabledByDefault=false`；对应 `utData` / `tcData` 为 `null`。
- 用户选择未执行时，不生成 `0%`、空图或伪造执行记录；仍显示固定状态面板与跳过参数，报告保持 v6 五章节结构，不降级为只含核心审查的模板。
- UT 与 TC 默认按“先 UT、后 TC”的顺序执行；两者互不阻塞，也不阻断核心审查。
- 已请求但未完成（`PARTIAL`、`FAILED`、`BLOCKED`）不生成覆盖率或通过率主指标，不伪造执行记录；`ut-result.json` / `tc-result.json` 保留顶层 `status`、`message`、`progress`、`finishedAt`，并在 `data` 中保留已脱敏的部分执行证据（无证据时为 `null`）。
- `run-manifest.json` 与 `report-data.json` 的 `execution` 记录 `status`、`message`、`progress` 与可选的 `evidence.summary` / `evidence.evidencePath`，对应 `utData` / `tcData` 为 `null`。
- UT 为 `PARTIAL` / `FAILED` 且各目标模块已有执行结果时，`execution.ut.moduleOutcomes` 可保留逐模块执行明细（含原因分类与参考覆盖率），供报告在“未形成主口径指标”说明下仍按「执行范围与结果」模板渲染逐模块结果；`utData` 必须仍为 `null`（见 §7.4）。
- 中断前已产生的证据文件和摘要继续保留在 run 目录的 `evidence/` 下，不得删除或以 `0%`、空图替代。

---

## 三、四个 Agent 的分工与主流程

### 3.1 角色分工

| 角色 | 文档侧主审范围 | 代码侧视角 | 收口职责 |
| --- | --- | --- | --- |
| **Nova** | 源需求、阶段一、阶段四，以及跨阶段完整性、一致性、可测试性 | 不以代码评审角色另行提出代码问题 | 触发与范围确认、仓库快照、文档定位、任务分发、UT/TC 串行调度、合并去重、数据校验、固定模板渲染与发布 |
| **Atlas** | 阶段三技术方案的技术可行性、接口与数据约束，以及其与源需求和其他阶段的一致性 | 代码实现、接口与链路 | 提供两个代码视角的已查范围和问题 |
| **Bram** | 跨需求、跨模块、跨仓边界，历史数据兼容、迁移回滚与异常场景 | 模块交互 | 补充跨需求与跨模块的文档问题，并完成模块交互代码视角 |
| **Iris** | 阶段二 UI 文档，以及产品交互、文案、权限可见性、体验一致性与可访问性；阶段四中 UI、交互、权限可见性与异常恢复用例的设计覆盖 | 产品体验 | 提供产品体验视角的已查范围和问题 |

协作规则：

- 每个主审范围由对应角色保证查全，并输出实际检查过的文档或视角。
- 其他角色在阅读判据、核对实现时发现的问题同样可以提交，`记录角色` 填实际提出问题或承担主审的角色。
- 不再设置主责 / 复核矩阵，不再安排 P0 / P1 独立复核，也不互相签署结论。
- 所有角色都以结构化数据交接，不以聊天记录代替审查数据；不改写其他角色的原始问题，不修改冻结的输入。
- 同一问题由多个角色在文档视角发现时，只保留一个主维度归属，其他视角记入关联视角或由 Nova 合并。
- 不新增执行角色。Nova 所在技能链路中的受控执行器负责 UT 与 TC 执行，不参与问题判断；Atlas、Bram、Iris 不启动 run、不调用 UT 命令、不操作 `ego-browser`、不创建测试数据。

### 3.2 主流程

1. **确认触发与需求集合。** 解析命令、执行开关或群内完成声明，归一化需求号，确认没有歧义。
2. **核验仓库并建快照。** 对配置仓库执行远端核验、抓取和 detached 只读快照；确认任一步失败即中止。
3. **确定代码范围。** Nova 在本次新建的 run 中仅启动一次 `scan`，自动固定关联提交与变更文件。扫描成功后直接进入文档定位，无需人工确认提交归属。
4. **定位文档与源需求。** 在文档仓库快照中查阶段一至阶段四，读取 `source` 引用并读取源需求，固定文档范围与端 / 模块。
5. **分派并完成核心审查。** Nova 将需求集合、代码范围、文档范围、源需求内容、快照位置和统一规则交给四个角色；各角色按主审范围独立审查并输出“已检查范围 + 问题列表”。
6. **串行执行扩展。** 根据 `manifest.execution` 依次执行已请求的 UT 与 TC；阶段四准入、动作编译、受控执行与证据留存分别遵循 §7、§8。扩展失败按 §11 隔离，不改写成用户跳过。
7. **合并去重与收口数据。** Nova 合并问题、统一编号，读取归一化执行结果，由 `build-report` 统一计算负责人、统计、基线 / 上次对比与 `report-data.json`。
8. **校验、渲染与发布。** 脚本校验数据后用固定模板生成 HTML 与 Markdown；HTML、数据与证据写入文档仓库，Markdown 更新 Cumora 云文档，并核验发布结果。

---

## 四、文档质量审查

### 4.1 文档定位

文档范围从文档仓库的只读快照中获取：

1. 查找 `docs/` 下阶段文档，排除 `docs/_meta/`、`docs/源需求/`、`docs/审查报告/`。
2. 解析 Markdown 文件开头首个 YAML front-matter 的 `requirements`，与目标需求集合有交集的文件纳入阶段文档范围；`requirements` 是归属唯一依据，不凭文件名覆盖。命中后保留文档的完整需求号，不裁剪为本次目标需求子集。
3. 只纳入阶段一至阶段四。阶段五至阶段七不纳入文档质量审查，也不作为本次评审范围的组成。
4. 同一需求、同一阶段出现多份命中文件时全部保留，不擅自挑选；由文档主审角色判断是否需要作为文档问题记录。
5. 文件名带需求号但 `requirements` 缺失、占位或与实际不符，且影响本次范围判断时，按文档问题记录并给出路径证据。

报告中的阶段显示值为：`阶段一-需求澄清`、`阶段二-UI设计`、`阶段三-技术方案`、`阶段四-测试用例`。文档问题还可以使用 `源需求` 与 `跨阶段`。

### 4.2 源需求文档

- 收集所有命中阶段文档的 `source` 引用，按路径去重，形成本次源需求文档范围。一个源需求文档被多份阶段文档引用时，其 `requirements` 取引用它的阶段文档需求并集，同样保留其中的跨需求号。
- `source` 兼容正反斜杠，解析结果必须在快照内。`docs/` 开头的路径只从仓库根目录解析，`./` 和 `../` 开头的路径只从阶段文档所在目录解析。其他带目录的引用按仓库根目录、阶段文档所在目录、`docs/源需求/` 的顺序查找完整相对路径，禁止丢弃目录改查同名文件。纯文件名优先查 `docs/源需求/`，再查仓库根目录和阶段文档所在目录。
- `index-docs` 开始时将文档索引置为 `pending`。全部引用解析成功后才写入 `ok`，供 `source-text` 按索引提取正文和后续报告命令使用。
- 源需求文档必须真实读取正文、标题层级、表格和关键条款；docx、PDF 按实际内容解析，不按文件标题猜测内容。
- 引用证据写清文件名与章节、页码或段落位置。
- 被引用的源需求文件缺失或无法读取时中止审查，不生成无源可查的残缺报告。

### 4.3 文档审查重点

| 角色 | 必查重点 |
| --- | --- |
| **Nova** | 源需求要点是否完整进入阶段一；阶段一、阶段四是否清楚、可执行、可验收；阶段之间对范围、规则、预期结果是否一致；阶段四作为测试设计文档是否完整、可复现、断言可观察。Nova 在文档审查中只评价设计质量与记录文档问题，不把运行期执行结果写入问题列表 |
| **Atlas** | 阶段三的接口、字段、数据、事务、权限、性能、兼容与回滚约束是否可实施；技术方案与源需求、阶段一是否一致；实现阶段是否具备明确判据 |
| **Bram** | 跨需求、跨模块、跨仓依赖是否识别；接口、事件、消息、缓存、工作流和数据契约变化是否说明清楚；历史数据、迁移、灰度与回滚是否有口径；异常、边界、权限和并发场景是否明确 |
| **Iris** | 阶段二及产品体验相关内容的信息架构、导航、状态、文案、权限可见性、多端适配、可访问性、国际化与破坏性操作是否符合体验一致性要求 |

阶段四文档是否满足 TC 执行准入，按 §8.1 单独校验；文档审查与执行准入互不替代。阶段四文档不合格时，文档问题仍按本节记录，TC 扩展单独记为 `BLOCKED` / `DOC_SCHEMA_INVALID`。

### 4.4 文档问题的区域归属

- 源需求与阶段文档矛盾、阶段之间互相矛盾、同一规范下表述不清或遗漏：记为**文档问题**。
- 实现偏离明确、已统一的源需求或阶段判据：记为**代码问题**。
- 文档本身没有定义、两个口径都说得通、需要确认业务归属或历史数据策略后才能判断：记为**文档问题**，并将 `需人工决策` 设为是。
- 一个问题涉及多个需求时，在 `requirements` 中列出全部实际受影响需求，不把同一问题复制成多条。

---

## 五、代码质量审查

### 5.1 只读快照与关联提交

- 对配置的代码仓库和文档仓库，先读取远端 `refs/heads/test` 的观察值 A，执行 `fetch` 后再次读取观察值 B，确认 A = B = 实际抓取的 `fetched_sha`，再从该 SHA 建立独立 detached 只读 worktree。两步不一致时最多重试一次，仍不一致即中止。
- 代码提交搜索只在已核验的代码仓库快照中进行。默认代码仓库为 `recircle-business-mobile`、`recircle-platform-front`、`recircle-platform`、`recircle-workflow`；`sekeuitest` 作为文档与报告仓库，不作为业务代码提交来源。
- 只按非合并提交的标题匹配目标需求号。按数字边界匹配 `4187` 或 `#4187`，排除 `14187`、`41870` 与 MR 编号 `!4187`。
- 同一标题命中多个目标需求号时，提交同时归属这些需求。正文中的其他需求号不扩展归属。
- 最早需求提交的父提交到 HEAD 的区间不能自动当作需求范围；区间内文件只能作为理解上下文，不能自动计入本次变更文件数或问题范围。
- 仅正文命中、后续改动同一文件但标题未命中、合并提交只在扫描结果中保留作上下文。不得依据人工确认、文件重叠或 AI 推断纳入提交、文件、负责人或 UT 范围。
- 已纳入的提交若包含测试文件，文件计入提交和变更范围，并作为 UT 需求变更覆盖口径的输入；四角色只按 §2.3 将其作为理解生产行为的上下文，不直接运行测试或把测试运行指标写入问题数据。

### 5.2 范围统计口径

- 顶部“提交数”是本次所有纳入提交按提交 SHA 去重后的总数；“文件数”是本次所有纳入提交涉及的文件按 `仓库 + 路径` 去重后的总数。
- 每个需求的提交数、文件数、提交人、涉及仓库按该需求关联的提交分别统计。同一提交或文件服务多个需求时，在各需求下分别计入，因此各需求之和可能大于顶部去重总数。
- 提交人取纳入提交的 Git 作者显示名，去重后按首次提交出现顺序排列。一个需求只有一名提交人时负责人就是该人；有多名真实提交人时全部显示，用 ` / ` 连接；没有关联提交时显示“未指定”。
- 涉及仓库只统计该需求有纳入提交的仓库；没有提交的配置仓库在报告“仓库与快照”中作为未变更基线保留。
- 上下文文件只用于理解调用链、数据表、配置、测试行为或兼容关系，不计入变更文件统计；问题证据可以引用上下文位置。

### 5.3 四个代码视角与主审角色

代码质量问题必须且只能有一个主视角，取值为：

- **代码实现**：Atlas 主审。
- **接口与链路**：Atlas 主审。
- **模块交互**：Bram 主审。
- **产品体验**：Iris 主审。

一个问题能从多个视角理解时，主视角填最直接发现根因或最适合承接修复的视角，其他视角填入 `关联视角`。`关联视角` 只能使用上述四个名称，不包含主视角。

### 5.4 各视角检查重点

**代码实现**

- 主流程、分支、空值、边界、默认值和异常处理是否正确。
- 数据类型、精度、单位、时区、四舍五入、溢出和空字符串处理是否可靠。
- 并发、重复提交、幂等、锁、事务边界和失败回滚是否安全。
- 鉴权、越权、注入、敏感数据、日志脱敏等安全底线是否满足。
- 明显性能问题与可维护性问题，如循环查询、大对象、重复实现、误导注释、吞异常和魔法值。

**接口与链路**

- 沿“页面 / 组件 → API → Controller → Service → Mapper / SQL → 表 / 外部服务”核对真实链路。
- 接口路径、方法、请求响应字段、必填、长度、枚举、格式和越界校验是否与阶段三一致。
- 鉴权、角色与数据范围、租户隔离、字段权限是否在入口和查询条件中落实。
- 事务、错误码与提示、超时、重试、降级、幂等、分页、排序、导出和大批量处理是否闭环。
- 时间、金额、数量精度、文件上传下载、审计日志和失败路径是否可靠。

**模块交互**

- 需求间、模块间、跨仓的接口、事件、消息、数据契约、缓存、定时任务和工作流变化是否被识别，调用方是否完整。
- 是否有跨仓版本依赖、同步发布要求、功能开关、灰度、降级和可执行回滚路径。
- 历史数据是否兼容，迁移脚本、默认值、空值、脏数据、字段长度和精度是否有处理方案。
- 删除、归档、恢复、重跑和补偿是否影响其他模块或关联需求。
- 跨端行为是否一致，关联模块的回归影响面是否明确。

**产品体验**

- 信息架构、入口、导航、返回路径和页面间流转是否一致。
- 加载、空态、错误、无权限、超时、重试、成功反馈和异常恢复是否完整。
- 按钮、提示、确认、错误信息等文案是否明确、一致、可操作。
- 不同角色的入口、按钮、字段可见性和多端适配是否合理；可访问性、国际化与格式展示是否符合约束。
- 破坏性操作是否有二次确认、恢复路径，关键状态是否不只依靠颜色表达。

---

## 六、问题记录口径

### 6.1 问题字段

所有最终问题使用同一结构，字段如下：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `id` | 是 | 报告内编号；文档问题 `DOC-01…`，代码问题 `CODE-01…`，各自从 01 开始，至少两位补零；只在单份报告内有效，不承诺跨轮稳定 |
| `area` | 是 | `doc` 表示文档质量，`code` 表示代码质量 |
| `severity` | 是 | `P0` / `P1` / `P2` / `P3` |
| `needsDecision` | 是 | 布尔值，表示是否需要人工决策；同时决定 AI 提示词采用“直接修复”还是“先分析并等待确认”的处理方式 |
| `requirements` | 是 | 实际受影响需求号数组，非空、升序、去重；首个元素为主需求 |
| `title` | 是 | 一句话说明问题，不写泛泛的“建议优化” |
| `description` | 是 | 说明问题事实、位置和触发条件 |
| `impact` | 是 | 说明对需求、开发、测试、用户、数据、权限、发布或维护的实际影响 |
| `recommendation` | 是 | 可执行的修复建议或下一步确认动作 |
| `fixPlan` | 是 | 面向开发者 AI 的具体处理方案，写清怎么改；用于 AI 提示词的“处理方案”部分 |
| `acceptance` | 是 | 至少一条可观察、可验证的验收标准字符串数组；用于 AI 提示词的“验收标准”部分 |
| `recorder` | 是 | 记录角色，取 `Nova` / `Atlas` / `Bram` / `Iris` |
| `dimensions` | 是 | 1–2 个审查维度，取值见 §6.6 |
| `evidence` | 是 | 至少一条证据对象 `{ref, quote}`，见 §6.2 |
| `stage` | 文档问题必填 | `源需求` / `阶段一-需求澄清` / `阶段二-UI设计` / `阶段三-技术方案` / `阶段四-测试用例` / `跨阶段` |
| `evidenceLevel` | 文档问题必填 | `E1` / `E2` / `E3` / `E4` |
| `perspective` | 代码问题必填 | `代码实现` / `接口与链路` / `模块交互` / `产品体验` |
| `repo` | 代码问题必填 | 问题所在或最适合承接修复的主仓库名；跨仓问题在证据中同时引用其他仓库 |
| `relatedPerspectives` | 代码问题可选 | 其他相关代码视角数组，可为空；不得包含主视角 |

问题中不保存负责人、证据状态、复核状态、生命周期、置信度、稳定指纹或 AC 编号。负责人由需求到提交人的映射自动计算；报告不呈现上述状态字段。`recommendation` 保持为问题详情中的“建议动作”；`fixPlan`、`acceptance` 是用于生成 AI 提示词的新增字段，不替代“建议动作”。

### 6.2 证据

每条问题的 `evidence` 至少包含一项，每项为 `{ref, quote}`：

- **代码证据**：`ref` 写 `<仓库>@<快照SHA>:<仓库相对路径>:<行号或行范围>`（如 `recircle-platform@b6470ca480b0:recircle-mes/src/main/java/App.java:120-128`），只引用本次快照内的代码文件；`quote` 引用该连续行范围内最小必要代码、关键 SQL、配置或注释。
- **文档证据 `ref` 格式**：路径部分必须是仓库相对路径（不带 `:行号` 时也可单独使用），定位部分支持以下写法：
  - `docs/.../文档.md`（全文精确匹配）；
  - `docs/.../文档.md:行号` 或 `docs/.../文档.md:起始行-结束行`；
  - `docs/.../文档.md#章节标题`（支持 `#1.2 标题`、多级 `一级 › 二级`、或 `#用例清单 TC-007` / `#TC-007` 等定位提示）；
  - `docs/.../文档.md#章节标题:行号[-结束行]`。
  行号与 `#fragment` 作为**优先定位提示**：校验器先在定位区匹配，定位区未命中时会回退到全文精确匹配 `quote`；全文也找不到才报错，并附 `closest match` 最接近原文片段供修正。
- **文档证据允许范围**：默认仅允许 `docs-index.json` 的 `documents` 与 `source_documents`（含 `.md`、`.docx`、`.pdf`），另额外允许阶段四执行规范 `docs/_meta/STAGE4_TEST_CASE_SPEC.md`、`docs/_meta/STAGE4_TEST_CASE_TEMPLATE.md` 以及本次 `manifest.stage4_spec_path` 或配置 `execution.tc.stage4Spec` 指定的 `docs/` 路径。这些额外规范文件只作证据引用白名单，**不计入**报告 `documents` / 阶段文档统计；其他 `docs/_meta/` 文件未列入 `docs-index` 时不得作为证据 `ref`。
- **`.docx` / `.pdf` 源需求证据**：不得把二进制当 UTF-8 文本读取。校验器优先读取本次 run 的 `logs/source-text/index.json` 提取文本（路径必须位于 run 目录内），无索引或索引未命中时调用解析器直接提取段落/表格文本行；`.docx` 的引文按提取后的段落文本或表格行（`单元格1 | 单元格2`）逐字复制。含源需求证据的运行必须先成功执行 `source-text`。
- **`quote` 必须连续逐字复制**：`quote` 必须是目标原文中**连续、完整、逐字**的子串（仅允许首尾/空白折叠）。禁止用 `...`、`…`、`……` 省略中间内容，禁止改写、总结、拼接不连续片段或跨表格单元格自行补连接符（表格单元格分隔使用提取文本中的 ` | `）。校验器支持展示等价归一化：忽略 `**`、`__`、反引号，`<br>` 视为空格，`\|` 视为 `|`；除上述展示标记等价外不允许任何字面差异。代码中合法的展开运算符（如 `...QUERY_INPUT`）原样复制即可，不会被一刀切拒绝。
- **跨类型证据**：文档与代码对照导致的问题，可在同一问题的 `evidence` 中同时放文档证据和代码证据。
- 证据必须能在本次只读快照中定位；不得引用未同步的本地分支或凭据。令牌、密码、Cookie、连接串、手机号等个人敏感信息必须替换为 `[REDACTED]` 或省略，不得进入报告。
- 问题只有一个现象、无法定位到具体位置时，不作为正式问题提交；应先补充证据，仍无法定位则按 §2.3 中止并向触发人反馈。
- 分派与合并阶段应先运行 `python scripts/review_runner.py validate --run <run-dir> --issues <角色JSON或merged-issues.json> --json` 做证据预检，及时按 `closest match` 修正原文引文，再进入 `build-report`。

### 6.3 严重级别

严重级别描述潜在影响，不按发现难度、修复成本或 AI 的把握程度定级，也不等于是否放行。

| 级别 | 显示名 | 判定口径 |
| --- | --- | --- |
| `P0` | 严重 | 数据丢失或泄露、安全越权、核心流程不可用且无绕行、核心需求或验收点缺失或矛盾导致无法实现或验收 |
| `P1` | 较高 | 主要功能错误、重要流程或验收点缺失、权限风险、明显的性能、稳定性或兼容性风险 |
| `P2` | 一般 | 一般边界与异常问题、非功能或体验一致性问题、可维护性或可测试性问题 |
| `P3` | 建议 | 文案、格式、命名等低风险优化 |

### 6.4 文档证据等级

只有文档质量问题填写证据等级；代码质量问题不填。证据等级说明依据来源，不替代严重级别。

| 等级 | 判定口径 |
| --- | --- |
| `E1` | 源需求原文，或带批准记录的需求变更，可直接确认需求口径或问题 |
| `E2` | 阶段文档交叉引用，或带批准记录的澄清，可判断矛盾或遗漏 |
| `E3` | 项目规范、设计系统或接口约定，可判断规范违背 |
| `E4` | 基于产品或业务经验的判断，仅作为改进建议 |

`E4` 表示经验性改进建议，不等同于客观缺陷；不得表述为已证实的事实缺陷。

### 6.5 需人工决策

`needsDecision` 只表示这个问题能否仅靠已给文档和代码直接处置：

- **是**：仅靠文档和代码不能直接处置，需要人工确认业务口径、归属或历史数据策略。
- **否**：依据已可直接定位，按问题本身处理即可。

该字段与严重级别、证据等级相互独立，只说明是否需要人工决策。

### 6.6 审查维度

每个问题标注 1–2 个维度，只能从对应区域词表取值，不自行造词。

**文档质量**

`需求完整性`、`口径一致性`、`可测试性`、`异常与边界`、`权限与数据`、`非功能要求`、`UI 与交互`、`测试设计`、`版本与追溯`

**代码质量**

`正确性`、`数据与精度`、`并发与事务`、`安全与权限`、`性能与稳定性`、`接口契约`、`兼容与回滚`、`异常态`、`文案与交互`、`可维护性`、`可测试性`

### 6.7 合并、去重与编号

- 同一区域内根因相同、且受影响需求有交集的问题，由 Nova 合并为一条：需求取并集并升序，维度取有代表性的 1–2 项，证据取并集并按 `ref + quote` 去重。
- 合并时严重级别取原问题中的最高值，不静默降级；`needsDecision` 只要有一个来源为是则取是；`recorder` 保留主要发现角色。
- `recommendation`、`fixPlan`、`acceptance` 以主记录角色内容为基础，吸收其他来源中不冲突的具体步骤和验收项并按条去重；合并后只能保留一套相互一致的方案与验收标准。
- 代码问题合并时保留最直接的主视角，其他视角并入 `relatedPerspectives` 并去重；文档问题与代码问题不跨区域合并。
- 合并后的最终问题由 Nova 按区域独立编号，编号发布后在本次报告内固定。报告展示顺序由固定渲染器按严重级别、是否需人工决策、编号统一排序，Agent 不手工调整。

### 6.8 AI 处理提示词

- 每条问题详情在“证据与引用”之后提供 AI 提示词：`needsDecision=false` 时标题为“AI 修复提示词”，`needsDecision=true` 时标题为“AI 决策辅助修复提示词”。
- 提示词由固定渲染器根据问题字段实时生成，不单独存字段，也不额外调用 AI；`recommendation` 仍只作为详情的“建议动作”，不用于拼接提示词。
- 提示词开头只使用以下固定动作句，之后只包含“现状问题 / 处理方案 / 验收标准”三部分，不添加编号、需求、严重级别、负责人、维度、阶段或视角、影响、角色设定、输出格式或结尾套话：

```text
需人工决策=否：
请修复以下审查问题。先核对问题证据在当前代码或文档中仍然成立，再按处理方案修改：

需人工决策=是：
请先协助分析以下审查问题。在我明确确认处理方案前，不要修改任何文件：
```

- **现状问题**：由 `title`、`description` 以及每条 `evidence` 的 `ref + quote` 组成，保留证据位置与必要原文。
- **处理方案**：直接写入 `fixPlan`。`需人工决策=否` 时写具体修改步骤和必要范围约束；`需人工决策=是` 时写查证、可选方案、影响对比、推荐意见与待确认事项，并说明人工选定方案后再实施或选择不修改。
- **验收标准**：按 `acceptance` 数组逐条输出，每条必须可观察、可验证；涉及人工决策时，第一条验收确认前不改文件并给出待确认问题，后续验收人工选定方案后的结果。
- HTML 中提示词正文默认折叠，提供“查看完整提示词”和“复制提示词”按钮；复制内容为完整提示词且不依赖展开状态。复制失败时不得显示成功状态，应自动展开并选中提示词供手动复制。Markdown 中用同一标题和代码块展示完全一致的提示词。

---

## 七、UT 覆盖率

### 7.1 执行范围

- 依据 `change-set.json` 中受影响仓库及模块确定 UT 执行范围。
- 对受影响模块 / 业务仓执行完整单元测试集，不沿用“只跑本次变更单测文件”的近端范围。
- 每个业务仓读取其 `.quality/unit-test.yaml` 契约，使用能产出覆盖率报告的模式或等价命令。
- 同时采集：
  - 需求变更代码的行覆盖率与分支覆盖率；
  - 受影响模块的整模块行覆盖率与分支覆盖率；
  - 单测总数、通过数、失败数、耗时、执行命令 / 记录与报告路径。
- 没有可统计行或分支时，覆盖率为 `null`，显示“无可统计代码”，不得显示 `0%`。
- 单测断言失败但测试命令完整结束时，模块执行状态仍可为 `COMPLETED`；失败数量与失败模块保留在结果中，不形成需求级“通过 / 不通过”结论。
- 测试命令未完整结束、报告缺失或解析失败时，UT 扩展状态为 `PARTIAL`、`FAILED` 或 `BLOCKED`，不生成主口径指标。
- 覆盖率报告遗漏任一含需求变更的生产文件（JaCoCo 与 Istanbul 同口径）视为覆盖率报告不完整，按 `PARTIAL` / `FAILED` 处理，不得静默剔除该文件的变更行。
- **Maven 多模块依赖与编码**：Java 目标模块非根模块（`module != "."`）且命令含 `-pl` 时，执行器自动补齐 `-am`（`--also-make` 已存在则不重复添加），在同一 reactor 内构建依赖模块（如 `recircle-common` / `common.api`），避免本地未 `install` 依赖时出现 `找不到符号`；注入 `MAVEN_OPTS` `-Dfile.encoding=UTF-8`，子进程日志按行 UTF-8 → GBK 回退解码，避免中文错误信息乱码。
- **Web 依赖只读链接复用（不自动 install）**：Web 快照缺少 `node_modules` 时，若源仓库存在 `node_modules`、锁文件（`pnpm-lock.yaml` / `package-lock.json` / `yarn.lock`）与快照 SHA-256 完全一致、且脚本声明 `vitest` 时源 `.bin/vitest`（或 `vitest.CMD`）存在，则在快照中创建目录 junction / symlink 指向源 `node_modules`（只读使用，不执行 `pnpm install` / `npm install` 修改源仓库），并在 `finally` 中**只摘除链接本身**（Windows `os.rmdir`），严禁递归删除链接目标。锁文件不一致或源依赖不完整时不复用，按 `MISSING_DEPENDENCY` 失败分类并给出说明。由于 Vitest 0.34 `run()` 结束时会向 `cache.dir/results.json`（默认 `node_modules/.vitest/results.json`）写结果缓存，junction 复用源 `node_modules` 时原样执行自动套一层仅重定向 `cacheDir`/`test.cache.dir` 到系统 Temp 的临时 wrapper（原 `cache: false` 保持 `false`），结束后清理，严禁写源仓缓存。
- **Web Vitest 直调 Node（不经 `pnpm` / `.bin/*.cmd`）**：Web 目标证据命令含 `vitest` 时，执行器解析契约命令参数，直接以 `node <快照>/node_modules/vitest/vitest.mjs run ...` 执行，设置 `CI=true`、置空 `NODE_PATH`，不经过 `pnpm run`、不加载 `.bin/vitest.CMD` 中写死源仓绝对路径的 `NODE_PATH`，避免触发包管理器版本切换、自动依赖检查或并发改写源仓库 `node_modules`。
- **Web 原样优先与隔离参考覆盖率**：第一次执行严格使用仓库原 `vitest.config.*`（不注入 `reportOnFailure`），其产出的 `junit.xml` 为唯一原样测试计数来源（解析后先暂存副本，不受后续参考重跑影响）；若原配置未生成覆盖率报告且未超时，执行器在系统临时目录写 wrapper 配置（导入原配置并合并 `coverage.enabled=true`、`coverage.reportOnFailure=true`、独立 `reportsDirectory`、独立 `outputFile.junit`、`cacheDir` 与 `test.cache.dir`），在同一快照再跑一次参考覆盖率（命令剥离 `--coverage` 与 `--outputFile*` 以避免 Vitest 0.34 CAC 布尔参数与点号参数冲突及路径覆盖，必要时以 `--coverage.enabled` 开启覆盖率）。参考覆盖率只写入 `moduleOutcomes[].referenceActual`（并在 `message` 中同步说明口径限制，V8 provider 下注明“V8 分支为块计数口径”），证据存放在该模块证据目录的 `reference/` 子目录（含 `run.log`、`command.json`、`summary.json`（含参考测试计数及 `failedTestsMatchOriginal` 一致性标记）以及仅保留变更生产文件的精简 `coverage-final.json`；不重复复制参考 JUnit 全文）；**不覆盖原样 `junit.xml`、不写入契约原覆盖率路径、不改变 `actual=null` 与 `utData=null` 的主口径约束**。仅对 Vitest Web 目标启用直调与参考重跑，非 Vitest Web 目标保持契约原命令。
- **JUnit 解析异常兜底**：JUnit XML 缺失、为 0 字节、XML 截断或计数不一致时，执行器捕获解析异常并照常落盘 `run.log`、`command.json`、`summary.json`（及异常报告原文），再抛出带 `evidencePath` 的错误，不得静默丢失执行日志。

### 7.2 主口径与参考口径

- 核心指标只突出 `核心指标 · 需求变更` 的行覆盖率与分支覆盖率。
- 需求变更行 / 分支覆盖率与整模块行 / 分支覆盖率并列放在“执行范围与结果”表格内，前者对应主口径的分模块明细，后者作为执行完整性参考，均不替代核心指标卡。
- 不展示独立的“参考覆盖率明细（实际执行范围）”模块。

### 7.3 基线与上次

- **基线**：与本次 `scopeKey` 一致的历史 v6 执行中最早一次的主口径结果。
- **上次**：与本次 `scopeKey` 一致的历史 v6 执行中最近一次的主口径结果。
- 历史只读取已发布到 `sekeuitest` 报告目录中的 `*-data/report-data.json`；同一需求集合、`execution.ut.status=COMPLETED` 且具备完整 `utData` 的记录才算一次有效 v6 执行。
- `scopeKey` 由需求集合、端 / 模块范围与 UT 执行模块集合生成规范哈希；仅 `scopeKey` 与本次一致的历史记录参与基线与上次计算，范围不一致的记录不参与对比，无同范围历史时对应项不显示。
- 没有对应历史时不显示该项；不得用改动前仓库覆盖率、手工填写的目标值或其他需求的记录代替。
- 对比文案固定使用 `%`：
  - `较基线 +3.4%`
  - `较上次 +2.3%`
- 对比项后的 `?` 图标悬浮说明固定为：
  - `较基线是指这批需求对比首次跑完的覆盖率。`
  - `较上次是指这批需求对比上次跑完的覆盖率。`
- 存在历史记录时，说明文案可追加首次 / 上次记录的 run-id 与完成时间。

### 7.4 归一化结果文件

UT 执行完成后，执行器先写入 `<run-dir>/ut-result.json`（以下是 `build-report` 注入 `runId`、`scopeKey`、`comparison` 前的原始结果）：

```json
{
  "status": "COMPLETED",
  "message": "",
  "progress": {"completed": 2, "total": 2},
  "finishedAt": "2026-12-22 16:30",
  "data": {
    "finishedAt": "2026-12-22 16:30",
    "aggregate": {
      "lineCovered": 201,
      "lineTotal": 240,
      "lineRate": 83.8,
      "branchCovered": 133,
      "branchTotal": 188,
      "branchRate": 70.7,
      "testsTotal": 1696,
      "testsPassed": 1688,
      "testsFailed": 8,
      "duration": "09:00"
    },
    "modules": [
      {
        "name": "recircle-platform",
        "sublabel": "仓储管理",
        "status": "COMPLETED",
        "record": "ut-recircle-platform-01",
        "evidencePath": ".data/evidence/ut/20261222-163654-abcdef0/recircle-platform/",
        "changed": {
          "lineCovered": 201,
          "lineTotal": 240,
          "lineRate": 83.8,
          "branchCovered": 133,
          "branchTotal": 188,
          "branchRate": 70.7
        },
        "actual": {
          "lineCovered": 201,
          "lineTotal": 240,
          "lineRate": 83.8,
          "branchCovered": 133,
          "branchTotal": 188,
          "branchRate": 70.7
        },
        "tests": {
          "total": 1696,
          "passed": 1688,
          "failed": 8,
          "duration": "09:00"
        },
        "failures": "8 项失败：入库导入测试 5 项、异常单服务测试 3 项"
      }
    ]
  }
}
```

`runId`、`scopeKey`、`comparison` 由 Runner 权威写入：

- `runId` 取本次 run-id；
- `scopeKey` 由需求、文档范围与模块集合计算；
- `comparison` 由 Runner 扫描已发布报告计算。

非 `COMPLETED` 状态（`PARTIAL`、`FAILED`、`BLOCKED`）下，`ut-result.json` 保留顶层 `status`、`message`、`progress`、`finishedAt`；若已有模块完成，`data` 保留这些模块的脱敏执行记录与测试计数，否则为 `null`。`report-data.json` 的 `execution.ut` 记录 `status`、`message`、`progress`，并可用 `evidence.summary` / `evidence.evidencePath` 指向保留的证据，`utData` 仍为 `null`，不生成覆盖率主指标。`SKIPPED_BY_USER` 沿用 §2.5，不生成结果文件。执行失败前写入 `evidence/ut/` 的日志、命令记录与 `summary.json` 等证据继续保留，不删除或伪造覆盖率。

**模块执行明细 `moduleOutcomes`**：

- `ut-result.json` 在 `PARTIAL` / `FAILED` 时额外返回顶层 `moduleOutcomes` 数组，覆盖每个已尝试的目标模块（含成功与失败模块）；`build-report` 将其归一化写入 `report-data.json` 的 `execution.ut.moduleOutcomes`（仅 `execution.ut.status` 为 `PARTIAL` 或 `FAILED` 时允许存在，`execution.tc` 与 `COMPLETED` 状态均不允许）。对 `status=COMPLETED` 的条目，`build-report` 从 `ut-result.json` 的 `data.modules`（按模块名匹配）补充展示字段：`sublabel`（Web/Java 与执行范围说明）、`record`（执行记录编号）、`changed`（需求变更行/分支覆盖计数对象，与 `actual` 同结构）与 `failures`（单测失败摘要）；原始 `moduleOutcomes` 已带同名字段时以原始值为准。
- 每项字段固定为：`name`（模块名，唯一）、`status`（`COMPLETED` 或 `FAILED`）、`category`（`COMPLETED` 时固定为 `COMPLETED`；`FAILED` 时取 `MISSING_TOOL` / `MISSING_DEPENDENCY` / `COMPILE_FAILED` / `TIMED_OUT` / `COMMAND_FAILED` / `COVERAGE_REPORT_MISSING` / `COVERAGE_REPORT_INVALID`）、`evidencePath`（`.data/evidence/ut/<run-id>/.../` 或空字符串）、`actual`（已完成模块为整模块行/分支覆盖计数与比率对象，失败模块为 `null`）、`tests`（已完成模块为 `{total, passed, failed, duration}`；失败模块若已解析到有效 JUnit 计数——如单测有失败且未生成覆盖率报告——保留该测试计数并在表中展示，否则为 `null`）、`message`（失败原因摘要与参考口径说明；失败时非空，成功时可为空串），以及可选 `referenceActual`（仅 `FAILED` 模块可携带，为失败现场隔离参考重跑测得的整模块行/分支覆盖计数对象或 `null`；`COMPLETED` 模块不允许非空 `referenceActual`）。
- 失败分类口径：`MISSING_TOOL` 表示测试命令本身找不到；`MISSING_DEPENDENCY` 表示 `vitest is not recognized`、`Cannot find module` / `MODULE_NOT_FOUND`、锁文件或源 `node_modules` 不满足复用条件等依赖未就绪；`COMPILE_FAILED` 表示 `COMPILATION ERROR`、`找不到符号`、`程序包...不存在` 等编译/依赖符号失败；`TIMED_OUT` 表示超时；`COMMAND_FAILED` 表示其他异常退出；`COVERAGE_REPORT_MISSING` 表示单测已产出有效 JUnit 结果，但覆盖率报告文件未生成（例如存在失败用例且仓库 `reportOnFailure` 为默认 `false`）；`COVERAGE_REPORT_INVALID` 表示覆盖率报告文件存在但损坏、不可解析、结构无效或遗漏含需求变更的生产文件。分类为 `COVERAGE_REPORT_MISSING` 时，`message` 必须前置给出已解析的单测通过/失败/总数，不得只写“未生成覆盖率报告”掩盖测试已执行且存在失败的事实。
- 失败摘要优先截取高信号根因行（如 `找不到符号` / `程序包...不存在` / `vitest is not recognized` / `Cannot find module`），忽略 `[Help 1]`、`cwiki.apache.org`、堆栈尾巴等噪音，不得只截取最后一行无意义报错。
- 渲染器在 `PARTIAL` / `FAILED` 状态面板下方仍按 §9.4 的「执行范围与结果」模板渲染（标题、说明样式、汇总卡、10 列表头与列顺序与 `COMPLETED` 模板一致，Markdown 与 HTML 同源一致）：已完成模块展示实际结果（含 `changed` 变更行/分支覆盖率、执行记录、整模块覆盖率、单测计数、耗时与「已完成」状态），未完成模块在状态列显示失败分类标签、其余不可得字段显示 `—`，并在表下追加「单测失败 N 项」与「未完成模块 N 个：模块（原因分类）：原因」说明；带 `*` 的 `referenceActual` 保留参考重跑脚注。汇总卡「模块数」为逐模块条目总数、「单测数/失败数/总耗时」按带 `tests` 计数的条目合计。`utData` 保持 `null`，核心指标卡、覆盖率图表、基线/上次对比与跨模块覆盖率合计均不生成。
- `validate --run` / `render` / `publish` 会把 `moduleOutcomes` 与 `<run-dir>/ut-result.json` 及非空 `evidencePath` 下的 `summary.json`（已完成模块核对 `actual`、`changed`（如携带）与 `tests`；失败模块若携带非空 `tests` 核对 `tests`、非空 `referenceActual` 核对 `referenceActual`）交叉核对，手改或伪造明细将被拒绝。

`build-report` 会把原始结果归一化为最终 `report-data.json` 的 `utData`，并注入 `runId`、`scopeKey`、`comparison`；最终 `utData` 的完整字段与校验规则以 `references/schemas/report-data.schema.json` 为准。`ut-result.json` 本身是报告收口前的执行结果输入，不直接作为 `utData` 校验。

---

## 八、阶段四 TC 真实执行

### 8.1 阶段四测试用例文档准入

TC 执行前，Nova 在本次 `sekeuitest` 快照中定位目标需求的全部阶段四文档，并逐份按以下权威规范校验：

- `docs/_meta/STAGE4_TEST_CASE_SPEC.md`
- `docs/_meta/STAGE4_TEST_CASE_TEMPLATE.md`

至少核验：

- front-matter、固定标题与版本变更日志存在且格式有效；
- 版本日志按 `Vx.y.z`、更新时间、新增 / 修改 / 删除数量记录；
- “用例清单”存在且严格为规定的 9 列及顺序；
- `用例编号` 在单份阶段四文档内唯一并符合 `TC-NNN`；不同阶段四文档允许使用相同 `TC-NNN`，用例唯一身份为 `(documentPath, TC-NNN)`；
- 用例优先级只接受 `P0`、`P1`、`P2`；`P3` 仅用于历史报告兼容，不得由新阶段四文档产生；
- 单元格非空、换行仅使用小写 `<br>`、步骤 / 预期为有序列表；
- 正文不混入执行结果、截图、日志或归档校正覆盖章节；
- 每行 `所属需求` 至少包含一个本次目标需求，并在整份文档的用例间覆盖 front-matter 中的全部需求；可保留跨需求号，不要求是目标需求子集。

`P3` 仅作为已发布历史报告数据的兼容值保留；新阶段四文档出现 `P3` 时按 `DOC_SCHEMA_INVALID` 处理。

任一目标阶段四文档不合格时：

- TC 扩展状态记为 `BLOCKED`，消息含机器可检索代码 `DOC_SCHEMA_INVALID` 与具体文档 / 列 / 行错误；
- 不执行任何目标阶段四用例，不生成 `tcData`、TC 图表或 `0%`；
- 不修改、迁移或回写阶段四文档；
- 四角色审查和已请求的 UT 继续运行。

### 8.2 计划编译与执行

- 阶段四文档通过准入后，Nova 将当前有效用例完整编译为声明式执行计划，保存至 run 目录。
- **测试环境地址校验（安全边界不放宽）**：
  - `v1web.base_url` 必须是通过白名单校验的测试环境纯 origin（如 `https://test.irecircle.com`），path 只能为空或 `/`、不得带 fragment/query；`pre.irecircle.com`、`skmom.irecircle.com` 等非测试域名继续拒绝。`load_tc_environment` 对 `v1web` 始终强制校验。`execution.tc.credentialsFile` 中的 `v1web.base_url`、`v1app.base_url` 非空时覆盖 `v1_test.yml` 的对应值，覆盖后的最终地址仍须通过同样的白名单与路径校验（失败错误信息会标注来源为凭据文件）。
  - `v1app.base_url` 支持测试域名下的**安全 path 与 hash 路由前缀**（典型值 `https://apptest.irecircle.com/mobile/#`，规范化为末尾 `.../mobile/#`）。禁止查询串（`?`）、反斜杠、连续斜杠、`.`/`..`（含多层 URL 编码）路径穿越、凭据与非测试 host。
  - 拼接浏览器相对地址时使用 `join_test_base_url(base, path)`：Web 端为 `{webOrigin}/{path}`；App 端为 `{appBaseUrl}/{path}`，如 `https://apptest.irecircle.com/mobile/#/pages/workbench/index`，同时仍校验最终 URL 的 scheme/host/port 属于已允许的测试 origin，禁止协议相对地址、跨 origin、地址内嵌凭据或相对路径穿越。
  - 按需强校验 `v1app`：仅当本次涉及移动端文档（`docs/mobile*` 下的阶段四文档）或计划/动作含 `origin: "app"` 时（`require_app=True`），`v1app.base_url` 非法或未配置才阻断；非 app 端若 `v1app.base_url` 非空但非法，仅记录 `environment_warnings` 并将 `app_origin` 置空，不阻断 Web TC。
  - `doctor` 对 TC 环境校验失败仍只记 `warnings`（不阻断核心审查），但 `checks.tc_environment` 明确给出 `blockingForTc: true`（`v1web` 失败）或 `blockingForAppTc: true`（仅 `v1app` 影响 app 端）；Nova 在 `doctor` 看到 `blockingForTc=true` 时必须提前告知用户「执行 TC 将被 BLOCKED，可修复配置或显式 `--no-tc`」，不得等到 `discover-api` 才被动发现。
  - `discover-api` 的错误码区分根因：环境地址/凭据/测试库前置校验失败记 `TC_ENV_INVALID：...`；环境通过后的接口能力扫描异常记 `TC_API_DISCOVERY_FAILED：<异常类型>: ...`。
- **移动端设备仿真与 App 会话适配（执行器内建）**：
  - `goto` 到 `v1app.base_url` 对应 origin + path 前缀（如 `https://apptest.irecircle.com/mobile/...`）时，自动在 ego Chromium 页内通过 CDP `Emulation.setDeviceMetricsOverride`（`390×844`、`deviceScaleFactor: 3`、`mobile: true`）、`setTouchEmulationEnabled`、`setEmitTouchEventsForMouse` 与 Android Mobile UA 开启移动端设备仿真；其他动作按当前 `page.url()` 判定是否维持移动仿真，回到非 App URL 自动恢复桌面仿真（`1600×900`、`mobile: false`、桌面 UA、关闭触屏模拟）。
  - `documentPath` 位于 `docs/mobile*` 下的用例，未显式声明 `origin` 的 `goto` 相对路径默认 `default_origin="app"`（拼到 `v1app.base_url`），显式 `origin: "web"` 优先覆盖。
  - App 页面登录态复用当前专用 profile 已 UI 登录并已切到目标 `company_name` 的 token，写入 App 域 `localStorage['token'] = JSON.stringify({ token, loginType: 'password' })` 并删除 `authRedirect`，再经 `Page.reload`（失败回退 `about:blank` 后重导航）使 Pinia `authStore.hydrate()` 重新读取；落点仍在登录页/启动页时再兜底注入一次。不额外调用 App 密码登录或 `changeTenant`（防锁号、防 `clientType` 归一为 `pc` 导致 Web 会话被互踢）。token 仅在 `BrowserActionContext.auth_token`（`repr=False`）与内部脚本间传递，适配器对 stdout/stderr 中的 token 统一替换为 `[REDACTED]`。
  - `clickText` 选择器覆盖 `button, .el-button, uni-button, u-button, up-button, .u-button`；`apiRequest` 在 App 域页面执行时回退使用会话 token，并将相对 `/api/...` 路径指向测试环境 `web_origin`。
- 计划按文档顺序覆盖全部用例，不按 P0 / P1 必要性筛选。
- Nova 只编写 `<run-dir>/tc-actions.json`（格式见 `references/schemas/tc-actions.schema.json`），每条用例必须填写与阶段四文档一致的 `documentPath`，由 `prepare-tc-plan` 按 `(documentPath, id)` 与阶段四文档合并生成 `tc-plan.json`；计划固定文档来源、用例顺序、步骤摘要与源摘要，执行阶段不得临时改写。
- 每个阶段四用例必须且只能出现一次。无法可靠映射为允许动作的用例保留在计划中并填写 `blockedReason`，不得删除、合并、改写预期或退化为另写独立脚本。
- 未填写 `blockedReason` 的用例必须包含至少一个有效断言，来源为浏览器 `assertText` / `assertSelector`、只读 API 断言或只读 DB 断言；缺少有效断言的计划按 `PLAN_ACTION_INVALID` 拒绝，运行期仍未形成有效断言时记 `blocked`，不得判为 `passed`。
- 受支持基础动作包括 `goto`、`fill`、`click`、`select`、`wait`、`press`、`snapshot`、`screenshot`、`assertText`、`assertSelector`；并扩展受控交互与校验原语 `fillQueryField`、`selectQueryOption`、`clickText`、`clickRowButton`、`clickDialogButton`、`fillDateRange`、`setVar`、`extract`、`assertVar`、`apiRequest`（字段与条件以 `references/schemas/tc-actions.schema.json` 及 `review_tc_runner.py` 校验器为准）。`target` / `selector` 使用 `ego-browser` 支持的元素选择语法（CSS、`text=`、`loc=role:`、`xpath=` 等），`assertText.target` 仅支持 CSS selector，省略时检查 `body`。造数只引用允许的创建/业务动作能力，模板可使用 `{{objectKey}}`、`{{shortKey}}`、`{{nextBizId}}`、`{{caseBizId}}`、`{{caseWarehouseId}}`、`{{docId}}`、`{{documentPath}}`、`{{env.phone}}`、`{{env.webOrigin}}`、`{{env.appOrigin}}`、`{{env.companyName}}`、`{{alias.<id>}}` 及 `extract` / `apiRequest` 的 `saveAs` 变量。`apiAssertions` 允许非硬红线、非终结的 `GET` / `POST`（`POST` 可携带查询 `body`，不限白名单）；`apiRequest` 允许非硬红线业务接口（支持 `GET/POST/PUT/DELETE/PATCH`，非 `GET/POST` 或 `viaPython: true` 时经 Python HTTP 客户端发送，终结类接口受下述自建归属门约束）；数据库断言只允许只读 `SELECT`、执行前先做模板解析且必须填写 `dbFallbackReason`（原因长度不少于 4 字符）。
- 受控执行器调用可见的 `ego-browser` TaskSpace 执行计划：默认串行；每次 `execute-tc` 执行前自动预检并发 worker 数 `N = min(N_safe, N_resource, 可选 --workers M)`，不提供固定并发配置键。`N` 为同一 run 内同时活跃的 worker TaskSpace 数（含主 worker），每个 Space 同一时刻只执行 1 条用例；所有 worker Space 挂在本次 run 的同一专用 profile 下，共享登录后的 token/cookie。未配置 `execution.tc.browserProfileId` 时，每次 run 自动创建非默认专用 profile `rv6-<run-id>-<随机后缀>`；显式配置的 profile 只复用、不删除。主 worker 会话为 `rv6-<run-id>`，额外 worker 会话为 `rv6-<run-id>-w02`、`-w03`…。所有 worker 结束后逐个 `finish_session` 各 worker 会话，再只清理本次调用创建的 profile，不删除任何既有 profile。
- 自动收尾截图：计划中的 `screenshot` 动作仍按步骤号保存为 `<run-dir>/evidence/tc/<run-id>/<文档短标识>/<TC编号>/screenshots/<TC编号>-<步骤号>.png`；对实际进入浏览器阶段（`goto` 成功并执行页面动作）且全程未产出任何截图文件的用例，无论最终为 `passed`、`failed` 还是执行中途 `blocked`，执行器都会在浏览器动作循环结束后通过同一截图通道自动补拍一张 `<TC编号>-auto-final.png`。自动截图不改变用例状态，失败时仅在 `browser.log` 记录 `AUTO_FINAL_SCREENSHOT_FAILED`；未进入浏览器阶段的 `blockedReason` 用例不产生截图。截图动作与所有页面动作共用同一 URL 判定仿真：当前页属于 `v1app.base_url` 时先设置移动仿真（`mobile: true`、视口 390×844、`deviceScaleFactor=3`、触摸仿真、移动 UA）再 `page.screenshot`；实测 `ego-browser` 输出的移动端截图为 390×844 PNG（移动视图）；Web 页面为桌面 1600×900 视口。
- 并行安全预检采用确定性的保守分类：仅同时满足无 `fixtures`、无 `apiAssertions`、无 `dbAssertions`、无 `blockedReason`，浏览器动作仅限 `goto` / `wait` / `snapshot` / `screenshot` / `assertSelector` / `assertText` 且不含 `{{...}}` 模板变量的用例进入安全池；`reuseOrCreate`、`/area/add`、造数、写操作、变量提取以及依赖环境已有记录/共享状态、全局计数或无过滤列表的用例全部回主车道串行。主 worker 先按计划顺序执行串行车道，完成后与额外 worker 一起从安全池动态领取；结果按 `(documentPath, id)` 写回并恢复计划顺序。无可确认安全用例时 `N=1`，完全沿用原单 worker 按计划顺序串行执行。
- `N_resource` 在执行前按本机逻辑 CPU 与可用内存动态计算：`cpuBudget=max(1, logicalCpus//4)`，`memoryBudget=max(1, (availableMemoryMb-2048)//512)`（无法读取可用内存时按 1），`N_resource=min(cpuBudget, memoryBudget)`，不设固定硬上限。可选 `--workers M` 仅用于排障/测试，只能作为总 worker 数上限，不能突破安全预检 `N_safe` 与资源预算 `N_resource`。
- `N`、资源预算及计算依据、安全分类与原因、worker 会话名、用例到 worker 的分配与状态写入 `<run-dir>/logs/tc-workers.json` 并随命令输出返回；`tc-plan.json`、`tc-result.json` 与 `tcData.session` 契约保持不变，始终记录逻辑会话 `rv6-<run-id>`。运行中不自动缩容；单用例超时/限流/失败按既有语义处理。发生 worker 级 `BrowserUnavailableError` 时停止派发新用例，等待已启动用例结束，未执行用例记 `not_run`，总状态保持 `PARTIAL`（已有完成用例）或 `BLOCKED`（无完成用例）；`--retry-blocked` 的修正重试上限不变。
- 登录只在专用 profile 的可见页面中执行一次；企业名称按 trim 后的完整名称精确匹配，不使用子串匹配，企业切换后与首页回读均须确认当前企业名称一致；完成登录及企业切换后导航到 `environment.home_url()`，再提取 token、当前菜单上下文与 `USER_INFO`，禁止另走独立 API 登录把同一账号踢下线。账号、密码等登录凭据仅由内部登录脚本读取，不注入模板变量、业务请求或证据；浏览器 cookie、`localStorage`、账号、密码、token 与菜单 token 均不得写入报告、命令记录或证据文件。
- 同一 run 内 API 造数、只读 API 断言和浏览器页面复用该登录态；请求头按前端实际协议发送原始 `Authorization`，能取得当前页面菜单上下文（`X-Menu-Url` 与 `X-Menu-Token`）时同时发送；后端对该接口不强制菜单上下文时不因缺少菜单 token 直接记 `blocked`。
- 登录凭据读取：优先读取 `execution.tc.credentialsFile`（默认技能根目录 `config/tc-credentials.json`，该文件必须被 `.gitignore` 忽略且不得提交、不得随发布外发），其中 `user.user_phone`（或 `user.phone`）、`user.password`、`v1web.company_name`（或顶层 `company_name`）、`v1web.base_url`、`v1app.base_url` 非空时覆盖 `v1_test.yml` 中对应值；地址覆盖值同样经过 `_normalize_test_origin` / `_normalize_test_base_url` 安全校验，Web 与移动端共用同一账号（Web 登录地址为 `{v1web.base_url}/login`，移动端按 `v1app.base_url` 拼接相对路由）。凭据文件中的密码/手机号与运行期 token 一并纳入脱敏池。`install.ps1 -Force` 更新技能时保留已有 `config/tc-credentials.json`。
- 每条用例至少保留：`TC-NNN`、`documentPath`、优先级、标题、需求、场景与结果说明、负责人（由需求负责人映射）、测试数据摘要、状态、耗时、证据摘要。
- 按 `tc-plan.documents` 顺序为每份文档生成短标识 `d01`、`d02`…；浏览器执行会话、对象前缀、证据目录、截图数、只读断言次数与 API 能力数写入执行档案展示；内部契约保留 `browserLogs` 计数供溯源，不在报告界面展示浏览器日志份数。本地 run 原始截图、快照与日志位于 `<run-dir>/evidence/tc/<run-id>/<文档短标识>/<TC编号>/...`；对外报告的截图放入 `-data/TC-evidence/<用例目录名>/<文件名>.png`（无重号时用 `TC编号`，跨文档重号时用 `<文档短标识>-<TC编号>`），并在 `cases[].screenshots` 记录该相对路径。

### 8.3 API 造数约束

- 测试业务对象优先复用环境已有数据；不足时通过业务 API 创建，沿业务依赖向上游逐级造数。**不限制上游递归层数，也不设前置造数总耗时上限**。禁止任何数据库写入，`directWrites` 必须为 `0`。
- `%USERPROFILE%\.config\recircle\test-db.json` 只用于识别测试环境、读取受控只读配置和执行兜底只读断言；连接信息、密码、Token 不得进入报告、证据摘要或日志。
- 自建创建的数据允许保留，不要求执行后删除；非终结操作（查询、审核、分配、复核、装车、完成、普通更新）允许直接使用环境已有数据。
- **接口准入策略 `test-env-business-open-nonbusiness-hardline`（取消业务白名单）**：
  - 取消业务接口白名单（`TC_BUSINESS_ACTION_PATHS` / `TC_QUERY_POST_PATHS`）、POST 查询白名单、字段名必须匹配源码 VO 字段列表、前端/脚本 `corroborated` 准入、以及 `intent` 仅限 `create` 的限制。`/api/` 下所有业务接口均可调用。
  - 保留测试域名底线：`v1web.base_url` 与 API 根地址必须属于 `test`/`apptest` 测试域名，预发、生产或非测试地址拒绝。
  - 极小“非业务硬红线”在计划校验与运行期双重拦截（命中原因记入 `reasons` 或 `API_HARDCORE_BLOCKED`）：
    1. 登录、登出、注册、验证码、OAuth/token、密码相关及认证会话端点（`CREDENTIAL_OR_SESSION_ENDPOINT`）；
    2. 用户/角色/权限/菜单/按钮/岗位/组织/租户的写操作（开通、注销、授权、启停、分配权限等；只读 `page`/`list`/`query`/`get` 查询放行）（`ACCOUNT_ROLE_PERMISSION_TENANT_WRITE_ENDPOINT` / `HARDCORE_CONTROLLER_ENDPOINT`）；
    3. SQL 执行、清表、DDL/DML、脚本/调度任务执行类接口（`SYSTEM_SQL_SCRIPT_ENDPOINT`）；
    4. 请求 `body` 或 `query` 中携带非空 `tenantId`（`TENANT_ID_OVERRIDE_FORBIDDEN`）。
  - 路由路径未解析（`UNRESOLVED_ROUTE_PATH`，含 `${`、`#{`、`*`、路径穿越或控制字符）或非 `/api/` 路径仍拒绝发现准入。
  - `discover-api` 输出 `policy: "test-env-business-open-nonbusiness-hardline"`，`allowed` 与 `blocked` 均纳入 `verify_capability_manifest` 防篡改比对；runner 运行期对每次实际请求仍独立调用 `hardline_block_reason` 校验，不盲信缓存清单。
- **终结类操作仅限本用例自建（硬约束）**：
  - 终结类接口包括 HTTP `DELETE`，以及路径/方法名语义属于 `delete`/`remove` 或 `cancel`/`invalid`/`close`/`unaudited` 的调用（`intent` 为 `delete` 或 `cancel`）；非终结接口（`query`/`create`/`action`，含 `/complete`、`/assign`、`/update`）不限制目标归属。
  - 终结类调用必须在 `body`/`query`（如 `id`、`ids`、`taskId`、`code`、`taskCode`）或路径末段数字 ID 中显式给出目标，且全部目标 ID/编码必须属于**本条用例自身本次通过 API 新建并登记**的对象集合（`owned` 账本每条用例独立重建）。环境已有 ID、其他用例创建 ID、`reuseOrCreate` 复用 ID（记入 `reused_ids`/`reused_codes`，永不进入自建可删账本）、`source_ids`/`task_ids` 关联追溯字段、或空目标参数一律拒绝（`OWNERSHIP_CHECK_FAILED` / `TERMINAL_TARGET_REQUIRED`），且不发送网络请求。
  - 浏览器 `clickRowButton` 点击文本为 `删除`/`取消`/`作废`/`关闭` 时同样校验 `rowCode` 属于本条自建编码。
- **`reuseOrCreate` 先查后造**：
  - fixture 支持 `{"alias": "...", "reuseOrCreate": {"lookup": {"method": "...", "path": "...", "body"/"query": ...}, "where": {...}, "create": {"method": "...", "path": "...", "body"/"query": ...}}}`（`where` 匹配 `lookup` 返回记录的字段值，支持模板变量）。
  - `lookup` 返回成功记录且存在满足 `where` 的第一条记录时：复用该记录写入 `alias`，`reusedObjects += 1`，在 `api.log` 写 `stage: "fixture_reuse"`（`origin: "reused"`），不计入 `createdObjects`、不计入 `countAsCreate`，后续对其终结操作会被归属门拒绝。
  - 未命中已有数据时：执行 `create`（不强制 `objectKey` 包含检查，但仍禁止系统审计/身份字段），成功后 `createdObjects += 1` 并登记入自建归属账本（`api.log` 中 `countAsCreate: true`、`origin: "created"`）。若 `create` 未配置或执行失败，按前置失败记 `blocked` 并写入 `blockerChain`。
- **普通 fixture、计时与重试纪律**：
  - 普通 fixture 支持 `GET`/`POST`/`PUT`/`DELETE`/`PATCH` 及任意业务路径，`method` + `path`（或 `capability`）均可；不再校验字段名是否在 `fields`/`queryFields` 内，仅禁止 `version`、`tenantId`、非空 `id` 用于非终结 create（非 create 允许传 `id`）、`isDeleted` 及审计字段（`createTimeStart`/`createTimeEnd` 除外）。新建类 fixture（`intent=create` 且 `POST`/`PUT`）解析后的 `body`/`query` 必须含本次 `objectKey` 或 `shortKey`；`objectKey` 固定格式 `RV6-<run-id>-<docId>-<TC编号>-<序号>`，`shortKey` 为短随机种子。
  - **计时拆分**：`fixtures` 阶段 `case_deadline` 不受用例超时上限截断，仅受单次 HTTP 超时 `request_timeout_seconds`（默认 30s）约束；fixtures 完成后浏览器阶段独立计时（默认 180s，取 `max(30, timeout_seconds)`）；`apiAssertions`/`dbAssertions` 拥有独立的断言时间预算，不被前置造数耗时挤压。
  - **报错重试**：同一接口业务报错（HTTP 2xx 且 `success=false`/`ok=false` 或 HTTP 4xx）runner 不原地重试，如实记入 `blockerChain` 并导致用例 `blocked`（前置未满足）或 `failed`；网络超时、断连、HTTP `408/429/500/502/503/504` 属环境抖动，`_api_call_with_retry` 单次请求原地重发最多 1 次（不改参数、记 `_networkRetries`）。同一用例的业务参数/造数链修正重试由 Nova 通过补跑完成，上限 **1 次**。
  - 断链如实记 `blocked`：`note` 与用例 `blockerChain`（元素含 `stage`、`alias`/`step`、`method`、`path`、`error`）写明调了什么接口、后端报错原因与缺失条件，绝不伪造数据、绝不写库。
- **DB 只读兜底（`dbFallbackReason` 必填与报告标记）**：
  - 严禁写库；DB 读仅在页面与 API 均无法取得所需断言字段时作为兜底使用。每条 `dbAssertions` 项必须包含 `dbFallbackReason`（字符串且 trim 后长度 ≥ 4）。
  - 执行器内部准备阶段（如查询仓库 ID 或避让 `areaOrder` 冲突）也优先调 `/api/warehouse/list`、`/api/warehouse/area/list` API，API 失败才只读查库并标记 `preludeFallback: true, countAsAssertion: false`（不计入断言数），同时设置该用例 `dbFallbackUsed = true` 并把原因记入 `dbFallbackReasons`。
  - 报告 HTML 在列表状态列内展示 `DB兜底` 小徽标（9 列不变、不换行挤压布局、不产生横向滚动条），详情弹窗顶部展示 **`数据库只读兜底`** 标签与原因列表；Markdown 在状态列加 `（DB兜底）` 并在表后“用例造数与兜底补充明细”中列出原因。HTML 与 Markdown 同步渲染。
- 默认 API 根地址：`DEFAULT_API_PATH_PREFIX` 默认为空，即未显式配置 `api.base_url` / `api.base_path` 时请求根为 `{web_origin}/api`（同源网关 `/api/**`），显式配置仍按原优先级生效。
- 模板变量 `{{warehouseId}}` 与兼容别名 `{{caseWarehouseId}}` 指向当前测试环境真实仓库 ID（优先取环境配置 `transfer_task.warehouse_id`，缺失时先调 `POST /api/warehouse/list` 查询真实仓库，API 不可用时才走只读 SQL 兜底并标记 `dbFallbackUsed`，`areaOrder` 冲突避让同理先查 `/api/warehouse/area/list`），禁止使用伪造仓库号。
- API 能力由执行器从业务代码、接口契约与测试环境自动发现，再经过确定性规则判断可用性；无人工白名单审批环节。
- 准入失败默认关闭：缺少可靠创建能力、字段约束不明确、接口无法证明写入测试环境或只能直接写库时，不用推测性造数继续执行。
- API 根地址按以下优先级确定：`api.base_url` → `v1web.api_base` → 顶层 `api_base`；配置值可以是完整 API 根（如 `https://test.irecircle.com/prod-api/api`）或 API 前的部署基址（如 `https://test.irecircle.com/prod-api`），缺少 `/api` 时自动补齐。均未配置时，使用 `v1web.base_url` + `api.base_path`；未显式配置 `api.base_path` 时默认前缀为空，最终请求根为 `{base_url}/api`（与前端页面同源 `/api` 网关一致）。仅允许已识别测试环境的 HTTP(S) 地址，拒绝查询串、片段、路径穿越和凭据。
- 固定安全策略（仅测试环境、仅 API 造数、禁止直接写库、凭据不落盘、证据脱敏、只读断言）在运行期不可被 Agent 临时改写。

### 8.4 状态

扩展级状态：

- `COMPLETED`：全部计划用例均得到有效终态；
- `PARTIAL`：只完成部分计划步骤；
- `FAILED`：执行器异常结束；
- `BLOCKED`：规范、环境、API 能力或数据前置不满足；
- `SKIPPED_BY_USER`：用户显式关闭。

用例级状态：

- `passed`：用例步骤执行到位且全部断言通过；
- `failed`：已执行到目标步骤，但断言与文档预期不符（含文档预期与代码行为/文案冲突）、或 UI 交互未达预期；
- `blocked`：前置不满足（如命中非业务硬红线、对非自建/已有对象执行终结操作、上游造数链 API 业务报错且无法在当前重试额度内修复、非自建终结目标缺失、执行目标未定位到且无断言失败）；
- `not_run`：未进入执行。

主通过率保持计划内全部用例口径：`passed / totalCases`（`tcData` 字段契约不变）。报告在 TC 汇总区同时并列展示 `passed` / `failed` / `blocked` / `notRun` 原始计数与“已执行通过率 `passed/(passed+failed)`”（分母为 0 时显示 `-`），HTML 与 Markdown 口径一致；`blocked` 与 `not_run` 保留在逐项状态和图表中，不伪装成通过或失败。每条 `failed` / `blocked` 用例的 `note` 写入具体实测值或未满足前置原因，并在明细表“场景与结果说明”列展示。

### 8.5 无可执行用例

阶段四文档规范有效但当前有效用例数为 0 时，TC 扩展仍为 `COMPLETED`，显示“无可执行用例”；不生成通过率、图表或明细，不显示 `0%`。

### 8.6 归一化结果文件

TC 执行结束后写入 `<run-dir>/tc-result.json`：

```json
{
  "status": "COMPLETED",
  "message": "",
  "progress": {"completed": 24, "total": 24},
  "finishedAt": "2026-12-22 16:30",
  "data": {
    "stage4Docs": 1,
    "plannedCases": 1,
    "stage4Documents": [
      {
        "name": "4187-阶段四-测试用例文档.md",
        "path": "docs/web_ai/仓储管理/4187-阶段四-测试用例文档.md",
        "caseCount": 1
      }
    ],
    "totalCases": 1,
    "passed": 1,
    "failed": 0,
    "blocked": 0,
    "notRun": 0,
    "apiCapabilities": 12,
    "createdObjects": 2,
    "retainedObjects": 2,
    "directWrites": 0,
    "readOnlyAssertions": 1,
    "screenshots": 1,
    "browserLogs": 1,
    "session": "rv6-20261222-4187",
    "objectPrefix": "RV6-20261222-163654-abcdef0-",
    "evidencePath": ".data/evidence/tc/20261222-163654-abcdef0/",
    "reusedObjects": 0,
    "repairAttemptsTotal": 0,
    "dbFallbackCases": 0,
    "retriedCases": 0,
    "cases": [
      {
        "id": "TC-001",
        "documentPath": "docs/web_ai/仓储管理/4187-阶段四-测试用例文档.md",
        "priority": "P0",
        "title": "正常创建后列表可见",
        "requirements": ["4187"],
        "data": "API · 已创建 2/2 个对象",
        "status": "passed",
        "duration": "10s",
        "evidence": "1 张截图",
        "screenshots": [
          "TC-evidence/TC-001/TC-001-01.png"
        ],
        "createdObjects": 2,
        "reusedObjects": 0,
        "repairAttempts": 0,
        "attempts": 1,
        "dbFallbackUsed": false
      }
    ]
  }
}
```

`PARTIAL`、`FAILED`、`BLOCKED` 时，`tc-result.json` 保留顶层 `status`、`message`、`progress`、`finishedAt`，并在 `data` 中保留已完成用例、已创建对象 / 断言计数及尚未进入执行的 `not_run` 用例（无计划证据时为 `null`）；`report-data.json` 的 `execution.tc` 记录 `status`、`message`、`progress`，并可用 `evidence.summary` / `evidence.evidencePath` 指向保留的证据，`tcData` 为 `null`，不生成通过率主指标。中断前已产生的浏览器日志、截图、API / DB 断言日志与清理告警继续保留在 `evidence/tc/` 下，不得删除或补造结果。

`COMPLETED` 且存在 `data` 时，Runner 必须校验：

- `plannedCases` 等于各阶段四文档 `caseCount` 之和；
- `totalCases` 等于 `plannedCases` 且等于 `cases` 长度；
- `passed`、`failed`、`blocked`、`notRun` 与逐项状态严格一致；
- `directWrites=0`、`retainedObjects <= createdObjects`；
- 用例以 `(documentPath, id)` 在全部用例中唯一且 `documentPath` 属于 `stage4Documents[].path`、每条用例需求至少与本次目标集合有一个交集、证据与测试数据摘要非空。


### 8.7 AI 诊断补跑（`--retry` / `--retry-blocked`）

首轮 `execute-tc` 完成后，Nova 可针对 `blocked` 用例做诊断修正并进行最多一轮补跑：

```powershell
python scripts\review_runner.py prepare-tc-plan --run <run-dir> --retry --actions <run-dir>\tc-actions.json --config review.config.json --json
python scripts\review_runner.py execute-tc --run <run-dir> --retry-blocked --config review.config.json --json
```

约束（由 `review_runner.py` 与 `review_tc_runner.py` 强制执行）：

1. 准备和执行补跑都要求上一轮 `tc-result.json` 顶层 `status` 为 `COMPLETED` 且 `data.cases` 有效。结果缺失、无效或执行未完成时拒绝补跑，保留原计划、结果、manifest 状态、进度和证据。扩展级 `BLOCKED` 或 `PARTIAL` 即使含有用例级 `blocked`，也必须先处理执行中断原因。
   `prepare-tc-plan --retry` 保留旧结果，直到新计划编译校验通过才写入新 `tc-plan.json`。此时 manifest 中的 `PENDING` 表示新计划待执行，上一轮是否完成仍以旧结果为准。
2. 补跑仅选择上一轮 `status == "blocked"` 且**执行动作指纹**（`fixtures`、`browser`、`apiAssertions`、剔除 `dbFallbackReason` 后的 `dbAssertions`）发生变化的用例；上一轮 `passed`/`failed` 用例即使动作描述变化也不重跑，原结果保留合并。
3. 仅修改 `note` / `blockedReason` 说明文字不算执行动作变化：不重跑浏览器与接口，仅刷新说明文本，不增加 `repairAttempts`。
4. 每条用例记录 `repairAttempts` 与 `attempts`；当某条 `blocked` 用例 `repairAttempts >= 1` 且本次执行动作仍发生变化时，拒绝补跑并返回 `REPAIR_LIMIT_EXCEEDED`，**不得覆盖上一轮 `tc-result.json`、不得把 manifest `execution.tc.status` 改成 `BLOCKED`**（保持上一轮 `COMPLETED` 并在 `message` 记录拒绝原因）。
5. 重跑某条用例前清空该用例自己的 `<run-dir>/evidence/tc/<run-id>/<docId>/<TC编号>/` 旧证据目录，避免新旧截图叠加；其他保留用例的证据目录不动。旧 `tc-plan.json` / `tc-result.json` 备份放在 `<run-dir>/logs/` 下，禁止放入 `evidence/tc/`（provenance 递归扫描该目录）。合并后的 `createdObjects`、`readOnlyAssertions`、`screenshots`、`browserLogs` 统一从 `evidence/tc/<run-id>/` 磁盘证据统计，保证 `validate` 的 provenance 校验零误差。

---

## 九、报告生成、发布与历史

### 9.1 固定生成方式与章节顺序

- 四个角色只产出审查范围与问题数据；Nova 合并后只维护一份最终 `report-data.json`。
- 渲染脚本校验数据后，用固定 HTML 模板、v6 样式与脚本以及固定 Markdown 渲染逻辑，从同一份数据同时生成 HTML 与 Markdown。Agent 不得手写报告正文、不得根据喜好改布局、样式、模块顺序或文案。
- `report-data.json` 不保存 AI 提示词正文；渲染器按 §6.8 从问题的 `title`、`description`、`evidence`、`fixPlan`、`acceptance` 和 `needsDecision` 生成，HTML 与 Markdown 共用同一套拼接规则。
- HTML 的自适应交互由固定模板实现；Markdown 用表格与分组列表表达相同信息，两者模块、统计口径、问题明细和范围信息保持一致。
- 覆盖率、通过率与差值按原始计数计算后四舍五入（half up）保留 1 位小数；HTML 与 Markdown 使用同一舍入规则和显示结果。
- 报告不输出总评结论、通过 / 不通过、放行建议或人工审批结果；所有判断由读者自行完成。

HTML 与 Markdown 顺序固定：

1. `01 审查概览`
2. `02 评审问题`
3. `03 UT 覆盖率`
4. `04 TC 真实执行`
5. `05 评审范围`

既有严重度分布、评审区域构成、评审问题 explorer / 详情和评审范围模块的结构与交互必须保留原样；UT / TC 作为增量内容插入，不改变未涉及模块。

### 9.2 `report-data.json` 顶层契约

| 字段 | 说明 |
| --- | --- |
| `meta.requirementKey` | 排序去重后的需求号组合 |
| `meta.requirements[]` | 需求对象数组 `{id, title}`；`id` 按数值升序；`title` 取源需求或阶段一中的短标题，无法确认时写 `需求 <编号>`，不得编造 |
| `meta.requirementOwners{}` | 需求号到负责人显示文本的映射；值为该需求真实提交人去重后用 ` / ` 连接，或“未指定” |
| `meta.requirementCode{}` | 每个需求的代码统计：`{commits, files, committers[], repos[]}`；`committers` 为去重提交人数组，`repos` 为该需求有变更的仓库名数组 |
| `meta.scopeGroups[]` | 从阶段文档路径推导的端 / 模块分组：`{end, modules[]}`；按阶段文档顺序稳定生成，不根据仓库名推断 |
| `meta.reviewTime` | 报告生成时间，格式 `YYYY-MM-DD HH:mm`，使用技能配置时区，默认 `Asia/Shanghai` |
| `meta.timezone` | 时区标识，默认 `Asia/Shanghai` |
| `meta.commits` | 顶部去重后的关联提交总数 |
| `meta.files` | 顶部去重后的变更文件总数 |
| `meta.repos[]` | 所有配置仓库的本次快照：`{name, sha, changed}`；`changed` 表示该仓库是否有目标需求关联提交 |
| `meta.sourceDocs[]` | 源需求文档文件名数组，与 `sourceDocuments[]` 一致，供模板兼容回退 |
| `meta.scopeNote` | 固定口径说明：“文档评审覆盖源需求与阶段一至阶段四；代码评审以提交代码、源需求与阶段一至阶段四文档为判据，按四个审查视角综合评估。” |
| `documents[]` | 阶段文档范围：`{stage, name, path, requirements[]}`；只包含阶段一至阶段四，按阶段顺序、路径稳定排序 |
| `sourceDocuments[]` | 源需求范围：`{name, path, requirements[]}`；按路径稳定排序 |
| `issues[]` | 最终合并问题数组；字段严格遵循 §6.1，含 `recommendation`、`fixPlan`、`acceptance`，不含状态、负责人、AI 结论或独立提示词正文 |
| `execution` | UT / TC 扩展执行状态，包含 `ut`、`tc` 两项；每项记录 `requested`、`requestSource`、`status`，并按需记录 `message`、`progress`、`evidence` |
| `utData` | UT 主口径、整模块覆盖率、单测统计、模块明细、证据路径、`runId`、`scopeKey` 与 `comparison`；仅 `execution.ut.status=COMPLETED` 时为对象，否则为 `null` |
| `tcData` | 阶段四文档、全部用例明细、通过率计数、API 造数与证据档案；仅 `execution.tc.status=COMPLETED` 时为对象，否则为 `null` |
| `timings` | 可选，报告耗时（非负整数秒或 `null`）：`{totalSeconds, issuesSeconds, utSeconds, tcSeconds}`。`totalSeconds` 为 `run-manifest.created_at` 到报告生成时刻的端到端墙钟；`issuesSeconds` 为 `created_at` 到 `merged-issues.json` 最后写入时间；`utSeconds` 取 `utData.aggregate.duration`，未完成且存在 `execution.ut.moduleOutcomes` 时取各模块 `tests.duration` 合计；`tcSeconds` 为 `tcData.cases[].duration` 合计。只取最终保留结果，不累计历史重跑与中间等待；无数据时为 `null`。历史无该字段的报告仍视为结构有效，顶部“评审耗时”显示 `—` |

`meta.reportTag`、`meta.footerNote` 仅用于预览或特殊展示的可选覆盖，正式报告不填写预览标记。所有路径使用仓库相对路径，不写本机绝对路径。Schema 约束与本节冲突时，字段类型和条件关系以 `references/schemas/report-data.schema.json` 为准。

### 9.3 审查概览与核心统计口径

- 评审问题总数 = `issues.length`；文档质量数 = `area=doc` 的问题数；代码质量数 = `area=code` 的问题数；需人工决策数 = `needsDecision=true` 的问题数。
- 严重度按问题自身 `severity` 计数；多需求问题计入主需求一次，保证按需求堆叠之和等于总问题数；非堆叠总览按所有问题各计一次。
- 文档总数 = `documents.length + sourceDocuments.length`；阶段数取 `documents` 中实际出现的阶段个数。
- 仓库范围 = `meta.repos` 中 `changed=true` 的仓库数 / 配置仓库总数；提交与文件按 §5.2 统计。
- 每个需求的代码问题统计按该需求归属计算；跨需求问题在各涉及需求下均可见，但顶部总数只算一次。每个代码视角卡片显示该视角问题数、最高严重级别、严重度分布及占全部代码问题的百分比，由模板按 `issues` 计算。
- 顶部元信息增加“执行组合”。第 4、5 张统计卡分别显示 `UT覆盖率` 与 `TC通过率`：已完成时显示“已完成”状态标记与对应指标；未执行时显示“用户选择未执行”及“未生成”；失败时显示对应状态与“未形成指标”。
- 顶部元信息在“评审时间”后显示“评审耗时”，HTML 与 Markdown 均使用同一格式：`< 60 秒` 显示 `N 秒`，`60 秒 ≤ t < 3600 秒` 显示 `M 分 S 秒`，`≥ 3600 秒` 显示 `H 小时 M 分钟`（向下取整到分钟，不省略零，超过 24 小时仍按小时显示）；数字不补零，数字与单位之间留一个半角空格，先四舍五入到整秒再换算。顶部缺少总耗时时显示 `—`。
- 三个章节的标题说明末尾追加该阶段耗时 `耗时：…`：HTML 追加在标题右侧说明 `<p>` 末尾；Markdown 中 `02 评审问题` 并入现有导语末尾、`03 UT 覆盖率` 在标题下紧跟独立一行 `耗时：…`、`04 TC 真实执行` 并入“阶段四文档全部用例由 ego-browser 真实执行；测试对象仅经业务 API 创建并保留。”句末。UT / TC 用户选择未执行时不追加；已请求但未完成时能取到耗时（UT 模块耗时合计、TC 已执行用例耗时合计）就追加，取不到不追加，不写 `0 秒` 或估算值。
- 评审问题表格视图最多显示 10 行（表头吸顶），超过 10 行时表格区域内部纵向滚动；搜索、筛选或切换区域后按当前结果重新计算，≤10 行不滚动；打印时全部展开；卡片视图（含窄屏默认）始终全部显示、不滚动。Markdown 没有滚动容器，评审问题列表与“问题详情”仍全部输出、不截断。
- 保留严重度分布与评审区域构成两张图；在其下方按请求和执行结果条件插入 `UT覆盖率`、`TC通过率` 可交互图表；未执行或未形成完整指标时不显示空图。

### 9.4 UT 覆盖率章节

- 顶部两张核心指标卡：`变更行覆盖率`、`变更分支覆盖率`（图表与 Markdown 核心指标表同名；概览统计带与 Markdown 概览中的主口径摘要分别表述为 `变更行 xx.x%`、`变更分支 xx.x%`，未执行时的采集说明同样使用 `变更行覆盖率`、`变更分支覆盖率`；计数后缀统一为 `变更行被覆盖`、`变更分支被覆盖`）。
- 标题说明使用 `核心指标 · 需求变更`。
- 差异徽标使用 `较基线 +x.x%`、`较上次 +x.x%`。
- “执行范围与结果”保留模块数、单测数、失败数、总耗时。
- 表格列固定为：模块 / 仓库、执行记录、变更行 · 覆盖率、变更分支 · 覆盖率、整模块 · 行覆盖率、整模块 · 分支覆盖率、单测、通过 / 失败、耗时、状态。
- `变更行 · 覆盖率` / `变更分支 · 覆盖率` 读取 `utData.modules[].changed`（需求变更口径的行/分支覆盖计数对象，字段与 `actual` 相同）；HTML 单元格展示百分比与 `covered/total` 计数明细（样式与整模块列一致），Markdown 展示 `百分比（covered/total）`。历史无 `changed` 字段的已发布 `utData` 仍视为结构有效（渲染为 `—`），不参与本模块覆盖率数值伪造；本执行器新产出的 `modules[]` 必含 `changed`，且 run 上下文下必须与证据 `summary.json.changed` 完全一致。
- 不设参考覆盖率明细区。
- 有单测失败时只陈述结果，例如：`单测失败 8 项：入库导入测试 5 项、异常单服务测试 3 项。`，不追加通过 / 不通过解释。
- `status` 为 `PARTIAL` / `FAILED` 且存在 `execution.ut.moduleOutcomes` 时，在状态面板下方仍使用与 `COMPLETED` 相同的「执行范围与结果」模板（同一标题、说明、4 项汇总卡与 10 列表头：模块 / 仓库、执行记录、变更行 · 覆盖率、变更分支 · 覆盖率、整模块 · 行覆盖率、整模块 · 分支覆盖率、单测、通过 / 失败、耗时、状态），不再使用单独的「模块执行明细」参考表：已完成模块填写实际值；未完成模块的状态列显示原因分类标签（如「测试依赖未就绪」），其余不可得列为 `—`；表下追加单测失败摘要与「未完成模块 N 个：模块（原因分类）：原因」。同时保持 `utData = null`、无核心指标卡/图表/基线对比，不计算跨模块覆盖率合计。

### 9.5 TC 真实执行章节

- 展示执行链路、用例总数、逐项状态、API 造数、执行证据与执行档案。
- “用例执行明细”复用评审问题表格风格，支持状态页签、搜索、需求筛选、优先级筛选与重置。
- 固定 9 列（HTML 与 Markdown 完全一致）：`用例、归属文档、需求、优先级、场景与结果说明、负责人、测试数据、状态、证据`；“归属文档”常驻显示在“用例”后，整列填充各用例的归属文档短名（取 `documentPath` basename 去掉 `.md` 与 `-阶段四-测试用例文档` 后缀，无后缀时保留文件名）。
- 不单独设置“详情”列；点击“证据”列按钮或用例行可打开用例详情弹窗。
- 最多显示 10 行，超过 10 行时表格区域内部纵向滚动，并保持横向自适应滚动。
- 状态标签与 UT 执行记录保持一致样式。
- 汇总区与 TC 图表说明并列展示主通过率 `passed / totalCases` 与“已执行通过率 `passed/(passed+failed)`”（分母为 0 显示 `-`），并列出 `passed` / `failed` / `blocked` / `notRun` 原始计数；Markdown 汇总表同步包含 `TC 通过率` 与 `已执行通过率` 两行。
- 明细“证据”列在 HTML 中居中显示绿色胶囊按钮 `N 张截图`（无截图时居中显示灰色 `无截图`），不展示耗时与日志；Markdown 对应列同步只写 `N 张截图` 或 `无截图`，保持两端口径一致。
- 列宽、换行与无横向滚动：表格采用 `table-layout:fixed` 且列宽全部使用合计恰好 100% 的百分比宽度，不设置 `min-width`（也不得继承 `.issues-table` 的最小宽度），滚动容器 `overflow-x:hidden`，任何桌面宽度下表格都不出现横向滚动条、最后一列“证据”始终完整可见；归属文档与负责人允许自动换行（最多 3 行，`overflow-wrap:anywhere`），标题与结果说明最多 2 行、“测试数据”最多 3 行；截断时不使用浏览器原生 `title`，悬停显示报告主题浅色浮窗（仅在实际截断时出现，限宽自动折行、可内部滚动）。
- 用例详情弹窗：图片通过 `./<...>-data/TC-evidence/...` 相对路径加载（不依赖网络资源），工具栏显示文件名、相对路径与“新窗口查看原图 ↗”；图片下方展示执行状态与耗时（并排显示）、所属需求、负责人、归属阶段四文档、按状态配色的结果说明横幅、测试数据说明与截图相对目录；支持多图缩略图点击与 `←` / `→` 切换、上一条 / 下一条用例切换（`Alt + ←` / `Alt + →`）、`Esc` 或关闭按钮退出；图片缺失时显示兜底提示（保持 HTML 与 `-data/` 同级），不展示浏览器日志入口与日志份数。

### 9.6 跳过与失败展示

- 跳过状态明确显示“用户选择未执行”及关闭参数；不生成 `0%`、空图或伪造明细。
- 阻断 / 失败状态显示原因、进度（如有）、保留的证据范围与限制说明。
- UT `PARTIAL` / `FAILED` 的逐模块结果按 §9.4 的「执行范围与结果」模板展示并明确标注未形成完整主口径指标，不得将已完成模块的整模块或变更覆盖率合计冒充主口径指标。
- `execution`、`utData` / `tcData`、模板展示和状态文案必须一致，不得把失败显示成跳过，也不得把跳过显示成 `0%`。

### 9.7 数据校验

发布前必须由脚本校验 `report-data.json`，任一项不通过就不得渲染或发布：

- 所有必填字段存在且类型正确；`requirements` 非空、去重、升序；`meta.requirements` 与 `meta.requirementKey` 一致；阶段文档、源需求文档与 TC 用例保留完整需求号且至少与目标需求集合有交集；问题 `requirements` 属于目标需求集合。
- 文档问题有合法 `stage`、`evidenceLevel`，没有代码视角字段冲突；代码问题有合法 `perspective`、`repo`、`relatedPerspectives`，不包含文档证据等级。
- `dimensions` 为非空且不超过 2 个的合法词表值；`severity`、`needsDecision`、`recorder` 合法；`recommendation`、`fixPlan` 非空，`acceptance` 为非空字符串数组。
- 每条问题至少一条证据，`ref` 与 `quote` 非空，路径、行号、SHA 与本次快照可对应，`quote` 满足 §6.2 连续逐字规则（展示标记等价允许，`#fragment` / `:行号` 定位未命中回退全文精确匹配）；`.docx` / `.pdf` 从 `source-text` 索引或解析器提取文本校验；发现凭据或敏感信息则阻断。`validate` 一次性报告所有字段错误与证据错误，不因存在字段错误而跳过证据校验。
- 问题编号在各自区域内唯一；文档问题 ID 以 `DOC-` 开头，代码问题 ID 以 `CODE-` 开头；`area` 与编号前缀一致。
- `meta.scopeGroups` 与阶段文档实际路径一致；目录分桶符合 §2.4；统计数字与问题、文档、提交明细一致。
- `execution` 中 `requested`、`requestSource`、`status`、`progress`、`evidence` 满足状态组合约束；未请求时对应结果为 `null`，已请求但非 `COMPLETED` 时不得伪造主指标。
- UT 结果满足 §7 的归一化、模块、覆盖率与对比规则；TC 结果满足 §8 的全量计划、状态计数、API 造数与证据规则。
- 在 run 上下文下（`build-report`、`validate --run`、`render`、`publish`），必须回读 `<run-dir>/ut-result.json`、`<run-dir>/tc-result.json` 与 `run_dir/evidence/`：结果数据须与 `utData` / `tcData` 一致；UT 模块证据目录须包含 `summary.json`、`command.json`、`run.log` 且 `summary.json` 的 `actual`、（存在时的）`changed` 与单测计数一致；TC 证据目录须存在，`screenshots`、`browserLogs`、`createdObjects`、`readOnlyAssertions` 须与证据文件及日志条目一致；非完成态引用的 `evidence.evidencePath` 也须真实存在。仅 `validate --data` 的独立结构校验不具备该能力，不得用于替代发布前校验。
- `execution.ut.moduleOutcomes` 仅允许在 `execution.ut.status` 为 `PARTIAL` / `FAILED` 时出现，字段、分类和 null 规则见 §7.4（可选展示字段 `sublabel`、`record`、`changed`、`failures` 仅允许用于已完成模块）；在 run 上下文下必须与 `ut-result.json` 的 `moduleOutcomes`（及其 `data.modules` 归一化派生值）一致，非空 `evidencePath` 必须真实存在且属于本 run，完成项的 `actual` / `changed`（如携带）/ `tests` 必须与对应 `summary.json` 一致。
- 问题数据中不存在结论、放行、状态、复核、负责人字段，也不存在旧模型遗留的决定字段；负责人只由 `meta.requirementOwners` 派生，`execution` 中的状态仅表示 UT / TC 扩展执行状态；`report-data.json` 是渲染唯一数据源。

### 9.8 输出路径与命名

报告根目录默认 `docs/审查报告/`，实际可由技能配置覆盖。一次审查产生：

```text
<report_root>/<端或跨端>/<模块或跨模块>/
  <requirement_key>-<YYYYMMDD-HHmmss>-审查报告.html
  <requirement_key>-<YYYYMMDD-HHmmss>-data/
    report-data.json
    TC-evidence/
      <TC编号或dNN-TC编号>/
        <截图文件>.png
```

- 时间戳使用 `Asia/Shanghai` 的本地时间，精确到秒。
- HTML 文件放在上述目录；同次渲染的最终数据放在同级、同时间戳的 `-data/` 目录中，目录只保留 `report-data.json` 与 `TC-evidence/` 下的 PNG 截图，不生成 `evidence-summary.json`，不重复存 HTML、Markdown、旧版数据、原始 XML、`.log` 或 `tc-plan.json` 等过程文件（这些只留在本地 run 目录）。
- 同一需求集合多次审查按时间戳保留历史 HTML 与数据目录；不覆盖其他需求集合、其他端或模块的报告。
- 数据文件名固定为 `report-data.json`，其内容注入 HTML 与 Markdown 模板时不得改写业务含义。
- 同一渲染过程在 run 目录生成 `<requirement_key>-审查报告.md`，供更新 Cumora 当前主文档；Markdown 不进入报告仓库的 `-data/` 目录。

### 9.9 发布与历史

- **HTML、数据与证据**：提交到文档仓库的 `test` 分支。发布前重新核验远端，基于最新 `origin/test` 创建独立发布 worktree 将本次产物写入；只允许改动 `docs/审查报告/`，不更动需求文档、业务代码、他人报告或已有 `.data` 历史清理状态。远端前进时基于最新树重放，最多重试 2 次，禁止 force push、禁止改动开发者主工作区。提交信息使用 `docs(review): #0000 add <YYYYMMDD-HHmmss>`（用占位 ID `#0000` 通过文档仓 `commit-msg` hook，不绑定具体需求号）。
- **TC 截图证据**：`render` 将报告引用的 PNG 截图复制到 `-data/TC-evidence/<子目录>/` 并把相对路径写入 `report-data.json` 的 `cases[].screenshots`；`publish` 发布这些 PNG，供 HTML 弹窗通过同次相对路径 `./<...>-data/TC-evidence/...` 加载。`evidence-summary.json` 不再生成或发布（`publish.evidence` 配置停用）。JUnit XML、覆盖率 JSON/XML、`.staging`、日志文件（`.log` / `browser.log` / `api.log` / `db.log`）、`tc-plan.json` 与 `tc-actions.json` 只保留在本地 `<run-dir>/evidence/` 等运行目录，绝不进入 Git。
- **不发布 `.data` 目录**：文档仓库只保留审查报告 HTML、`-data/report-data.json` 和 `-data/TC-evidence/**/*.png`。文档仓库 `.gitignore` 必须继续忽略 `.data/` 与 `.staging/`，保留对 `report-data.json` 的 `!` 白名单即可（`TC-evidence/**/*.png` 不被忽略，普通 `git add` 即可）；`publish` 不创建、不删除、不恢复 `.data/` 下任何文件。
- **Git 暂存与普通路径**：`publish` 只把通过范围校验（严格位于 `<report_root>/` 内）的目标 HTML、`report-data.json` 与 `TC-evidence/**/*.png` 加入暂存清单，随后统一调用普通 `git -C <worktree> add -- <paths>`（自动分批、按 UTF-16 字符数控制命令长度），不使用 `-f`、不设置 `core.longpaths=true`；`git diff --cached` 复核暂存路径必须严格等于上述预期清单，且不包含 `.data/`、`.staging/`、`*.xml`、`*.log` 或 `report-data.json` 以外的 `.json`。`manifest.publish` 在 `local_only` / `published` / `publish_pending` 三种结果中均记录 `forcedAdd: false` 与 `longPaths: false`，成功时 `manifest.publish.evidence` 记录 `{"mode": "tc_screenshots", "path": ".../TC-evidence/", "screenshotCount": N}`。Agent 不得自行 monkeypatch `_git_add_paths`、修改 `.gitignore` 或手改 HTML / `report-data.json` 绕过发布校验。
- **Markdown**：由固定 Markdown 模板用同一份 `report-data.json` 渲染，发布到 Cumora 云文档。同一 `requirement_key` 只维护一份当前主文档，文件名 `<requirement_key>-审查报告.md`；新一次审查更新覆盖为最近一次结果，不在 Cumora 建时间戳历史。历史以文档仓库中带时间戳的 HTML 与数据目录为准。
- **完成判定**：HTML 推送后核对远端提交与全部应发布文件存在，再完成 Cumora 文档创建或更新并核对写入结果。任一步失败都不向触发人声称已完整发布，应明确说明成功部分与失败原因；失败时保留本次生成产物，不写虚假链接。
- **历史口径**：已发布的 `-data/report-data.json` 是 UT “基线 / 上次”的权威历史来源；不维护第二套历史数据库。同一需求集合、同一次 run 不重复计入历史；发布失败不得记为已完成历史，对比只使用远端核验成功的历史报告。
- **内容约束**：HTML 的脚本、样式与数据内嵌，不依赖外部网络资源；截图通过同次 `-data/TC-evidence/` 相对路径在本地 `file://` 与线上均可查看。报告与证据不出现凭据、个人敏感信息、本机绝对路径或被刻意隐藏的 AI 判定。

---

## 十、Runner 行为契约

### 10.1 初始化

- 每次审查均通过 `init-run` 建立独立 run 和快照。重新审查同一批需求也要使用新的 `run_id` 与 `run_dir`；已有目录不可覆盖。
- 每个 run 只允许一次扫描尝试。首次 `scan` 传齐所有 `--dependency`，在跨进程锁内将 `run-manifest.json` 的 `scan_status` 从 `pending` 改为 `running`，结束后记录 `ok`、`failed` 或 `not_found`。重复调用在写入前被拒绝，保留首次结果。
- 恢复任务时，`running` 等待在途扫描，`ok` 复用本次范围继续后续步骤。扫描失败、无命中、确认进程中断或需调整扫描范围时，必须通过 `init-run` 新建 run 才能再次扫描。已有范围内的 TC 补跑、报告再生成及发布重试沿用本次 run。
- `init-run` 接收需求号集合与 `--no-ut` / `--no-tc`，写入 `run-manifest.json` 的 `execution`、结果文件路径与证据目录。
- 默认 `execution.ut.requested=true`、`execution.tc.requested=true`；显式关闭项记录为 `requested=false`、`status=SKIPPED_BY_USER` 与对应 `requestSource`，不得声称执行失败或 `0%`。
- 远端核验、只读快照和范围输入仍按 §2.3、§5.1 执行；基础快照失败中止整个 run。
- `doctor` 对 TC 环境仅告警并给出 `checks.tc_environment.blockingForTc` / `blockingForAppTc`；Nova 发现 `blockingForTc=true` 时需向触发人说明执行 TC 将在 `discover-api` 阻断，并提供修复配置或显式 `--no-tc` 的选择。

### 10.2 扩展执行

- `execute-ut` 只在 `execution.ut.requested=true` 时运行；未请求时直接保持 `SKIPPED_BY_USER`。
- `discover-api`、`prepare-tc-plan`、`execute-tc` 同样受 `execution.tc.requested` 控制，未请求时不得扫描或执行。
- Nova 先根据阶段四文档生成完整 `tc-actions.json`，再运行 `prepare-tc-plan --actions ...`。每个用例优先用 `reuseOrCreate` 复用已有业务数据、缺失时映射能力清单中 `allowed=true` 的业务 API 逐级造数、受控浏览器动作与断言；只有确认存在硬红线阻断或真实造数断链时才填写 `blockedReason`。不得跳过用例或绕过计划直接写数据库。
- `execute-tc` 在同一 run 内执行计划并按 §8.2 保存 TaskSpace 会话与证据：无可确认安全用例或预检 `N=1` 时按计划顺序单 worker 串行；命中安全池时按预检自动启用同一专用 profile 下的多 worker 并行，主 worker 先执行串行车道，安全池由各 worker 动态领取，结果按计划顺序写回。常规执行阶段不得改写计划动作、预期或阶段四文档。首轮完成后如需针对 `blocked` 用例做参数修正补跑，只能按 §8.7 通过 `prepare-tc-plan --retry` 与 `execute-tc --retry-blocked` 进行。
- `run-manifest.json` 的所有写入统一经 `review_common.update_run_manifest(run_dir, mutator)`：在跨进程文件锁（Windows `msvcrt` / POSIX `fcntl`）内重新读取最新 manifest，只修改本次命令所属子树（如 `execution.<kind>`、`paths.<kind>_result`、`paths.tc_plan*`），写临时文件后 `os.replace` 原子替换；长任务不在开始时持锁。`execute-ut` 与 `execute-tc` 可并行运行而互不覆盖 `execution` / `paths`；旧版本执行器在未更新前仍不得同时后台启动二者。
- 自愈：`build-report`、`validate --run`、`render`、`publish` 开始前执行 `reconcile_execution_from_results(run_dir)`，当 `<run-dir>/<kind>-result.json` 存在时按结果文件回填 manifest 的 `execution.<kind>` 的 `status` / `message` / `progress` / `evidence`（`requested=false` 的显式跳过项不回填），避免偶发竞态后必须人工修复 manifest。

### 10.3 收口与渲染

- `build-report`、`validate --run`（报告校验）、`render`、`publish`（含 `--dry-run`）都要求 `scan_status=ok`、`change-set.json` 的 `run_id` 与当前任务一致、`docs-index.json` 状态为 `ok`。缺失或不符时停止。
- `build-report` 读取 `manifest.execution`；已请求且存在 `<run-dir>/ut-result.json` / `tc-result.json` 时校验并归一化；已请求但缺少结果文件时记为 `BLOCKED`，不伪造指标；未请求时保持 `SKIPPED_BY_USER` 并忽略残留结果文件。
- `build-report` 为 UT 计算 `scopeKey` 和历史 `comparison`，写入唯一 `report-data.json`。
- `build-report` 同时根据 `run-manifest.created_at`、`merged-issues.json` 最后写入时间、报告生成时刻、`ut-result.json` / `tc-result.json` 计算并写入 `report-data.json` 的 `timings`（见 §9.2），不改动工作流步骤，也不要求手工填写耗时。
- `validate --run`（不带 `--issues`）与 `render` 以 `report-data.json` 为唯一报告数据源，不得绕过契约、手改 `report-data.json` 或临时拼接 HTML / Markdown。
- `validate` 支持三种互斥输入模式：
  - `validate --run <run-dir>`：读取并交叉核验 `<run-dir>/report-data.json`、manifest、`change-set.json`、`docs-index.json`、`ut-result.json` / `tc-result.json` 与证据目录（发布前权威校验）。
  - `validate --data <file>`：仅做独立结构与字段/证据形式校验（无 run 快照上下文，不能替代 `--run`）。
  - `validate --run <run-dir> --issues <json-file>`：证据与角色输出预检。`<json-file>` 支持问题数组、`{"issues":[...]}` 或完整角色输出 `agents/<role>.json`（含 `id: null` 的角色内草稿）；校验每个问题的字段 schema（有 `jsonschema` 时按 `role-output.schema.json` 的 issue 定义，缺 `jsonschema` 时仍做非空与证据检查）、`ref` / `quote` 非空以及 §6.2 证据匹配，返回 `{ok, run_id, checkedIssues, errors, warnings}`。角色分派回收后和合并成 `merged-issues.json` 后均应先跑此预检，全部 `ok=true` 再进入 `build-report`。
- 任何修复（引文、字段、`moduleOutcomes` 或执行结果）都必须修改源头输入后重新运行 `validate` / `build-report` / `render` / `publish`，禁止直接编辑已渲染的 HTML 或 `rendered/` 下的 `report-data.json`。
- `render` 必须注入固定 v6 模板、样式与脚本，并同时产出 HTML、可交互数据与供 Cumora 更新的 Markdown。

---

## 十一、停止与降级边界

### 11.1 核心审查停止条件

核心审查遇到以下情况停止并反馈触发人，不硬跑、不生成残缺报告：

- `doctor` 有阻断错误，或任一配置仓远端核验失败；
- 消息需求号有歧义，或 `!4187` 被当成需求号；
- 业务仓全部无关联提交；
- 没有任何命中的阶段一至阶段四文档；
- 被阶段文档引用的源需求文件缺失、格式不支持或无法读取；
- `validate` 有错误、发现敏感信息或凭据，或 `publish` 发现范围外改动且重试仍失败。

### 11.2 扩展停止与降级

- UT 单测断言失败但命令完整结束：保留失败数与失败模块，仍可形成覆盖率报告；
- UT 命令异常、覆盖率报告缺失或解析失败：UT 记 `PARTIAL` / `FAILED` / `BLOCKED`，不生成主指标；
- 阶段四文档不符合准入规范：TC 记 `BLOCKED` 且消息含 `DOC_SCHEMA_INVALID`，不执行用例；
- TC API 能力、测试环境或浏览器失败：TC 记 `BLOCKED` / `FAILED`，保留错误摘要与已有证据；
- 某个扩展已请求但未完成时，不得静默改写成“用户选择未执行”；
- 只有审计或明确要求“仅审查”时允许同时 `--no-ut --no-tc`；不得在默认执行失败后改写为跳过；
- 任何扩展都不得修改业务代码、需求文档、阶段文档、开发者工作区或已有创建数据。

停止时用简短消息说明：run-id（如有）、停止环节、原因、需要谁处理。

---

## 十二、完成检查

### 12.1 触发、快照与范围

- [ ] 触发来自明确命令或完成声明；需求号已去重、转整数、升序，形成唯一 `requirement_key`。
- [ ] 所有配置仓库已完成远端核验并有不可变只读快照；未改动开发者主工作区，未使用未同步的本地分支。
- [ ] 代码范围只来自标题命中目标需求号的非合并提交；没有把“最早需求父提交..HEAD”当作范围。
- [ ] 仅正文命中、文件重叠及合并提交仅供参考，扫描结果自动确定范围。
- [ ] 文档范围只包含目标需求的源需求与阶段一至阶段四；未纳入 `_meta`、`审查报告` 或阶段五至阶段七，源需求 `source` 映射已合并去重。
- [ ] 端 / 模块只从阶段文档路径推导，单一报告落库分桶符合规则。

### 12.2 审查执行与问题数据

- [ ] Nova、Atlas、Bram、Iris 都输出实际已检查范围；主审范围没有静默遗漏。
- [ ] 每条问题都有区域、严重级别、是否需人工决策、涉及需求、维度、记录角色与可定位证据；无状态、复核、生命周期、负责人或结论字段。
- [ ] 严重级别符合 §6.3，文档证据等级符合 §6.4，维度均在固定词表内，需人工决策符合 §6.5。
- [ ] `E4` 只作经验性改进建议，没有冒充客观事实缺陷；文档与代码归属规则符合 §4.4。
- [ ] 问题按根因与区域正确去重；文档问题编号为 `DOC-*`、代码问题为 `CODE-*`，各自唯一；合并后严重级别未静默降低。
- [ ] 每个问题的 `requirements` 升序且非空；主需求归属规则一致，跨需求问题未被重复计数。
- [ ] 每条问题保留非空的 `recommendation`、`fixPlan` 与非空 `acceptance`；`recommendation` 未替代为 AI 提示词内容。
- [ ] 负责人由实际纳入提交的作者计算；多提交人全部显示，无提交时为“未指定”；未用文档 owner 替代。
- [ ] 四角色没有直接执行 UT / TC，也没有把覆盖率或运行期结果混入问题数据；测试文件按 §5.1 处理。
- [ ] 各角色输出与 `merged-issues.json` 均已通过 `validate --run <run-dir> --issues ...` 预检；`quote` 为连续逐字原文（无省略号/改写），`.docx` 引文取自提取文本，未把非白名单 `_meta` 文件作为证据 `ref`。

### 12.3 UT 与 TC 扩展执行

- [ ] `manifest.execution` 已记录审查、UT、TC 的请求来源与状态；只有显式参数或配置关闭才记 `SKIPPED_BY_USER`，未将失败改写为跳过。
- [ ] UT 按受影响模块执行完整单测，采集需求变更与整模块的行、分支覆盖率，保留单测数量、失败数、耗时、运行记录和证据。
- [ ] UT 基线 / 上次只使用同需求集合、同统计范围且状态为 `COMPLETED` 的 v6 历史；无历史或范围变化时不显示该项，不填 `0%`。
- [ ] 阶段四文档已按 `STAGE4_TEST_CASE_SPEC.md` 与模板准入；无效时 TC 为 `BLOCKED` 且保留 `DOC_SCHEMA_INVALID`，未执行或改写用例。
- [ ] TC 计划覆盖全部阶段四用例且每例只出现一次，未按 P0 / P1 筛选、删除或临时改写步骤与预期。
- [ ] 测试业务对象只经准入 API 创建，可保留；直接写库为 0，只读断言与对象计数可从执行档案核对，凭据未落盘。
- [ ] TC 用例状态、通过率、证据、TaskSpace 会话与对象前缀可核对；已请求但未完成时保留进度、原因与既有证据，未生成主指标或空图。

### 12.4 数据、渲染与发布

- [ ] 顶部提交、文件、仓库数及每需求统计口径正确；文档数与阶段数正确；需求维度图表按主需求归属且总数与问题总数一致。
- [ ] `report-data.json` 字段、统计与本地快照一致；无凭据、个人敏感信息或本机绝对路径；脚本校验全部通过。
- [ ] HTML 与 Markdown 由固定模板、同一份数据生成；没有手改版式、模块顺序、文案或 AI 自行增加结论。
- [ ] 问题详情保留“建议动作”；AI 提示词以问题类型对应开头，仅包含“现状问题 / 处理方案 / 验收标准”，HTML 可展开并一键复制完整内容，Markdown 用代码块展示相同提示词。
- [ ] 报告固定包含 `01 审查概览`、`02 评审问题`、`03 UT 覆盖率`、`04 TC 真实执行`、`05 评审范围`；未执行或失败状态符合 §9.6，不产生 `0%`、空图或伪造明细。
- [ ] HTML、数据与截图证据位于 `<report_root>/<端或跨端>/<模块或跨模块>/` 规定路径；`-data/` 只含 `report-data.json` 与 `TC-evidence/**/*.png`，不生成或发布 `evidence-summary.json`，不发布 `.data/`、`.staging/`、XML、日志或覆盖率原文。
- [ ] HTML 已在独立发布 worktree 中推送并核验，Markdown 已更新同一需求集合的 Cumora 主文档；任一步失败均如实反馈，未伪造成功或链接。
