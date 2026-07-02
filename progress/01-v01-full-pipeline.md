# 01 · v0.1 全链路完成

- **完成时间**：2026-07-03 00:45
- **acceptance**：4/4 通过（见下方验证矩阵）

## 产出

| 文件 | 规模 | 内容 |
|------|------|------|
| `backend/scanner.py` | ~250 行 | jsonl 递归扫描 + message.id 去重 + 聚合 + SQLite 增量缓存（schema 版本化）|
| `backend/pricing.py` | ~120 行 | 官方价格表 + 5m/1h 缓存写分价 + sonnet-5 介绍价日期开关 |
| `backend/app.py` | ~230 行 | FastAPI 单端口 8265：/api/usage（汇总+环比+趋势+热力+筛选项）/api/refresh |
| `frontend/index.html` | ~430 行 | 暗黑 mono 看板：10 卡 + 6 档日期 + 模型/项目筛选 + SVG 趋势/热力图 |
| `start.bat` / `stop.bat` | — | 守护壳规范启动脚本 |
| `.screenshots/dashboard-30d.png` `dashboard-7d-cost.png` | — | E2E 实拍 |

## 验证矩阵（全部实跑）

| 验收项 | 命令/方式 | 结果 |
|--------|----------|------|
| 数据准确 | 独立实现 vs scanner 单文件对账 | 完全一致 PASS |
| 性能 | 2539 文件/979MB 首扫 | 9.5-11.7s（目标<90s）；缓存命中 0.2s（目标<3s）|
| API | PowerShell Invoke-RestMethod 四档位 | today $21.26 / 7d $1,249.92 / 30d $8,426.19 / all $8,897.85 |
| E2E | playwright-cli 打开+点击 7D+费用切换+截图 | 卡片/趋势/热力全联动 PASS |

## 关键决策

- 去重键 message.id（防 sidechain 重放双算，ccusage issue #913；本机 18% usage 行是 sidechain）
- 活跃时长 = 60 位分钟位图跨文件并集（修正前 30 天虚高至 297h，修正后 167h）
- 缓存写分 5m/1h 档计价（1h 写价 2×input，不分会低估）
- 调研两路（ccusage 生态 + 官方价格）发现全部落地或进 backlog，详见 `.plan/findings.md`

## 诚实未做

5 小时计费块、>200k 阶梯定价、LiteLLM 价格自动刷新、错误分析维度 —— 见 README backlog。

## 下游接续

说「继续迭代 Nieao-Token」→ 从 backlog 挑项，走 research-iterate Phase 2→5。
