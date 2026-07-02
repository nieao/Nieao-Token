# 02 · v0.2 实时监控 + Token 指导器

- **完成时间**：2026-07-03
- **acceptance**：核心通过（各阶段端到端自证，见下方验证矩阵）
- **方法**：research-iterate（Phase 1 两路 Agent 调研 → 校准指标/规则 → 自底向上实现 → 每步自证）

## 产出

| 文件 | 规模 | 内容 |
|------|------|------|
| `backend/monitor/tail.py` | ~180 行 | 增量 tail 解析：byte offset 只读新字节 + 半行保护 |
| `backend/monitor/detectors.py` | ~230 行 | SessionMonitor：爆发/死循环/失控检测 + 冷却 |
| `backend/monitor/alerter.py` | ~90 行 | 飞书预警卡（复用全局 feishu_send.py） |
| `backend/monitor/watcher.py` | ~170 行 | 常驻轮询：活跃文件→tail→检测→告警→/api/live |
| `backend/analyzer.py` | ~320 行 | 消息级复盘：turn 切分 + KPI + 全局 id 去重 |
| `backend/insights.py` | ~200 行 | 规则引擎：四杠杆分级诊断 + 效率评级 |
| `backend/cli.py` | ~250 行 | 五命令 CLI（analyze --llm 走 haiku 叙述） |
| `backend/mcp_server.py` | ~150 行 | FastMCP 5 工具（token_current 自查） |
| `backend/app.py` | +80 行 | /api/live /api/monitor/config /api/guide/* + watcher 接线 |
| `frontend/index.html` | +230 行 | 实时监控 tab + 指导 tab |

## 关键决策

- **架构**：实时监控独立外挂，token 引擎留本项目；预警走全局飞书脚本，不并入猫管家（松耦合）。
- **爆发信号排除 cache_read**：cache_read 每轮重读、量巨大但极廉（0.1×），计入会天天误报；只盯计费向（input+output+cache_w）与 cost/min。
- **死循环 = 连续 N 次相同 tool_use 签名 / 周期循环 / 无输入狂跑**；周期检测从 period=2 起（纯重复交给"连续5次"规则）。
- **首见文件跳过历史**：只对启动后的新活动告警，不刷屏。
- **命中率改官方口径** `read/(read+write)`（原先误标）；补覆盖率/换模型/缓存写尖峰。
- **全局 message.id 去重**（跨主+子代理）：修 ccusage #913 侧链重放双算。**关键教训**：真 Task 子代理也标 isSidechain 但有唯一 id、是真实消耗，不能按 isSidechain 跳过——只能靠 id 去重（重放同 id 剔除、真子代理唯一 id 保留）。实测 012a591d 70 条真子代理正确计入。
- **narrator 只喂指标摘要不喂原文**（防上下文溢出），用最便宜 haiku。
- **诚实口径**：调研证实 Claude Code 转录 token 有已知偏差（流式占位、侧链），不宣称账单精确，只做趋势/相对比较；每条建议标"粗估"。

## 验证矩阵（可复现）

| 单元 | 验证方式 | 结果 |
|------|---------|------|
| tail offset 推进 | `python monitor/tail.py <file>` | 192 事件、二次读 0 新、offset 不变 PASS |
| detectors | 合成 5 场景 + 2 真实会话回放 | 连续/周期/失控命中、正常零误报 PASS |
| alerter | `python monitor/alerter.py --send` | 真发飞书卡 CARD OK（message_id 返回） |
| watcher | `python monitor/watcher.py 12` | 回放 19 活跃会话、burst+loop 触发 PASS |
| 实时页 | playwright 截图 | 4 会话速率条+告警+阈值，无 JS 错误 |
| analyzer 去重 | 012a591d id 重叠诊断 | 真子代理唯一 id 保留、70 条计入 PASS |
| insights | harness-rust / 012a591d | B(82) 命中96.5%/3尖峰；A(92) agent74.2% |
| CLI 五命令 | 真实数据 | explain 落真人"继续"turn；project harness $164 |
| CLI --llm | 真调 haiku | 输出"四子代理占74%该降haiku"精准诊断 |
| MCP | 真实 stdio JSON-RPC 握手 | initialize+tools/list(5)+token_current B$18.39 PASS |
| MCP 注册 | `claude mcp list` | nieao-token ✔ Connected |
| 指导页 | playwright 截图 | 评级B+6KPI+4诊断+最烧单句，无 JS 错误 |

## 诚实未做（backlog → 下轮 Phase 0 输入）

- B6 独立 HTML 报告（`analyze --html`）：与 Web 指导页重叠，显式延后。
- 无效探索率（Read/Grep 后 not-found 比例，仿 sniffly）：需读 tool_result 内容，未做。
- 5 小时计费块 / P90 动态额度预警：调研建议解析官方 `/usage` 而非自推算，未做。
- CLAUDE.md 体积检测、MCP 闲置 server 检测：可做未做。
- 阈值持久化（现重启复位默认）；LiteLLM 价格自动刷新（现静态表）。

## 下游接续

- 实时监控随 `start.bat` 起服务自动运行（飞书告警默认开，`NIEAO_ALERT=0` 关）。
- 指导器 CLI 直接跑 `backend/cli.py`；MCP 已注册，新会话可调 `token_current` 自查。
- 下轮可从上面 backlog 挑高 ROI 项（无效探索率 / /usage 解析预警）继续。
