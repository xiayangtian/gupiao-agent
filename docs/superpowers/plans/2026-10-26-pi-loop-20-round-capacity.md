# Pi 改进闭环 20 轮容量实施计划

> **For agentic workers:** 按本计划逐任务实施，先写失败测试；本阶段控制器代码不由 Pi 自己修改，须由维护实现者独立完成并审查。

**目标：** 将 Pi loop 的默认轮数与硬上限统一提升到 20，且不扩大工具、网络、沙箱或单轮重试权限。

**架构：** `scripts/pi_improvement/models.py` 中唯一 `MAX_ROUNDS` 驱动 CLI、RunConfig、失败诊断、runner/worktree 校验与 controller；测试和文档共享该常量/契约。默认运行 20 轮，参数仍可选 1–20；现有 `no_issue`、验证失败、安全阻断、超时停止语义不变，每轮最多 1 次修复，故调用上限为 40。

**技术栈：** Python 3.12、pytest、macOS `sandbox-exec`、固定 Pi CLI 测试替身。

**设计：** `docs/superpowers/specs/2026-10-26-pi-loop-20-round-capacity-design.md`

## 全局约束

- 不读取、写入、复制或清理主工作区受保护的 `data/`、`reports/`、`.pi/` 与其它用户未提交内容。
- 不调用真实金融 Provider/MCP/WebSearch；Pi 本身仍只有仓库工具，测试必须在固定 OS sandbox 内 fail closed。
- 每轮最多一次初始调用 + 一次验证失败修复；不得增加 timeout、重试或外部调用授权。
- 所有老 Pi run branch/worktree/report 原样保留；本阶段使用新、唯一的人工实施分支 `pi-loop-20-round-capacity-20261026`。
- 用户要求阶段 A 合并验证完成后自动启动阶段 B loop；启动前须运行 no-model preflight 并确认目标 run id 唯一。

---

## 文件职责图

| 文件 | 职责 |
| --- | --- |
| `scripts/pi_improvement/models.py` | 唯一轮数常量、RunConfig 与诊断轮号边界 |
| `scripts/pi_improvement/cli.py` | `--max-rounds` 默认值及 1–20 CLI 边界 |
| `scripts/pi_improvement/controller.py` | 控制器最多执行 config 指定轮数，保留所有提前停止条件 |
| `scripts/pi_improvement/pi_runner.py` | 面向 Pi 的轮数提示及输入验证 |
| `scripts/pi_improvement/worktree.py` | 轮次提交编号边界 |
| `tests/unit/test_pi_improvement_*.py` | 边界、20 轮、提前停止与修复调用上限回归 |
| `docs/pi-improvement-loop.md` | 用户可见 CLI 默认、上限和最多 40 次模型调用说明 |
| `docs/superpowers/DESIGN-REGISTRY.md`、`docs/FEATURE-CATALOG.md` | 阶段状态与合并后功能导航 |

## Task 1：先增加 20 轮契约的失败测试

**文件：**
- 修改：`tests/unit/test_pi_improvement_cli.py`
- 修改：`tests/unit/test_pi_improvement_controller.py`
- 修改：`tests/unit/test_pi_improvement_runner.py`
- 修改：`tests/unit/test_pi_improvement_worktree.py`
- 创建：`tests/unit/test_pi_improvement_models.py`（当前没有独立模型边界测试文件）

- [ ] CLI 默认 `20`、接受 `20`、拒绝 `0` 和 `21`，仍接受 `1` 和 `5`；在 `tests/unit/test_pi_improvement_models.py` 验证 RunConfig 默认/显式 `20` 可构造，`21` 和 `True` 拒绝；`PiFailureDiagnostic` 接受轮号 `20` 并拒绝 `21`。
- [ ] controller 的 fake Pi 在 `max_rounds=20` 时最多提交 20 个已验证轮次，`stop_reason=max_rounds`，初始调用恰为 20 次且无修复时提交 20 次。
- [ ] 参数 `max_rounds=20` 时分别在轮 1、6、20 返回 `no_issue`，控制器即时停止且不执行该轮测试/提交；保留旧的验证失败后只修复一次行为，20 轮中各轮最多两次 Pi 调用。
- [ ] runner 生成提示显示 `Round: N of 20`；round 20 可提交，round 21 被拒绝。worktree 的 `commit_round` 接受 20、拒绝 21。
- [ ] 先执行下列定向 host 测试，确认新断言因现有限制失败：

```bash
python3 -m pytest tests/unit/test_pi_improvement_cli.py tests/unit/test_pi_improvement_controller.py tests/unit/test_pi_improvement_runner.py tests/unit/test_pi_improvement_worktree.py -q
```

## Task 2：统一实现 20 轮边界

- [ ] `models.py` 将 `MAX_ROUNDS` 设为 `20`，`RunConfig` 与 `PiFailureDiagnostic` 错误说明引用该常量，不再出现轮数硬编码 `5`。
- [ ] `cli.py` 已用 `MAX_ROUNDS` 驱动 choices/default；验证 parser 不残留 5 上限，并保持输入错误在创建 Pi 依赖/子进程前失败。
- [ ] `pi_runner.py` 导入/使用 `MAX_ROUNDS`，prompt 显示当前最大轮数而非字符串常量 5，报告 round-number 校验接受 1–20。
- [ ] `worktree.py` 引用同一个 `MAX_ROUNDS` 校验提交轮号；controller 继续以 `config.max_rounds` 迭代并以 `MAX_ROUNDS` 防御不合法配置。
- [ ] 不修改 `MAX_TEST_PATHS`、固定 pytest allowlist、最多一次 repair、路径保护、Pi 工具清单或 sandbox。
- [ ] 重跑 Task 1 四个文件；全部通过后再进文档任务。

## Task 3：同步 CLI 文档和设计状态

- [ ] 更新 `docs/pi-improvement-loop.md`：默认与最大轮数 20、`--max-rounds` 允许 1–20、20 轮最多 40 次 Pi 调用；保留 `no_issue` 提前停止和 sandbox 失败即停止说明。
- [ ] 在 `docs/superpowers/DESIGN-REGISTRY.md` 更新阶段 A 状态/实际分支，并保持阶段 B 为 `待实现`；不得把两个阶段合为一个已完成状态。
- [ ] 在 `docs/FEATURE-CATALOG.md` 的 Pi loop 条目记录本次合并 SHA、20 轮配置、边界/隔离不变的兼容影响及实际验证命令。
- [ ] 运行 `git diff --check` 与 `tests/unit/test_design_registry.py`。

## Task 4：隔离 OS sandbox 验证与阶段交接

- [ ] 在清洁、无 `data/` 和凭据文件的验证 worktree 使用固定 OS sandbox 验证以下路径：

```bash
python3 -m scripts.pi_improvement.validation --worktree "$PWD" \
  --test-path tests/unit/test_pi_improvement_cli.py \
  --test-path tests/unit/test_pi_improvement_controller.py \
  --test-path tests/unit/test_pi_improvement_models.py \
  --test-path tests/unit/test_pi_improvement_runner.py \
  --test-path tests/unit/test_pi_improvement_worktree.py \
  --test-path tests/unit/test_design_registry.py
```

- [ ] sandbox 返回 blocked/unavailable 即停止；不得使用无沙箱 pytest 作为交付证明。保留并报告现有三方依赖弃用警告。
- [ ] 确认目标分支仅包含上述路径，`git diff --check` 通过；按项目流程合入本地 `main`，不 push。
- [ ] `./status.sh`/`/api/health` 复核后按本地服务更新规则重启当前项目服务并确认 HTTP 200、PID 和工作目录。该阶段没有聊天运行时语义变化。
- [ ] 只有合入、聚焦验证和本地服务健康检查都完成，才将阶段 A 标 `已实现`；随后立刻运行 `python3 -m scripts.pi_improvement.cli --preflight --base-ref main --run-id chat-analysis-coverage-20261026`。确认分支/worktree/report 唯一、sandbox 可用、main 改动摘要符合保护要求后，自动启动阶段 B 的 20 轮 Pi loop；此时不调用 MCP/WebSearch/真实应用回答模型。

## 阶段交接成功判据

阶段 A 只有在默认/上限/20轮 controller、early `no_issue`、round-20 repair、sandbox、文档与设计台账均通过，且 local main 已集成后才完成。阶段 B loop 目标 run id 为 `chat-analysis-coverage-20261026`；其分支/worktree/report 按现有 CLI 命名自动生成并保留。

## 2026-10-27 实施补正：扩展工具轮次边界

- 初次实施遗漏了 `pi_tools.ts` 与 `pi_tools_core.mjs`：两处仍硬编码 5 轮，导致主控制器到第 6 轮时扩展确定性失败。
- 修复 `8229d33` 由 Python runner 将共享 `MAX_ROUNDS` 传入可信扩展环境；入口解析并传递 `maxRounds`，核心工具以其校验 `roundNumber`。工具、网络和沙箱权限不变。
- 固定 OS sandbox 聚焦回归（CLI/controller/models/runner/worktree/tools/design registry）125 passed；`node --check scripts/pi_improvement/pi_tools_core.mjs` 和 `git diff --check` 通过。
