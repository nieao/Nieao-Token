# Nieao-Token

[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)
![Platform](https://img.shields.io/badge/Platform-Windows-lightgrey.svg)

本地 Claude Code Token 使用量看板（对标 [vibe usage](https://vibecafe.ai/usage)）。读取本机 `~/.claude/projects/**/*.jsonl` 会话转录，**零上传、纯本地**——看板 / 实时监控告警 / 事后复盘指导器三合一。

## 启动

```bat
start.bat        :: 双击即可，自动清端口、起服务、开浏览器
stop.bat
```

访问 http://localhost:8265

> 首次运行需装依赖（Python 3.10+）：`pip install -r backend/requirements.txt`。
> 只用看板可不装 `mcp`（仅 Token 指导器的 MCP 自查工具需要）。

## 功能

- **10 张统计卡**：预估费用（API 等值）/ 总 Token / 输入 / 输出 / 缓存 / 活跃时长 / 总时长 / 会话数 / 总消息数 / 用户消息数，均带环比
- **日期档位**：今天 / 24H / 7D / 30D / 90D / 全部
- **筛选**：模型 / 项目（按 cwd 归属）
- **每日趋势**：堆叠柱状图（输出/输入/缓存），可切 Token / 费用 / 时长
- **分时活跃热力图**：周 × 24 小时，可切 Token / 费用 / 时长
- **同步数据**：增量重扫（mtime/size 缓存，秒级）

### 实时监控告警（v0.2）

顶部「实时监控」页 + 后台 watcher 常驻，盯着正在写的会话：

- **活跃会话实时速率**：近 15 分钟有活动的会话，计费 tok / 成本每 60s 滚动，每 4s 刷新
- **三类告警**：
  - `burst` token 爆发 —— 60s 内计费向 token（input+output+缓存写，**不含缓存读**）或成本超阈值
  - `loop` 死循环 —— 连续 N 次相同 `tool_use` 签名，或短周期循环重复多次
  - `runaway` 失控 —— 距上次你的输入后 assistant 连发过多
- **飞书预警**：命中即走全局 `~/.claude/scripts/feishu_send.py` 推卡（同类告警 5 分钟冷却）
- **阈值在线可调**：页面直接改，即时生效（重启复位默认）
- **不刷屏历史**：首见文件记住当前尾部，只对启动之后的新活动告警

关闭飞书告警（只监控不推送）：启动前设 `NIEAO_ALERT=0`。

```
monitor/
  tail.py       # 增量 tail 解析：按 byte offset 只读新字节，半行保护
  detectors.py  # SessionMonitor：爆发/死循环/失控检测（纯函数可回放单测）
  alerter.py    # 飞书预警卡（复用全局脚本，payload 走 UTF-8 临时文件）
  watcher.py    # 常驻轮询：活跃文件 → tail → 检测 → 告警 → /api/live 快照
```

### Token 指导器（v0.2）

事后复盘"某会话/某单句花在哪、是否合理、怎么省"，三种入口共用一套消息级解析内核：

- **看板「指导」页**：选一个会话 → 效率评级 A~F + 6 项 KPI + 分级诊断建议 + 最烧单句
- **CLI**（`backend/cli.py`）：
  ```
  python cli.py sessions [--project X]      # 列最近会话
  python cli.py query <会话前缀>             # 一行速览
  python cli.py analyze <会话前缀> [--llm]   # 完整诊断，--llm 加 haiku 人话叙述
  python cli.py explain <会话前缀> --last    # 单句(turn)成本拆解
  python cli.py project <名字>               # 项目级汇总
  ```
- **MCP**（`backend/mcp_server.py`）：让 Claude 在任意会话里**自查自省**。注册一次：
  ```
  claude mcp add nieao-token -s user -- python "E:/claude code/Nieao-Token/backend/mcp_server.py"
  ```
  工具：`token_current`（自查当前会话）/ `token_analyze` / `token_explain` / `token_sessions` / `token_project`

**核心 KPI（第一性原理，锚定 Claude Code 计费机制）**：
- **命中率**（官方口径）= `cache_read / (cache_read + cache_write)`——打了缓存的部分真复用了多少
- **覆盖率** = 可缓存输入 / 全部输入；**缓存抖动** = 写/读，高=前缀频繁失效（>5min 过期 / 换模型 / compact）
- **换模型次数**、**缓存写尖峰**（compact/resume/升级全量重算）、**agent 成本占比**、**每 turn 均价**

**诊断规则**锚定四杠杆：① 命中率 ② 缓存抖动（含官方 8 大缓存杀手归因）③ 上下文膨胀（/clear · 子代理隔离）④ 模型档 + 冗余（opus 干机械活 · 反复读大文件）。建议均标"粗估"，口径为趋势/相对参考、非账单精确。

```
analyzer.py   # 消息级复盘：按 turn 切单句成本 + 会话 KPI + Top消耗 + 上下文膨胀
              # 全局 message.id 去重（修 ccusage #913 侧链重放双算）
insights.py   # 规则引擎：分级 findings + 省钱建议 + 效率评级
cli.py        # 五命令 CLI（analyze --llm 走本地 haiku 叙述）
mcp_server.py # FastMCP：5 工具让 Claude 自查 token（返回紧凑摘要）
```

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

## 致谢 / 参考项目

本项目在设计与口径上参考、借鉴了以下优秀开源项目与产品，特此致谢：

- **[vibe usage](https://vibecafe.ai/usage)** —— 本看板主要对标的 Claude Code 用量可视化产品，统计卡片 / 趋势图 / 活跃时长 vs 总时长的口径设计参考于此。
- **[ccusage](https://github.com/ryoppippi/ccusage)** —— Claude Code 用量分析 CLI。本项目的 `message.id` 去重口径与 sidechain 双算规避，参考了其 [issue #913](https://github.com/ryoppippi/ccusage/issues/913) 的踩坑记录。
- **sniffly** —— Claude Code 会话的错误 / 效率分析工具，本项目 backlog 中的「错误/效率分析维度」思路来源于此。

计价数据核对自 Anthropic 官方定价页；缓存写分档、去重、活跃时长并集等口径均为本项目按第一性原理独立实现，若有偏差以官方账单为准（本项目费用为趋势/相对参考、非账单精确）。

## License

[MIT](LICENSE) © 2026 nieao（你想猫）
