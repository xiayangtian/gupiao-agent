# 研究图执行内核：Stage D 切片 2

## 范围与边界

在切片 1 的可信来源 broker 上构建独立研究图：图负责计划 DAG 步骤、模型轮次、来源调用、预算和取消/恢复；旧 `ResearchAgent` 不再充当新图的执行循环。本切片不装配 HTTP/SSE，不切换生产路由，不支持补报授权引用、PDF/MCP 来源或声称 Stage D 完成。旧运行及现有生产功能不变。用户确认此边界。

## 可信边界

- 运行身份由服务端 `ResearchSourceIdentity` 给出，图内的 checkpoint 不作为 scope、policy、question、预算、授权或 deadline 的权威来源；每次执行和恢复从 `ResearchSourceAuthority` fresh 读取并比对。拒绝跨 session/run/thread、过期、取消、数据损坏及历史任意 JSON binding。
- 来源调用只能经过固定 `ResearchSourceBroker.call/restore`，不注入任意 handler 或绕开其持久预扣、授权和 single-send；PDF/MCP、补报引用明确拒绝。恢复只依据可信 binding，不自动重发结果未知的调用。
- 模型提供方调用具有外部副作用；先持久化不可复用的发送预约，再发送，未知结果不自动重发。已完成结果必须有可信、版本化、和运行身份/输入绑定的持久化引用及完整性检查。预算和绝对 deadline 只收紧不放宽。若无法提供此安全机制，则停止，不接真实模型或宣称已交付。
- checkpoint 只存服务端生成的必要控制游标与可信引用，不存报告全文、密钥、provider 原始参数、未验证的证据或可直接执行的工具对象。LangGraph 保存和 SQLite/JSON 写入不跨存储原子；对每个间隙明确定义 fail-closed 行为。
- 复用 `ResearchPlan`、`ResearchRun`、`validate_plan`、来源产品与现有 claim 核验；最多 8 步，依赖失败不可跳过，取消和 deadline 在每个副作用边界重验。最终状态不能仅凭模型文本判 completed。

## 验收

用隔离临时目录、合成文本、固定测试 adapter/假模型和禁网沙箱，覆盖计划验证、步骤依赖、来源 broker 授权与引用恢复、模型预约和未知结果、预算、取消、跨会话、checkpoint/持久化故障、真实子进程 SIGKILL 窗口。已有已完成调用不得因恢复重发；不支持或不可证明的状态安全终止。独立 git archive 聚焦复测并运行旧研究/阶段 A–C 回归；不读取真实报告、真实会话或调用真实 provider。不接生产路由，仅说明内部图交付。
