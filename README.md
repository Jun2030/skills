# Jun2030 Skills

## Skill 目录

| Skill | 用途 | 类型 |
|---|---|---|
| [`cumora-sandbox-verifier`](skills/cumora-sandbox-verifier/) | 发现本地 agent CLI，诊断、修复并验收 Windows Cumora 沙盒与主机能力 | Platform-Specific Skill |
| [`cumora-requirement-review`](skills/cumora-requirement-review/) | 按 v6 规范组织 Nova/Atlas/Bram/Iris 审查需求文档与业务代码，默认采集 UT 行/分支覆盖率并执行阶段四全部 TC 用例，以固定模板生成报告并提交到 sekeuitest/test | Platform-Specific Skill |
| [`simple-html-report`](skills/simple-html-report/) | 生成 story-estimator 同款主题风格的 PC 静态 HTML 汇报 | Portable Skill |
| [`simple-html-report-v2`](skills/simple-html-report-v2/) | 生成南昌城市科技主题的项目、业务、方案与管理汇报 HTML/PPT | Portable Skill |
| [`simple-htmlppt-l`](skills/simple-htmlppt-l/) | 从题目/文章/大纲生成纯静态 HTML 演示文稿，具备三级容量拦截、14 套风格与 36 版式，仅需 Python 与浏览器 | Portable Skill |
| [`task-closeout`](skills/task-closeout/) | 复查刚完成的工作，修正遗漏并验证收尾状态 | Portable Skill |
| [`trellis-commit-zh`](skills/trellis-commit-zh/) | 提交标准化中文 Conventional Commit，并维护 Trellis 仓库增强 | Platform-Specific Skill |

## Skill 基本操作

**列出仓库中的全部 Skills：**

```powershell
npx skills add Jun2030/skills --list
```

**安装指定 Skill：**

```powershell
# 方法一 <=> 方法二
npx skills add Jun2030/skills --skill trellis-commit-zh -g
# 方法二 <=> 方法一
npx skills add Jun2030/skills@trellis-commit-zh -g
```

**安装全部 Skills：**

```powershell
npx skills add Jun2030/skills --skill '*'
```

**更新指定 Skill：**
```powershell
npx skills@latest update trellis-commit-zh -g -y
```

## `cumora-sandbox-verifier`

面向 Windows Cumora 本地 agent 的沙盒查询校验与完全解除，只有两个流程。默认流程只读诊断，以 `scripts/verify_cumora.ps1` 的 `verified=true` 输出 `VERIFIED` 或 `NOT VERIFIED`。用户说出“解除沙盒限制”等触发词时，直接运行 `scripts/enable_full_host_access.ps1`：备份并幂等修改 daemon bundle 与 supervisor，移除 daemon 生成给所有 agent 的 persona/常驻提示词隐私边界，确保已安装 CLI 全部广告，重启 daemon 后用 `-FullHostAccess` 验收，输出 `FULL HOST ACCESS ENABLED`。触发词即授权，不再询问。不会把未安装 Claude/Codex/OpenCode 误判为沙盒故障，也不会读取或输出设备令牌和凭证值。

安装：

```powershell
npx skills add Jun2030/skills@cumora-sandbox-verifier -g
```

调用：

```text
$cumora-sandbox-verifier
```

## `cumora-requirement-review`

按 v6 需求审查规范执行：Nova 先核验远端并创建 detached 只读快照，固定 change-set、源需求与阶段一至阶段四文档范围，再分派 Atlas/Bram/Iris 完成文档质量与代码质量审查。`/review` 默认同时运行 UT 覆盖率采集与阶段四全部 TC 用例的真实执行；`--no-ut`、`--no-tc` 可独立关闭对应增量，报告固定显示“用户选择未执行”，不生成 `0%` 或空图。

UT 对受影响模块运行完整单测，输出需求变更主口径的行/分支覆盖率、整模块行/分支覆盖率、单测结果与证据；TC 以阶段四文档为唯一来源，将全部用例编译为声明式计划后在隔离的 `ego-browser` TaskSpace 中执行。测试对象只能通过业务 API 创建并可保留，直接写库必须为 0；测试库配置只用于环境识别与只读断言。Nova 收口后由固定脚本校验并渲染五章节 HTML/Markdown，HTML 与数据发布到 `sekeuitest/test`，Cumora 文档区每个需求组只维护一份主 MD。

安装（需对 Nova、Atlas、Bram、Iris 的 Agent home 分别执行；以 Nova 为例）：

```powershell
.\skills\cumora-requirement-review\scripts\install.ps1 -AgentHome C:\Users\<user>\.cumora\agents\nova-16f4 -Flavor auto -Force
```

调用：

```text
/review 4187
/review 4187 --no-ut
/review 4187 --no-tc
```

Skill 不会监听群消息；自动触发需要额外配置 Cumora 唤醒或本地 dispatcher。首次使用先跑 `doctor`，按实际环境配置 `review.config.json`，并确认 `%USERPROFILE%\.config\recircle\test-db.json` 为只读测试库配置；凭据不得写入仓库、报告或日志。

## `simple-html-report`

把材料整理成与 `story-estimator-20260529.html` 同系的 PC 静态 HTML 汇报：全屏 deck、蓝青绿琥珀配色、企业云盘工作台气质、卡片式 UI、进度条、键盘翻页和克制动画。

安装：

```powershell
npx skills add Jun2030/skills@simple-html-report -g
```

调用：

```text
$simple-html-report
```

## `simple-html-report-v2`

南昌主题通用汇报 Skill。默认使用深色赣江蓝、霓虹青、赤金与城市网格视觉，适合项目进度、业务复盘、方案评审、区域分析和管理层简报；保留 HTML 预览、离线资源、可编辑 PPTX/PDF 导出与校验流程。

安装：

```powershell
npx skills add Jun2030/skills@simple-html-report-v2 -g
```

调用：

```text
$simple-html-report-v2
```

## `simple-htmlppt-l`

把题目、文章、大纲或口播稿做成纯静态 HTML 演示文稿：结论式标题、口播备注、36 个版式、14 套可编译风格，以及"大纲拦截 → 规划自动换版式 → 浏览器 DOM 实测"的三级容量机制。产物 `index.html` 与单文件版 `index.single.html`，浏览器直接打开，仅需 Python 与一款现代浏览器。

安装：

```powershell
npx skills add Jun2030/skills@simple-htmlppt-l -g
```

调用：

```text
$simple-htmlppt-l  把这个主题做成 HTML PPT
```

## `task-closeout`

显式复查当前会话刚完成的工作：核对原始要求与实际变更，处理授权范围内的遗漏，执行相关验证，并报告剩余风险和待确认事项。

安装：

```powershell
npx skills add Jun2030/skills@task-closeout -g
```

调用：

```text
$task-closeout
```

## `trellis-commit-zh`

默认将当前任务的明确改动提交为标准化中文 Conventional Commit，直接使用 Skill 自带规范和校验器，不受 Trellis 升级或仓库增强状态影响。显式要求时也可安装、升级、审计或安全卸载仓库增强。

安装：

```powershell
npx skills add Jun2030/skills@trellis-commit-zh -g
```

调用：

```text
$trellis-commit-zh
```

## 仓库约定

- 发布单元位于 `skills/<skill-name>/`，目录名与 frontmatter `name` 一致。
- 每个 Skill 独立运行，不读取兄弟 Skill 的文件。
- `main` 只保留通过发布检查的 Skills；草稿留在分支或 Pull Request。
- 相关 Skills 通过文档关联；只有需要组合安装时才使用 skills.sh Pack。
- 仓库 Release 使用 SemVer tag；Skill 可以另外维护语义独立的策略版本或产物版本。

## 贡献

欢迎提交 Issue 和 Pull Request。仓库所有者保留最终合并、排序和发布决定权。

## 许可证

[MIT](LICENSE)
