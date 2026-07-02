# 调研发现（Phase 1 · 2026-07-03）

## 价格表（官方定价页一手核对 · platform.claude.com/docs/en/about-claude/pricing）
| 模型 | in | out | 缓存写5m | 缓存写1h | 缓存读 |
|---|---|---|---|---|---|
| claude-fable-5 / mythos-5 | 10 | 50 | 12.5 | 20 | 1.0 |
| claude-opus-4-5~4-8 | 5 | 25 | 6.25 | 10 | 0.5 |
| claude-opus-4-0/4-1 | 15 | 75 | 18.75 | 30 | 1.5 |
| claude-sonnet-5（介绍价至2026-08-31）| 2 | 10 | 2.5 | 4 | 0.2 |
| claude-sonnet-4-x / 3-x sonnet(fallback) | 3 | 15 | 3.75 | 6 | 0.3 |
| claude-haiku-4-5 | 1 | 5 | 1.25 | 2 | 0.1 |
| claude-3-5-haiku | 0.8 | 4 | 1.0 | 1.6 | 0.08 |
- sonnet-5 2026-09-01 起切 $3/$15（已做日期开关）
- 已退役 3.x 模型无公开价 → fallback 同档，UI 标"估算"

## ccusage 生态（github.com/ryoppippi/ccusage，已 Rust 重写）
已采纳：
- ✅ usage 子串预筛再 json.loads（性能）；宽容解析 try/except 跳行
- ✅ 递归扫描（兼容扁平 <session>.jsonl 与嵌套 <session>/subagents/agent-*.jsonl）
- ✅ cache_creation 嵌套对象分 5m/1h 档计价（1h 写价 = input×2）
- ✅ 去重 message.id + requestId
需补修：
- ⚠ **sidechain 重放坑**（issue #913）：/btw 侧链会重放同一 message.id 但换新 requestId → 双算。修法：按 message.id 为主键去重（空则用 uuid），首见保留
- ⚠ **costUSD 字段**：旧版 Claude Code 会直接写好费用，auto 模式应优先信任（待验证本机是否存在）
- ⚠ usage 不一定只在 type=assistant 行（agent-progress 包裹形态）——待本机验证

## 显式延后（backlog）
- 5 小时计费块（floor_to_hour + 双超时断开 + gap block）——与官方限额窗口对齐的预警，下轮
- >200k token 阶梯定价（长上下文溢价）——本机请求 input 多被缓存摊薄，影响小
- LiteLLM 价格源自动刷新（raw.githubusercontent.com/BerriAI/litellm/.../model_prices_and_context_window.json 免key）——静态表先行
- sniffly 式错误/效率分析维度——差异化方向，下轮
- viberank 防呆自检：总量≥分项之和 —— 可低成本加进 /api/summary 自检

## 本机数据实测
- 2539 jsonl / 979MB / 76 项目目录 / 1367 会话；全量首扫 11.7s，缓存命中 0.2s
- 模型分布：opus-4-8(21992 msgs) > sonnet-4-6(7283) > fable-5(3445) > haiku-4-5(1968) > sonnet-5(549) > sonnet-4-5(82) + <synthetic>(438,不计价)
- 全史 API 等值费用 $8,890（opus-4-8 占 $6,581）
- 单文件人工对账 PASS（独立实现 vs scanner 完全一致）
