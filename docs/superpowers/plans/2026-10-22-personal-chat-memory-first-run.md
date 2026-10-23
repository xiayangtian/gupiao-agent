# 智能问答个人记忆首次五轮迭代计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to execute this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在用户已审阅的设计约束下，通过已验证的 Pi CLI 改进闭环，最多迭代 5 轮实现独立的个人智能问答记忆能力，并将分支、逐轮提交、验证及报告交给用户审查。

**Architecture:** 从已验证的闭环工具分支显式启动 Pi CLI，外层控制器从本地 `main` 创建独立目标 worktree。Pi 每轮发现并实施一个可验证改进；外层仅运行沙箱内的离线测试，并仅提交验证通过的轮次。

**Tech Stack:** `scripts/pi_improvement/cli.py`、本机 Pi CLI、离线 pytest fixtures、macOS OS sandbox。

**Spec:** `docs/superpowers/specs/2026-10-22-personal-chat-memory-design.md`（§1–§8）

## Global Constraints

> **执行状态（2026-10-23）**：前三次run `chat-memory-first-20261022`、`chat-memory-first-retry-20261023`、`chat-memory-first-loop-20261023` 均在第0轮`pi_error`，产物保留。第四次 `chat-memory-first-resume-20261023` 完成4轮/4次调用：前三轮验证17/30/49 passed并提交9bdc9d7、fcf67a1、fd91435；第4轮因`repo_read`缺分段读取而blocked。第五次 `chat-memory-first-continue-20261023` 因server.py 244989字节超过旧`repo_edit`限制而blocked，无代码改动/验证；报告、worktree保留。Stage1分段读取和大文件精确编辑修复f5df4a9/9559c8b已合入main。用户回复“继续”后，唯一额外Pi轮次`chat-memory-first-edit-20261023`完成问答入口接线，提交f0071bc并以`max_rounds`停止；Pi usage input 78313/output 6943/cost USD 0.4785488，Pi固定sandbox测试136 passed。人工复核发现记忆请求默认AIClient 300秒超时可能超过普通聊天120秒deadline，追加手动修复c4c86e2，为记忆调用设15秒默认/30秒硬上限且不改变共享客户端默认；追加离线host/sandbox测试143 passed。Stage2代码目前仅在目标分支/worktree，所有运行报告保留，未合并、未push、未重启。用户随后明确要求不要单轮停止、应运行至结论；新run `chat-memory-first-complete-20261023` 从已验证Stage2 HEAD 7f722d4派生并完成5轮，stop_reason=max_rounds，逐轮报告未声称产品完整验收。五轮改进均经sandbox验证，Pi总usage input 218349/output 11158/cost USD 0.79615。人工审阅后补充聊天记录删除保持记忆的回归提交34602a4；聚焦host及OS sandbox测试均175 passed、git diff --check通过。静态核查智能问答为唯一记忆调用入口，未进入报告/导出。基于规格和离线证据，未发现剩余实现阻塞；真实模型语义准确率、provider隐私/成本及线上效果仍未验证。新branch/worktree/report保留；未合并、push或重启。旧run artifacts保持不动。随后用户授权最多20个合成情境真实Provider效果评估。唯一情境最终19/20（95%），关键误保存/误删负例全过；持仓更新、目标遗忘、清空等通过，但“解释市盈率”未召回全局简洁回答偏好。两次定向确认发现一例曾被评测器ID映射错误，修正后确认持仓删除正确，偏好召回遗漏仍真实存在。评测只验证记忆决策/背景选择，不生成答案、不证明回答质量；共24次Provider请求（20个唯一情境+4次复核），全部合成数据，首8次usage未保存；可汇总usage input 9892/output 737，接口未返回完整USD成本。故尚未达到期望，获授权启动新修复run `chat-memory-recall-fix-20261023`，base `agent/pi-improvement-chat-memory-recall-base-20261023`，最多5轮；旧branch/worktree/report不覆盖。

- 阶段 1 CLI 的安全、隔离、验证及 fake-Pi 回归先全部通过；否则不启动真实 Pi。
- 最多 5 轮，出现无新问题、不可验证验收、超时、工具错误或一次修复后仍失败时提前停止。
- Pi 只能通过已审查的 worktree 限定文件工具修改；不开放任意 shell、MCP 或自动扩展。
- 代码验证仅在 OS 沙箱中使用离线 fixtures/stubs；无真实应用 Provider 凭据、无网络、无生产配置，不启动 Web 服务。
- Pi 本身使用用户已配置的模型/provider；推理请求和使用成本是本次显式运行的一部分，按可用信息记录。
- 完成后保留分支/worktree/报告供人工审查；不自动合并、推送、部署、重启或清理用户文件。
- 阶段 2 只新增个人问答记忆，不恢复已删除的研究证据/研究决策记忆。

---

## Task 1: 运行前安全前置检查

**Files:**
- Read: `docs/superpowers/specs/2026-10-22-personal-chat-memory-design.md`
- Read: `docs/superpowers/plans/2026-10-22-pi-improvement-loop.md`
- Validate: `scripts/pi_improvement/cli.py`

**Interfaces:**
- 本计划所有相对路径/命令均从阶段 1 worktree `.worktrees/pi-improvement-loop` 执行；该 worktree 是主仓库 `.worktrees/` 的直接子目录。
- Historical CLI contract (already executed; do not rerun): `python3 -m scripts.pi_improvement.cli --goal '优化智能问答记忆' --context-file docs/superpowers/specs/2026-10-22-personal-chat-memory-design.md --base-ref agent/pi-improvement-chat-memory-continuation-base-20261023 --max-rounds 1 --round-timeout-seconds 1200 --run-id chat-memory-first-continue-20261023`。
- Latest completed attempt: branch `agent/pi-improvement-chat-memory-first-continue-20261023`; worktree `.worktrees/pi-improvement-chat-memory-first-continue-20261023`; report `.worktrees/pi-improvement-chat-memory-first-continue-20261023-REPORT.md`; `pi_blocked`, no diff/test. Historical base branch `agent/pi-improvement-chat-memory-continuation-base-20261023` lacks the later repo_edit fix and is not to be reused.
- Completed prior attempt: run-id `chat-memory-first-edit-20261023`; target branch/worktree/report `agent/pi-improvement-chat-memory-first-edit-20261023`, `.worktrees/pi-improvement-chat-memory-first-edit-20261023`, `.worktrees/pi-improvement-chat-memory-first-edit-20261023-REPORT.md`. Fresh base `agent/pi-improvement-chat-memory-edit-base-20261023` used only verified memory commits `9bdc9d7`, `fcf67a1`, `fd91435`; one Pi round completed. Current authorized continuation: run-id `chat-memory-first-complete-20261023`, base `agent/pi-improvement-chat-memory-complete-base-20261023` derived from verified Stage2 HEAD 7f722d4, max 5 rounds; target branch/worktree/report names are reserved and old artifacts remain untouched.

- [ ] **Step 1: 确认阶段 1 验证证据**

读取阶段 1 实施分支的测试报告，确认 loop/path guard/worktree/timeout/sandbox/停止条件测试均通过；若有未解决失败、报告缺失或测试依赖真实 Provider，停止，不得调用真实 Pi。

- [x] **Step 2: 验证基线与隔离工具**

Run: `python3 -m scripts.pi_improvement.cli --preflight --base-ref agent/pi-improvement-chat-memory-continuation-base-20261023 --max-rounds 1 --run-id chat-memory-first-continue-20261023`
Expected/result: preflight `ok=true`; target branch/worktree/report conflict-free, required CLI/sandbox/toolchain checks passed, no model request.

- [ ] **Step 3: 核对命令参数说明**

Run: `python3 -m scripts.pi_improvement.cli --help`
Expected: 显示 `--goal`、`--context-file`、`--base-ref`、`--max-rounds`、`--round-timeout-seconds`、`--run-id` 和 `--preflight`，不提供任意可执行文件覆盖。此命令不创建 worktree、不请求模型。

## Task 2: 显式启动记忆目标的最多五轮改进

**Files:**
- Read-only context: `docs/superpowers/specs/2026-10-22-personal-chat-memory-design.md`
- Generated by controller: `.worktrees/pi-improvement-chat-memory-first-continue-20261023-REPORT.md`
- Changed code: only in `.worktrees/pi-improvement-chat-memory-first-continue-20261023/`

**Interfaces:**
- Goal text: `仅实现已批准设计规格 §5 定义的个人智能问答记忆能力。每轮先指出一个新问题并给出可验证验收，再实施；只改阶段 2 记忆功能，不重写 Pi 闭环，不恢复旧研究记忆，不触碰自动报告/导出。`
- Context file: approved design spec; controller passes its contents in the prompt without copying into target worktree.

- [x] **Step 1: 在用户授权下启动真实 Pi run**

用户已授权自主排障与继续；启动前更新Stage2全局任务台账。以下run已执行并保留：

```bash
python3 -m scripts.pi_improvement.cli \
  --goal '仅实现已批准设计规格 §5 定义的个人智能问答记忆能力；每轮先说明一个新问题及可验证验收，再实施；不重写闭环、不恢复旧研究记忆、不触碰自动报告/导出。' \
  --context-file docs/superpowers/specs/2026-10-22-personal-chat-memory-design.md \
  --base-ref agent/pi-improvement-chat-memory-continuation-base-20261023 \
  --max-rounds 1 --round-timeout-seconds 1200 \
  --run-id chat-memory-first-continue-20261023
```

Actual: 控制器返回唯一目标branch/worktree/report上述路径，`stop_reason=pi_blocked`、1轮、0提交。base包含main上的有界repo_read及前三个已验证记忆提交；未复制主工作区用户数据。

- [x] **Step 2: 观察有限轮次状态，不介入代码修改**

报告显示入口接线未实施：`repo_edit`拒绝约245 KB的`webapp/server.py`，超过24 KiB编辑限制。Pi未绕过工具边界；临时修改已还原；没有文件修改、验证或提交。usage：input 66852、output 2981、USD 0.2921412。

- [x] **Step 3: 停止后核验交付边界**

检查目标worktree状态：分支正确，未提交改动为空；报告保留`pi_blocked`轮次。尚未合并Stage2功能、push、重启服务或清理用户数据。

- [x] **Step 4: 执行用户新授权的唯一额外轮次并交付审查**

在no-model preflight通过后，唯一授权的真实Pi run `chat-memory-first-edit-20261023`完成1轮并以`max_rounds`停止，提交f0071bc完成问答接线；报告 `.worktrees/pi-improvement-chat-memory-first-edit-20261023-REPORT.md` 保留。Pi usage input 78313/output 6943/cost USD 0.4785488，原run OS sandbox验证136 passed。人工复核发现记忆请求使用AIClient 300秒默认timeout可能超过普通问答120秒deadline，故追加人工修复commit c4c86e2：增加单次请求timeout override，并为记忆调用设15秒默认、30秒硬上限，不改变共享客户端默认。追加离线host/sandbox验证：`python3 -m pytest tests/unit/test_chat_memory_wiring.py tests/unit/test_chat_memory.py tests/unit/test_chat_memory_service.py tests/unit/test_chat_memory_store.py tests/unit/test_rag_qa.py tests/unit/test_chat_context_budget.py tests/unit/test_ai_client.py -q`，143 passed；OS sandbox同组测试143 passed；`git diff --check`通过。已停止所有真实Pi调用。目标分支/worktree保留供人工审查，不自动合并Stage2功能、push或重启服务。

- [x] **Step 5: 按新授权完整续跑并给出结论**

用户于2026-10-23明确要求“别跑一轮就停了，我是要跑完出结论了再说”。从已验证交付HEAD 7f722d4创建base `agent/pi-improvement-chat-memory-complete-base-20261023` 并通过no-model preflight后，按最多5轮执行真实Pi run `chat-memory-first-complete-20261023`。结果：5/5轮，`stop_reason=max_rounds`，提交cb719ca、8893849、fa00cf6、40654f8、aa34b67，逐轮OS sandbox分别146/150/152/151/160 passed。Pi usage合计input 218349/output 11158/cost USD 0.79615。报告 `.worktrees/pi-improvement-chat-memory-first-complete-20261023-REPORT.md` 保留。

Pi达到五轮上限而未返回`no_issue`；人工审查发现设计验收第3项“删除聊天记录不删除独立记忆”缺少直接集成回归，补充测试提交34602a4。最终host与OS sandbox聚焦测试同为175 passed，`git diff --check`通过。源码检索确认记忆服务只在智能问答流调用，不接入报告/导出。结合实现、测试及spec逐项核验，当前未发现其他实现阻塞；不能据离线测试声称真实模型语义准确率、provider隐私/实际成本或线上效果已验证。新branch/worktree/report保留供人工审查；未合并、push或重启服务，旧run artifacts保持完整。

- [x] **Step 6: 修复真实模型漏召回的全局回答偏好**

合成数据真实Provider评估（model `deepseek-flash`）显示20个唯一场景中19个符合预期（95%），安全负例无误保存/误删；定向确认“忘记持仓”正确，但“解释市盈率”没有召回已存的`interaction_preference`，未达到预期。用户授权问题出现时可继续循环。不要修改已完成run `chat-memory-first-complete-20261023`；从其已验证交付HEAD创建独立base `agent/pi-improvement-chat-memory-recall-base-20261023`，旧run artifacts完整保留。

目标run `chat-memory-recall-fix-20261023`，branch/worktree/report分别为`agent/pi-improvement-chat-memory-recall-fix-20261023`、`.worktrees/pi-improvement-chat-memory-recall-fix-20261023`、`.worktrees/pi-improvement-chat-memory-recall-fix-20261023-REPORT.md`。最多5个Pi改进轮；重点让稳定回答风格偏好在答案生成请求中稳定召回，同时保持持仓等事实背景仅相关时选择，不改变证据/核验契约。先通过no-model preflight；Pi迭代仅在OS sandbox运行stub测试、不调用应用Provider。代码变更验证通过后，用最多4个合成数据定向Provider情境复测（普遍风格偏好、显式当轮覆写、无关持仓不召回、负例不新增记忆），只有全通过才报告效果已修复；所有请求使用临时存储，不启动服务、不用真实个人数据。真实Provider复测计入调用总量并记录可获取usage/成本；如未通过，报告差异与限制，不掩盖失败。

### 召回修复 run 第 1 轮（2026-10-23）

- 实施中；当前隔离 worktree `.worktrees/pi-improvement-chat-memory-recall-fix-20261023`，不修改旧 run、不合并。
- 验收先行：新增 `tests/unit/test_chat_memory_preference_recall.py`，约束全局回答偏好、当轮覆写、纯记忆管理及无关持仓隔离。改代码前 OS sandbox 回归为 1 failed / 4 passed：失败点为提示缺少全局适用指令。
- 最小实现：仅细化 `webapp/chat_memory_service.py` 的记忆模型提示；稳定交互偏好跨主题相关，当轮覆写不隐式更新长期偏好，纯管理不召回回答偏好；投资背景及持仓仍按问题相关性选择。未增加服务端全量召回或改变 schema、预算、证据、Scope、AnswerRun、fail-open 及报告/导出入口。
- `run_validation` OS sandbox 离线验证：新回归、memory/service/store/wiring、RAG QA、context budget、AI client 共 166 passed；独立复核后另跑新回归、verifier、scope、execution、context budget 共 86 passed。两次 git diff --check 均通过；仅 stub/fixtures，无真实 Provider、网络或服务启动。
- 限制：新增回归验证提示契约及固定语义决策回放，不证明模型语义准确率或真实答案质量。真实 Provider 效果仍待授权流程复测；本轮通过后由控制器继续后续独立复核，不宣称最终效果验收完成。

### 召回修复 run 结束及真实效果复核（2026-10-23）

- Pi run `chat-memory-recall-fix-20261023` 共2轮，`stop_reason=no_issue`，提交153c7d0；Pi usage input 89027/output 3821/cost USD 0.2785872。报告 `.worktrees/pi-improvement-chat-memory-recall-fix-20261023-REPORT.md` 保留。
- 相关离线验证在宿主与OS sandbox均256 passed；`git diff --check`通过。仅修改模型提示契约，不添加全量召回兜底。3条依赖告警为既有弃用警告。
- 真实应用Provider `deepseek-flash` 使用合成记忆和临时存储做4次定向复测，4/4通过：跨主题简洁偏好成功召回；当轮要求详细回答时未召回冲突偏好且不更新长期记忆；解释市盈率未召回无关持仓；股票问题未新增记忆。usage input 2951/output 101，API未返回完整USD成本。
- 综合初始20个唯一情境和修复后复测：修复前经评测器ID映射复核为19/20（95%），关键误保存/误删负例全过；修复后4个相关情境全部通过。该评估只检查记忆管理决策与背景选择，未实际生成成对的个性化/基线答案，因此不证明用户可见回答质量提升或准确率。未调用真实个人数据，不启动服务，不合并、不push、不重启；隔离分支/worktree/report保留供审查。

## 停止条件

- 任一 OS sandbox、路径边界、密钥剥离、无网络或不触碰线上服务的条件无法证明：立即停止并保留报告。
- Pi 行为偏离已批准记忆契约（如从股票提问推断持仓、恢复研究证据记忆、保存未经陈述的个人信息）：停止本轮和整个 run，不让后续轮次掩盖偏离。
- 失败轮不得自动 reset；保留其分支和 worktree供用户判断。
- 五轮完成或提前停止即视为本次 Pi run 结束，不代表产品已合入或已在本地服务生效。
