# 目标
Nieao-Token：本地 Claude Code Token 使用量看板（对标 vibecafe.ai/usage），端口 8265。✅ v0.1 已完成交付。

# 阶段（全部完成 2026-07-03）
- [x] 阶段 1 地基：scanner.py（去重+聚合+增量缓存）+ pricing.py（官方价+日期开关）
- [x] 阶段 2 服务：app.py 单端口 /api/usage /api/refresh
- [x] 阶段 3 前端：index.html 暗黑 mono 看板（10卡+趋势+热力+筛选）
- [x] 阶段 4 启动与验证：start.bat/stop.bat + 四项验收全过（对账/性能/API/E2E）
- [x] 阶段 5 交付：progress 档案 + README + 全局端口表登记 + 飞书卡片

# 验收实录
1. 单文件人工对账：独立实现 vs scanner 完全一致 PASS
2. 性能：2539 文件/979MB 首扫 9.5s（<90s ✓），缓存命中 0.2s（<3s ✓）
3. 页面：playwright E2E 打开+切档+切模式全联动，截图在 .screenshots/
4. start.bat 守护壳规范

# 关键决策 / 踩坑（详见 .plan/findings.md 和 progress/01）
- 去重键 = message.id（sidechain 重放坑，本机 18% usage 行是 sidechain）
- 活跃时长 = 分钟位图跨文件并集（修正并行会话虚高 297h→167h/30d）
- 缓存写 5m/1h 分档计价；缓存 schema 版本化（加字段自动重建，踩过 KeyError）
- playwright-cli 的 --filename 相对路径以其 daemon 会话 cwd 为准（截图仍落对了，但 snapshot 文件落在别的项目里）

# backlog（下轮 Phase 0 输入）
5小时计费块 / >200k 阶梯定价 / LiteLLM 价格自动刷新 / sniffly 式错误分析
