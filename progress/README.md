# Progress · Nieao-Token

> 会话断了说「继续」时，先读本文件 + 最新 milestone 文件。

## 总进度

| # | 阶段 | 状态 | 完成时间 | 档案 |
|---|------|------|----------|------|
| 1 | v0.1 全链路：扫描器+价格+API+前端+E2E 验收 | ✅ 完成 | 2026-07-03 | [01-v01-full-pipeline.md](01-v01-full-pipeline.md) |
| 2 | v0.2 实时监控告警 + Token 指导器（CLI+MCP+指导页） | ✅ 核心完成 | 2026-07-03 | [02-v02-monitor-and-guide.md](02-v02-monitor-and-guide.md) |

## 当前接续点

v0.2 已交付：`start.bat` 起服务 = 看板 + 实时监控（飞书告警）+ 指导页；CLI `backend/cli.py`；MCP 已注册（`token_current` 自查）。
下轮 backlog（见 02 档案「诚实未做」）：无效探索率 / 官方 `/usage` 解析做 5小时窗口预警 / B6 独立HTML报告 / 阈值持久化 / 无效探索率检测。
