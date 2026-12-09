# 本地能力集成盘点

核验日期：2026-11-09。任务：TASK-20261109-003。

## 基线与保护

- 当前项目根为 detached HEAD `1fc4b15`，不是 main；有用户未提交文件，不修改、清理或纳入提交。
- 实际 main 为 `00b67c5`，检出目录 `.worktrees/main-chat-clarification-options`；tracked 文件干净，未跟踪 data、reports 和 data 备份须保留。
- 全局任务台账：`/Users/xiayangtian/.pi/agent/TASK_LEDGER.md`。
- main 设计台账：`.worktrees/main-chat-clarification-options/docs/superpowers/DESIGN-REGISTRY.md`。
- 本轮仅核验 Git、源码及文档；未运行功能测试、操作数据、合并或重启服务。

## 已合入，但全局任务状态滞后

| 能力 | 台账状态 | 实际 Git 证据 | 未交付边界 |
| --- | --- | --- | --- |
| 个人记忆阶段2 | TASK-20261023-002 待验证 | `e202467` 为 main 祖先；main 设计台账已实现 | 本轮未重新验证真实模型质量；旧 memory 分支部分为等价补丁，不应重复合并 |
| LangGraph A/B/C | TASK-20261027-013 实施中 | `10e0b7c`、`94d5f1a` 为 main 祖先；main 设计台账三阶段已实现 | 总迁移 D/E 未完成，不能把总体任务改成已完成 |
| 多维金融分析阶段B候选实现 | TASK-20261026-006 已阻塞 | `f8e2d4a`、`fdf6bb1`、`454cccb` 已在 main 链；设计台账仍实施中 | 记录中的大盘复盘 live 验收与 Task8 未完成，不是缺一次合并 |
| 综述改15点、自选股今日首次采集日筛选 | TASK-20261105-001 已阻塞 | `d813f65`、`1513ace` 为 main 祖先 | 历史记录显示服务依赖缺 langgraph，尚未安全重启；代码合入不等于运行服务生效 |
| 可信元数据D1 | TASK-20261109-001 已完成 | `16cdeff`、`00b67c5` | 只有独立登记内核，不接在线财报或索引 |

历史测试证据只能作为导航，本轮尚未复跑；不以台账状态代替实际代码/验收。

## 确实未合入

### 1. 财报追问年份补全与主体切换：小范围候选

- 分支 `agent/s3-financial-pending`，路径 `/private/tmp/gp-s3-financial-pending`。
- 独有提交 `c4cd96d`，不是 main 祖先，`git cherry main` 显示 `+`；main 又领先该分支6提交。
- 已提交内容涉及 server、request resolution、chat time 和 ASGI 回归，419增/11删。
- 目录还含4个未提交修改文件，包含 autocomplete 和后续修复；不能只合提交就假定最新能力完整，也不能擅自提交该目录全部改动。
- 候选集成前：对提交及未提交修复分别审阅，在 main 派生隔离区重现目标行为，明确必要补丁，运行相应 ASGI/期间/主体切换正负例。验证通过才本地合入。

### 2. LangGraph研究与补报授权恢复：尚不满足合入条件

- 分支 `feat/chat-agent-langgraph-stage-d`，路径 `.worktrees/lg-migration-stage-d`。
- 独有提交 `e423efb`：27文件，4725增/48删；另57条工作区状态记录（含需保留数据）。
- 后续全量审查曾阻塞，旧提交不能独立作为安全交付。
- `docs/research-source-acceptance.md` 明确完整切片/阶段D未通过；生产PDF/MCP、DeepSeek装配、取消/删除/启动和研究路由、恢复矩阵仍未完成。
- 不能以局部数百项通过替代完整生产接线验收；不合入旧提交或整包未提交改动。

### 3. WebSearch/MCP/PDF混合来源、行情/财报新闻、预览启动器：未完成工作区

- 分支 `agent-capabilities-task1-KzerxX`，路径 `.worktrees/agent-capabilities-task1-KzerxX`，HEAD也为`e423efb`；不是另一份已提交完整功能。
- 116条工作区状态记录；来源于Stage D快照并继续修改，不能与Stage D整包重复合并。
- `docs/agent-capabilities-progress.md` 记录 MCP独立目标仍未dispatch、混合来源未交付、新闻发送/删除安全边界及隔离验收未完、预览启动器未完整启动验收；最新归因路径仍待取消/期限/主体窗口等矩阵。
- 可评估独立切片，但必须逐项界定与验证；当前不能声明多来源能力合并即完成。

### 4. 只有方案的后续能力

- 元数据 D2、自动来源、D3-D5及Web确认：main台账待实现，尚有确认门禁。
- 投资分析领域清查、基金、债券、宏观/行业、跨域质量评测：main台账待实现；没有本轮已定位的可交付实现。
- LangGraph E、通用多轮上下文记忆方案：不是现成待合并功能。

## 重复历史分支

两组旧memory分支虽然有main以外提交，`git cherry main` 均为`-`，说明等价补丁已进入main；不能仅按ahead计数判断缺功能。其他未合入detached旧worktree仅为候选历史实现，不凭目录名合并；本轮未认定它们为新增能力。

## 建议执行顺序（待确认）

1. 仅先评估并集成财报年份补全/主体切换候选；保留所有源工作区未提交内容，不整包提交。
2. 对Stage D和混合来源分别制定剩余交付计划；补完能力属于开发，不伪装成简单合并。
3. 用持久、可验证的依赖环境安全检查/更新本地服务，不读取或迁移真实历史数据以证明功能。
4. 以最终main SHA重新审查缺陷，分别计数确认缺陷、待验证风险及未实现能力；旧工作区缺陷不直接复用。

不push、不使用真实付费提供方、不重建真实索引、不清理用户文件。合入前后复查main是否被其他工作推进；基线变化重新审视补丁。
