# 个人记忆召回评估（2026-10-23）

## 结论

合成数据真实 Provider 评估发现：修复前 20 个唯一情境中，经更正评测器 ID 映射后 19/20（95%）符合预期。误保存、误删等关键负例没有失败；真实缺口是模型在解释市盈率时漏召回已保存的全局简洁回答偏好。另一个初始“忘记持仓”失败是评测器把第二条 seed 记忆映射到了第一条 ID；使用正确映射复测后，持仓删除正确且保留了偏好。

## 修复与复核

- 只强化 `interaction_preference` 跨主题召回提示：稳定回答偏好适用于答案生成请求；当轮明确覆写不更新长期偏好；纯记忆管理不召回答偏好；持仓等背景仍按问题相关性选择。
- Pi run `chat-memory-recall-fix-20261023` 完成 2 轮，`no_issue`，代码提交 `153c7d0`；完整报告：`.worktrees/pi-improvement-chat-memory-recall-fix-20261023-REPORT.md`。
- 聚焦离线测试：宿主与 OS sandbox 均 256 passed；`git diff --check` 通过。
- 修复后使用 `deepseek-flash` 对 4 个合成情境定向复测，4/4 通过：偏好跨主题召回、当轮详细覆写不召回且不更新偏好、无关持仓不召回、股票负例不新增记忆。输入/输出 usage 为 2951/101 tokens；Provider 未提供 USD 成本。

## 评估边界

初始评测共 20 个唯一情境、24 次 Provider 请求（包含 4 次评测器修正/确认重跑），全部使用合成内容和临时存储。首 8 次的 usage 未留存；其余记录 input 9892/output 737 tokens。该评测检查记忆操作与背景选择，没有生成成对的个性化/基线答案，因此不能证明最终回答质量或用户体验提升。修复后的 4 个情境是定向样本，不代表大规模准确率。没有使用真实个人数据，没有启动服务。

## 交付状态

分支 `agent/pi-improvement-chat-memory-recall-fix-20261023`，工作区 `.worktrees/pi-improvement-chat-memory-recall-fix-20261023`，验证记录见上方报告及 `superpowers/plans/2026-10-22-personal-chat-memory-first-run.md`。未合并、未推送、未重启；保留供人工审查。
