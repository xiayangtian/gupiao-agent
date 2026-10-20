# 个股实时行情事实核验修复

日期：2026-10-20
状态：用户已确认，实施中
关联任务：`TASK-20261020-007`

## 问题证据

会话 `2399af0fdaa8` 的回答 run `004bcde5175241988b2311aaf8b53845` 查询“海尔智家行情”。腾讯 quote 返回 2026-10-20 行情值（现价 20.11、昨收 20.76、涨跌额 -0.65、涨跌幅 -3.13% 等），但持久化 `facts=[]`；答案验证报告 blocked，包含重复 `unsupported_numeric_claim` 和 `market_unit_mismatch`，最终为 partial 通用失败提示。运行时日志确认该失败发生于服务重启之后。

## 目标与规则

- 从已授权、当前 run 的 Tencent `quote` 结果中，按受控字段生成有来源、主体、时间、单位的 reference Facts；不接纳模型或用户篡改的身份/时间。
- 校验 current quote 的值、证券代码、日期与单位；金额/成交量等只在明确映射和转换规则下接受。
- 若模型 claim 草稿无效或不匹配，只有当现有 quote Facts 足以组成安全的精简答案时才允许确定性 fallback，并对 fallback 再执行同一验证；否则保留 fail-closed partial 提示。
- 不放宽来源授权、scope、数值校验或来源可见性；禁止以未核验文本替代事实。

## 验收

1. 对应 Tencent quote 样本生成海尔智家 2026-10-20 的 point-in-time Facts，证据 ID 指向当前 source/call。
2. 错证券、错日期、错误单位、非有限值/异常数量及跨 run 来源均被拒绝。
3. API/SSE 复现个股行情：合法 quote Facts 支撑核验答案或安全兜底；无足够 Facts 时仍返回 partial，不输出不受支持数字。
4. 财报、A 股复盘和已有 K 线行为回归通过；相关单测、API 测试及浏览器检查通过。
