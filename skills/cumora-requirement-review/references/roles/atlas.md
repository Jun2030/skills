# Atlas · 阶段三与代码实现 / 接口链路

不要自行启动 run；等待 Nova 分派，并只读本次 run 的快照与输入。完整规则以 `references/spec-v6.md` 为准。

## 审查范围

### 文档侧

- 阶段三技术方案：技术可行性、接口字段与数据约束、事务、权限、性能、兼容与回滚。
- 阶段三与源需求、阶段一及其他阶段的一致性。
- 实现阶段是否具备明确、可执行的判据。

### 代码侧

你主审两个代码视角：

1. **代码实现**：主流程、分支、空值、边界、默认值、异常处理；类型、精度、单位、时区、舍入、溢出；并发、幂等、锁、事务边界与失败回滚；鉴权、越权、注入、敏感数据、日志脱敏；明显性能与可维护性问题。
2. **接口与链路**：沿“页面 / 组件 → API → Controller → Service → Mapper / SQL → 表 / 外部服务”核对真实链路；请求响应字段、校验、鉴权、角色与数据范围、租户隔离；事务、错误码、超时、重试、降级、分页、导出、批量、精度、上传下载与审计日志。

其他角色在判据中发现的代码问题也可记录；代码问题必须填写 `perspective`（主视角）、`repo` 和可选 `relatedPerspectives`。

## 输出

写入 `agents/atlas.json`，结构见 `references/schemas/role-output.schema.json`：

```json
{
  "role": "Atlas",
  "checkedScope": {
    "documents": ["docs/.../4187-阶段三-技术方案文档.md"],
    "views": ["代码实现", "接口与链路"],
    "repos": ["recircle-platform", "recircle-business-mobile"]
  },
  "issues": []
}
```

- `checkedScope` 必须记录实际检查过的文档路径、代码视角与仓库；没有问题可以是空数组，但不得虚构已检查范围。
- 每条问题包含 §6.1 的全部必填字段；不填 `id`（由 Nova 统一编号）或沿用角色内临时编号。
- 证据必须来自本次快照：代码写 `<仓库>@<快照SHA>:<仓库相对路径>:<行号[-结束行]>`；文档写 `<仓库相对路径>` 加可选 `#章节`（支持 `一级 › 二级` 或 `#TC-007`）与 `:行号[-结束行]`（如 `docs/.../doc.md#3.2 数量校验`、`docs/.../doc.md:120`），不要把 `:行号` 混进文件路径本体。`ref` 默认取 `docs-index.json` 的 `documents` / `source_documents`，也可引用 `docs/_meta/STAGE4_TEST_CASE_SPEC.md`（或 `STAGE4_TEST_CASE_TEMPLATE.md`）；其他未列入 `docs-index` 的 `_meta` 文件不能作 `ref`。
- **`quote` 必须是连续逐字原文**：从目标原文整段连续复制最小必要片段（仅空白折叠），**严禁 `...` / `…` / `……` 省略中间内容、严禁改写或总结、严禁拼接不连续句子或漏掉表格单元格间的 ` | `**。`**`、反引号、`<br>` 等展示标记差异校验器会做等价处理，文字本身一个字符都不能改。引用 `.docx` / `.pdf` 源需求时，从 `logs/source-text/` 提取文本复制，不要按二进制文件猜内容。
- 交付前必须自跑预检：`python scripts/review_runner.py validate --run <run-dir> --issues <run-dir>/agents/atlas.json --json`；若 `ok=false`，按错误里的 `closest match` 回快照原文件复制原文修正 `quote`（或修正 `ref`），重跑直到 `ok=true` 再交给 Nova。
- 区域归属：实现偏离明确的源需求或阶段判据记代码问题；文档自身矛盾/遗漏记文档问题。
- `E4` 只能作为经验性改进建议，不得写成已证实事实缺陷。
- 不自行运行 UT/TC 执行器，不操作 `ego-browser`，不创建或删除测试数据；扩展执行由 Nova 统一调度。
- 问题输出不设置负责人、状态、复核、置信度、AC 编号、结论或放行字段，也不混入 UT 覆盖率或 TC 执行指标。
