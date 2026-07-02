# Nieao-Token

本地 Claude Code Token 使用量看板（对标 vibecafe.ai/usage）。读取本机 `~/.claude/projects/**/*.jsonl` 会话转录，零上传、纯本地。

## 启动

```bat
start.bat        :: 双击即可，自动清端口、起服务、开浏览器
stop.bat
```

访问 http://localhost:8265

## 功能

- **10 张统计卡**：预估费用（API 等值）/ 总 Token / 输入 / 输出 / 缓存 / 活跃时长 / 总时长 / 会话数 / 总消息数 / 用户消息数，均带环比
- **日期档位**：今天 / 24H / 7D / 30D / 90D / 全部
- **筛选**：模型 / 项目（按 cwd 归属）
- **每日趋势**：堆叠柱状图（输出/输入/缓存），可切 Token / 费用 / 时长
- **分时活跃热力图**：周 × 24 小时，可切 Token / 费用 / 时长
- **同步数据**：增量重扫（mtime/size 缓存，秒级）

## 架构

```
backend/
  scanner.py   # jsonl 解析 + 去重 + (日期,小时,模型,项目) 聚合 + SQLite 增量缓存
  pricing.py   # 官方价格表($/MTok) + 5m/1h 缓存写分价 + sonnet-5 介绍价日期开关
  app.py       # FastAPI 单端口(8265)：/api/usage /api/refresh + 静态托管
frontend/
  index.html   # 暗黑 mono 风看板，纯静态无构建，SVG 图表
data/cache.db  # 按文件缓存的聚合行（schema 版本化，字段变更自动重建）
```

## 统计口径（重要）

- **去重**：按 `message.id`（缺失退 requestId 再退 uuid）。sidechain（/btw 侧链）会重放同 id 换 requestId，按 (id,requestId) 去重会双算 —— ccusage issue #913 同款坑
- **子代理**：`<session>/subagents/agent-*.jsonl` 的 token 计入消耗、归属父会话；其中的 "user" 行是父代理指令，不计入用户消息数
- **费用**：calculate 模式（本机转录无 costUSD 字段）。缓存写按 5 分钟档 1.25×input / 1 小时档 2×input 分开计价；`<synthetic>` 错误占位不计价；未知模型 fallback sonnet 档并在页面标"估算"
- **活跃时长**：每小时 60 位分钟位图跨文件求并集后 popcount —— 并行会话不重复计分钟
- **总时长**：各会话（含其子代理文件）首尾事件跨度之和，并行会话会叠加（口径同 vibe usage 的"总时长 >> 活跃时长"）

## 已知延后（backlog）

- 5 小时计费块（floor_to_hour + gap block，对齐官方限额窗口的预警）
- >200k token 长上下文阶梯定价
- LiteLLM 价格源自动刷新（现为静态表，2026-07-03 核对官方定价页）
- sniffly 式错误/效率分析维度
