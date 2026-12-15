# cumora-requirement-review

把 `Cumora需求审查规范-v4` 做成可执行 Skill。完整规范在 `references/spec-v4.md`，执行入口是 `scripts/review_runner.py`。

- 审查对象：5 仓远端核验快照（`sekeuitest`、`recircle-business-mobile`、`recircle-platform-front`、`recircle-platform`、`recircle-workflow`）及其需求阶段文档、阶段四 TC 文档、源需求。
- 产物：运行目录归档到 `sekeuitest/docs/审查报告/<端>/<模块>/<requirement_key>/<run-id>/`，并直接提交到 `sekeuitest` 的 `test` 分支；Cumora 文档区每个 `requirement_key` 只保留一份主 MD。
- 默认策略：**不启用 OCR**（`code_review.ocr_enabled=false`）。Atlas 直接基于 `change-set.json`、快照 diff 与文档审查；`tool_runs` 记录 `ocr: skipped (disabled_by_policy)`，不阻塞流程。
- 门禁：AC 基线确认（关键 AC 必须具名真人确认）、P0/P1 独立复核、唯一变更集、TC 部署版本逐组件核验、检查回执 `review-coverage.json`、R1–R4 结论规则。

## 安装到 Cumora Agent

先确认群里的 Agent home（例如 Nova 为 `C:\Users\zijun\.cumora\agents\nova-16f4`）。安装脚本按目录中实际存在的 `.opencode` / `.claude` / `.agents` 复制 Skill：

```powershell
.\scripts\install.ps1 -AgentHome C:\Users\zijun\.cumora\agents\nova-16f4 -Flavor auto -Force
```

Atlas、Bram、Iris 也要安装同一 Skill，才能加载各自角色规范。`-Force` 更新时会保留目标目录已存在的 `review.config.json`，不会覆盖用户配置。

## 首次配置

直接用仓库运行时手动复制配置：

```powershell
Copy-Item config\review.config.example.json review.config.json
python scripts\review_runner.py doctor --config review.config.json --json
```

按实际机器修改仓库路径、`temp_root`、`quality_toolkit_root`（可为空自动查找 `sk-space-v1` / `new-v1-space`）、`tc` 与 `agents`：

- `code_review.ocr_enabled` 保持 `false`；
- `tc.env` 默认 `v1_test`，从 `sekeuitest/config/v1_test.yml` 解析 Web/移动端地址与公司名，不读取/输出凭据；
- `tc.test_data_version`、`tc.write_allowed`、`tc.account_refs`（只写别名/角色/租户）按测试数据准备情况填写；
- `tc.deployments[]` 逐组件填写本次测试环境实际部署的 commit/构建号/产物哈希/证据；缺失时 `tc-env` 会报 `missing_deployments`，TC 不得判为有效通过；
- `owners` 可选，填写需求/测试 owner 名单；配置后关键 AC 的真人确认人必须属于该名单；
- `gitlab.web_url` 可留空，由 Git 远端推导；链接必须经 HTTP 校验后才会进入报告；
- `agents[].prompt_version` 为 `v4`。旧的 v3 `review.config.json` 仍可读取（缺失字段自动用默认值），但必须补齐 `code_review`、`tc.env`、`tc.deployments` 等 v4 字段后再试跑。

## 手动试跑

```powershell
python scripts\review_runner.py init-run --requirements 4187 --config review.config.json
python scripts\review_runner.py scan --run <run-dir> --config review.config.json
python scripts\review_runner.py index-docs --run <run-dir> --config review.config.json
python scripts\review_runner.py source-text --run <run-dir>
# Nova 写 acceptance-points.json 后：
python scripts\review_runner.py baseline --run <run-dir>
# Atlas/Bram/Iris 写 findings/<role>.json 后：
python scripts\review_runner.py merge-findings --run <run-dir>
# 填 review-coverage.json、更新 acceptance-points.json 的验证字段并重跑 baseline
python scripts\review_runner.py coverage --run <run-dir> --config review.config.json
python scripts\review_runner.py tc-env --run <run-dir> --config review.config.json
python scripts\review_runner.py render --run <run-dir>
python scripts\review_runner.py validate --run <run-dir>
python scripts\review_runner.py publish --run <run-dir> --dry-run --config review.config.json
python scripts\review_runner.py publish --run <run-dir> --yes --config review.config.json
```

`init-run` 会先按 G-08 核对同需求历史 `validated`/`published` run 的 `input_hash`、`change_set_hash`、`baseline_id` 与 `human_state_hash`；全部一致时返回 `reused=true`，不重复创建或发布。`scan` 对 merge 冲突文件默认只纳入与直接需求提交有交集的文件，其余需人工确认后用 `--confirmed-merge <repo:sha>` 纳入。

`publish --yes` 使用独立的 `publish/sekeuitest` worktree，只暂存并提交 `docs/审查报告/`，提交信息为 `docs(review): add run <run-id>`（不含需求号），推送被拒时最多重放重试 2 次，不 force push。`validate` 未通过时不能发布。

试跑结束后清理临时 worktree（保留 run 与已归档证据）：

```powershell
python scripts\review_runner.py cleanup --run <run-dir> --dry-run
python scripts\review_runner.py cleanup --run <run-dir> --yes
```

仅在明确不再需要该 run 时才加 `--delete-run`（仅允许删除 `temp_root` 内的运行目录）；保留策略为每个需求至少保留最近 10 次 run，含 P0 的 run 永不删除。

## 后端 UT

后端覆盖率由 `coverage` 子命令自动调用 `backend_quality_test.py`（Windows 下解析 `mvn.cmd`），按 change-set 的测试文件执行 `evidence` 并按 `changed-production-lines` 收敛。单独调试可用：

```powershell
python scripts\backend_quality_test.py --repo <快照路径> -- evidence --target-ref <父提交> --test-file <测试文件>
```

测试本身失败或未生成 JaCoCo 时，结果如实记为 `not_checked` / `PARTIAL`，原日志保留在 `coverage/platform-tool.log`。

## Cumora 触发

Skill 本身不会监听消息。二选一：

1. **软触发**：在 Nova 的常驻提示里写“看到 `/review <需求号>` 或‘需求已完成 + 需求号’时加载 `cumora-requirement-review`，先 `doctor` 再 `init-run`”。适合试点，但可能漏触发。
2. **硬触发**：让 Cumora 消息触发器或本地 dispatcher 识别消息，创建 Nova 任务并带上 `message_id`、`conversation_id` 与需求号。`message_id` 仅作触发溯源，幂等由 `init-run` 按输入与人工状态哈希判断。推荐生产使用。

只有 Nova 启动 run；Atlas、Bram、Iris 等 Nova 分派。

## 关键限制

- 关键 AC 必须有具名真人确认；非关键 AC 至少非提取者复核。未完成时基线为 `pending_confirmation`，最终不能为“通过/有条件通过”。
- P0/P1 未独立复核时结论为“无法判定”；不能自动降级或跳过复核。
- `tc.deployments` 缺失或与快照不匹配时，受影响 TC 必须为 `invalidated`，关键 AC 不能标已验证通过。
- 脚本按保守策略把任一最低必查项或任一 UT 仓的 `not_checked` 视为可能影响关键结论并进入 R2；不存在“覆盖率低就自动不通过”，但关键变更无有效 UT/TC 证据时不能通过。
- 扫描件 PDF 默认不 OCR；解析失败记为未验证，不阻塞其余审查，也不能据此通过。
- 如果当前进程继承了 `HTTPS_PROXY` 且未排除测试域名，Python/curl 访问内网域名可能失败；脚本的 HTTP 链接校验已绕过代理。必要时只在当前进程清空 `HTTPS_PROXY` 或设置 `NO_PROXY`，不要修改系统代理。
- 如果 Nova 没有 host access 或仓库不在可访问范围内，Skill 无法绕过权限。
