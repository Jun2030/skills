# cumora-requirement-review (v6)

面向 Cumora 四个 Agent（Nova、Atlas、Bram、Iris）的需求文档质量、代码质量、UT 覆盖率与阶段四 TC 真实执行技能。完整规范见 `references/spec-v6.md`。

## 能力范围

- 触发：`/review 4187`、`/review #4187`、`/review 4187 4201`，或群内明确“需求已完成 / 开发完成 + 需求号”。默认同时运行审查、UT 覆盖率与 TC 真实执行。
- 显式跳过：`--no-ut`、`--no-tc` 可单独或同时关闭扩展；报告保持 v6 五章节结构，并显示“用户选择未执行”，不生成 `0%` 或空图。
- 审查范围：源需求文档、阶段一至阶段四文档；关联提交代码按代码实现、接口与链路、模块交互、产品体验四个视角审查。
- UT：受影响模块执行完整单测，采集需求变更主口径的行/分支覆盖率与整模块覆盖率；基线与上次取与本次 `scopeKey` 一致的历史 v6 执行中最早与最近一次。
- TC：阶段四 `STAGE4_TEST_CASE_SPEC.md` 有效文档中的全部用例编译为计划，由受控执行器调用可见 `ego-browser`；测试对象仅通过业务 API 创建并可保留，直接写库为 0。
- TC 编号仅在单份阶段四文档内唯一，跨文档可重名；`tc-actions.json` 与结果按 `(documentPath, id)` 区分用例，报告“用例执行明细”在 HTML 与 Markdown 中固定 9 列并常驻显示“归属文档”列。
- 不做：部署版本核验、AC 基线、P0/P1 独立复核、问题状态/生命周期、对审查问题输出通过/不通过结论。
- 输出：统一 `report-data.json`；固定 v6 HTML 模板与固定 Markdown 布局从同一份数据渲染。HTML 放置于 `sekeuitest/docs/审查报告/<端或跨端>/<模块或跨模块>/`，Markdown 更新 Cumora 当前主文档 `<requirement_key>-审查报告.md`。

## 目录

| 路径 | 用途 |
| --- | --- |
| `SKILL.md` | 触发、主流程、命令与硬约束 |
| `references/spec-v6.md` | v6 完整规范：核心审查、UT、TC、报告、Runner、发布与完成检查 |
| `references/roles/*.md` | 四个角色审查职责与输出要求 |
| `references/templates/` | 固定 HTML、V6 CSS/JS 与 Markdown 模板 |
| `references/schemas/` | `report-data`、`change-set`、`run-manifest`、`role-output` 契约 |
| `scripts/review_runner.py` | v6 命令行主入口 |
| `scripts/review_ut.py` | 受影响模块完整单测与 JaCoCo/Istanbul 行、分支覆盖率归一化 |
| `scripts/review_stage4.py` | 阶段四文档准入、用例解析与声明式计划编译 |
| `scripts/review_api_caps.py` | 业务 API 自动发现与失败关闭的造数能力准入 |
| `scripts/review_tc_env.py` | 测试环境配置、只读断言与凭据脱敏 |
| `scripts/review_tc_runner.py` | 隔离 `ego-browser` profile、UI 登录与 TC 计划执行 |
| `scripts/review_evidence.py` | 执行证据脱敏与轻量汇总 JSON 构建（仅发布 `evidence-summary.json`） |
| `scripts/review_common.py` | Git 远端核验、只读快照、front-matter、配置等基础函数 |
| `scripts/review_report.py` | 数据校验、统计计算、固定 HTML/Markdown 渲染 |
| `scripts/install.ps1` | 安装/更新到 Cumora Agent home |

## 快速开始

```powershell
python scripts\review_runner.py doctor --config review.config.json --json
python scripts\review_runner.py init-run --requirements 4187 4201 --config review.config.json --json
python scripts\review_runner.py init-run --requirements 4187 4201 --no-tc --config review.config.json --json
python scripts\review_runner.py scan --run <run-dir> --json
python scripts\review_runner.py index-docs --run <run-dir> --json
python scripts\review_runner.py source-text --run <run-dir> --json

python scripts\review_runner.py execute-ut --run <run-dir> --config review.config.json --json
python scripts\review_runner.py discover-api --run <run-dir> --config review.config.json --json
python scripts\review_runner.py prepare-tc-plan --run <run-dir> --emit-actions-template <run-dir>\tc-actions.template.json --config review.config.json --json
# Nova 按 tc-actions.schema.json 为全部用例填写 <run-dir>\tc-actions.json
python scripts\review_runner.py prepare-tc-plan --run <run-dir> --actions <run-dir>\tc-actions.json --config review.config.json --json
python scripts\review_runner.py execute-tc --run <run-dir> --config review.config.json --json

python scripts\review_runner.py build-report --run <run-dir> --json
python scripts\review_runner.py validate --run <run-dir> --json
python scripts\review_runner.py render --run <run-dir> --json
python scripts\review_runner.py publish --run <run-dir> --dry-run --config review.config.json --json
python scripts\review_runner.py publish --run <run-dir> --yes --config review.config.json --json
python scripts\review_runner.py cleanup --run <run-dir> --yes --json
```

`build-report` 读取 Nova 合并后的 `<run-dir>/merged-issues.json`（问题数组或 `{"issues":[]}`），自动计算负责人、每需求代码统计、端/模块分组、全局统计并校验问题字段与词表。

`build-report` 同时读取已请求扩展的 `<run-dir>/ut-result.json` 与 `<run-dir>/tc-result.json`，计算 UT 基线/上次对比并校验 TC 全量用例、明细汇总与 API 造数约束。结果格式见 `references/spec-v6.md`。

TC 默认每次运行自动创建非默认专用 `ego-browser` profile，所有 worker TaskSpace 共用该 profile，在可见页面登录一次并复用内存中的 token 与菜单上下文；所有 worker 结束后逐个结束 TaskSpace 会话，再只清理本次自建 profile。若需复用固定隔离 profile，可设置 `execution.tc.browserProfileId`。`execute-tc` 每次执行前按本机逻辑 CPU/可用内存与确定性安全分类自动预检并发 worker 数（`N = min(N_safe, N_resource, 可选 --workers M)`，无新增配置键）：仅无造数、无断言 API/DB 断言、无模板变量的纯只读页面断言用例进入安全池并行，其余回主 worker 串行；`--workers` 仅作排障/测试上限，不能突破安全预检与资源预算。`N`、资源预算、安全分类、worker 会话与用例分配写入 `<run-dir>/logs/tc-workers.json` 并随命令输出返回，`tc-result.json` 与报告契约保持不变。测试对象只通过已准入业务 API 创建并可保留，`directWrites=0`；测试库配置仅用于环境识别与只读断言。

每次重新审查都从 `init-run` 创建新 run，即使审查同一批需求也使用新快照。每个 run 只能启动一次 `scan`，首次调用时传齐 `--dependency`。扫描失败、无命中或进程中断后，修正原因再新建 run。已成功扫描的同一次任务可直接恢复后续步骤。

`scan` 自动固定代码范围，只纳入标题命中目标需求号的非合并提交。仅正文命中、后续修改同一文件的无号提交和合并提交仅供参考。Nova 扫描成功后直接继续；所有业务仓均无命中时停止并反馈。

## 安装

```powershell
.\scripts\install.ps1 -AgentHome C:\Users\zijun\.cumora\agents\nova-16f4 -Flavor auto -Force
```

更新时保留 Agent home 下已有的 `review.config.json`。新装时从 `config/review.config.example.json` 创建。

## 验证

以下回归不依赖真实测试环境、浏览器登录态或测试库连接：

```powershell
python -m unittest discover -s tests -p "test_review_*.py" -v
python -c "import pathlib, py_compile; [py_compile.compile(str(p), doraise=True) for p in pathlib.Path('scripts').glob('*.py')]"
node --check references\templates\report.v6.js
```
