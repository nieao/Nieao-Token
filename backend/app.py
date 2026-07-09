"""Nieao-Token — 本地 Claude Code Token 使用量看板

单端口 FastAPI：/api/usage 聚合查询 + /api/refresh 增量重扫 + 静态前端托管。
端口 8265（见全局端口分配表）。
"""

import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from monitor.alerter import send_alert
from monitor.detectors import AlertConfig
from monitor.watcher import Watcher
from pricing import row_cost
from scanner import scan

PORT = 8265
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI(title="Nieao-Token")

# ── 内存态：扫描结果 + 锁 ──
_state = {"rows": [], "stats": {}, "scanned_at": 0.0}
_lock = threading.Lock()


def _do_scan(force: bool = False):
    result = scan(force=force)
    with _lock:
        _state["rows"] = result["rows"]
        _state["stats"] = result["stats"]
        _state["scanned_at"] = time.time()
    print(f"[scan] 完成: {result['stats']}")


# ── 实时监控 watcher（独立于聚合看板）──
# ALERT_ENABLED 为假时只监控不发飞书（本地调试用）
import os as _os

_ALERT_ENABLED = _os.environ.get("NIEAO_ALERT", "1") != "0"
_watcher = Watcher(
    cfg=AlertConfig(),
    on_alert=(send_alert if _ALERT_ENABLED else (lambda a: None)),
)


@app.on_event("startup")
def _startup():
    threading.Thread(target=_do_scan, daemon=True).start()
    _watcher.start()
    print(f"[watcher] 实时监控已启动 (飞书告警={'开' if _ALERT_ENABLED else '关'})")


def _range_bounds(rng: str) -> tuple[datetime | None, datetime | None]:
    """档位 → (起, 止) 本地时间；None 表示不限"""
    now = datetime.now().astimezone()
    today0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if rng == "today":
        return today0, None
    if rng == "24h":
        return now - timedelta(hours=24), None
    if rng in ("7d", "30d", "90d"):
        days = int(rng[:-1])
        return today0 - timedelta(days=days - 1), None
    return None, None  # all


def _row_dt(r: dict) -> datetime:
    return datetime.strptime(r["date"], "%Y-%m-%d").astimezone().replace(hour=r["hour"])


def _filter_rows(rows: list[dict], start, end, model: str, project: str) -> list[dict]:
    out = []
    for r in rows:
        if model and not (r["model"] or "").startswith(model):
            continue
        if project and r["project"] != project:
            continue
        if start or end:
            dt = _row_dt(r)
            if start and dt < start.replace(minute=0, second=0, microsecond=0):
                continue
            if end and dt >= end:
                continue
        out.append(r)
    return out


def _popcount_minutes(masks: dict) -> int:
    """(date,hour)→分钟位图并集 → 总活跃分钟数"""
    return sum(bin(m).count("1") for m in masks.values())


def _aggregate(rows: list[dict]) -> dict:
    """行集合 → 汇总卡片数据"""
    tot = defaultdict(float)
    sessions: dict[str, list] = {}
    masks: dict[tuple, int] = defaultdict(int)   # 活跃分钟并集（并行会话不重复计）
    estimated = False
    for r in rows:
        c, exact = row_cost(r)
        estimated = estimated or (not exact and r["msgs"] > 0)
        tot["cost"] += c
        tot["input"] += r["input"]
        tot["output"] += r["output"]
        tot["cache_w"] += r["cache_w"]
        tot["cache_r"] += r["cache_r"]
        tot["msgs"] += r["msgs"]
        tot["user_msgs"] += r["user_msgs"]
        masks[(r["date"], r["hour"])] |= r.get("min_mask", 0)
        s = sessions.setdefault(r["session"], [r["ts_min"], r["ts_max"]])
        if r["ts_min"]:
            s[0] = min(s[0] or r["ts_min"], r["ts_min"])
        s[1] = max(s[1], r["ts_max"])
    tot["active_min"] = _popcount_minutes(masks)
    span_sec = sum(max(0, b - a) for a, b in sessions.values())
    cache = tot["cache_w"] + tot["cache_r"]
    return {
        "cost": round(tot["cost"], 2),
        "total_tokens": int(tot["input"] + tot["output"] + cache),
        "input_tokens": int(tot["input"]),
        "output_tokens": int(tot["output"]),
        "cache_tokens": int(cache),
        "active_minutes": int(tot["active_min"]),
        "span_hours": round(span_sec / 3600, 1),
        "sessions": len(sessions),
        "messages": int(tot["msgs"] + tot["user_msgs"]),
        "user_messages": int(tot["user_msgs"]),
        "estimated": estimated,
    }


def _delta(cur: float, prev: float) -> float | None:
    """环比百分比；上期为 0 时返回 None"""
    if prev <= 0:
        return None
    return round((cur - prev) / prev * 100, 1)


@app.get("/api/usage")
def usage(
    range: str = Query("30d"),
    model: str = Query(""),
    project: str = Query(""),
):
    with _lock:
        rows = _state["rows"]
        stats = dict(_state["stats"])
        scanned_at = _state["scanned_at"]

    start, end = _range_bounds(range)
    cur_rows = _filter_rows(rows, start, end, model, project)
    summary = _aggregate(cur_rows)

    # 环比：上一个等长窗口
    deltas = {}
    if start is not None:
        now = datetime.now().astimezone()
        window = (now - start)
        prev_rows = _filter_rows(rows, start - window, start, model, project)
        prev = _aggregate(prev_rows)
        for k in ("cost", "total_tokens", "input_tokens", "output_tokens",
                  "cache_tokens", "active_minutes", "span_hours", "sessions",
                  "messages", "user_messages"):
            deltas[k] = _delta(summary[k], prev[k])

    # 每日趋势（活跃分钟按日内 (date,hour) 位图并集）
    daily: dict[str, dict] = {}
    daily_masks: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    for r in cur_rows:
        d = daily.setdefault(r["date"], {"input": 0, "output": 0, "cache": 0, "cost": 0.0})
        d["input"] += r["input"]
        d["output"] += r["output"]
        d["cache"] += r["cache_w"] + r["cache_r"]
        d["cost"] += row_cost(r)[0]
        daily_masks[r["date"]][r["hour"]] |= r.get("min_mask", 0)
    trend = [
        {"date": k,
         **{kk: (round(vv, 2) if kk == "cost" else int(vv)) for kk, vv in v.items()},
         "active_min": _popcount_minutes(daily_masks[k])}
        for k, v in sorted(daily.items())
    ]

    # 周 × 时热力图（活跃分钟按 (date,hour) 位图并集后归入格子）
    heat: dict[tuple, dict] = defaultdict(lambda: {"tokens": 0, "cost": 0.0})
    heat_masks: dict[tuple, dict] = defaultdict(lambda: defaultdict(int))
    for r in cur_rows:
        wd = datetime.strptime(r["date"], "%Y-%m-%d").weekday()  # 0=周一
        cell = ((wd + 1) % 7, r["hour"])                          # 转 0=周日
        h = heat[cell]
        h["tokens"] += r["input"] + r["output"] + r["cache_w"] + r["cache_r"]
        h["cost"] += row_cost(r)[0]
        heat_masks[cell][r["date"]] |= r.get("min_mask", 0)
    heatmap = [
        {"dow": k[0], "hour": k[1], "tokens": int(v["tokens"]),
         "cost": round(v["cost"], 2),
         "active_min": _popcount_minutes(heat_masks[k])}
        for k, v in heat.items()
    ]

    # 筛选项（基于全量 rows，不受当前筛选影响）
    models = sorted({r["model"] for r in rows if r["model"] and r["model"] != "<synthetic>"})
    proj_cost: dict[str, float] = defaultdict(float)
    for r in rows:
        proj_cost[r["project"]] += row_cost(r)[0]
    projects = [p for p, _ in sorted(proj_cost.items(), key=lambda x: -x[1])[:40]]

    return {
        "summary": summary,
        "deltas": deltas,
        "trend": trend,
        "heatmap": heatmap,
        "filters": {"models": models, "projects": projects},
        "scan": {**stats, "scanned_at": scanned_at},
    }


@app.get("/api/live")
def live():
    """实时活跃会话速率 + 近期告警（供实时页轮询）"""
    snap = _watcher.snapshot()
    cfg = _watcher.cfg
    return {
        **snap,
        "config": {
            "burst_billable_per_min": cfg.burst_billable_per_min,
            "burst_cost_per_min": cfg.burst_cost_per_min,
            "loop_repeat": cfg.loop_repeat,
            "runaway_msgs_no_user": cfg.runaway_msgs_no_user,
            "alert_enabled": _ALERT_ENABLED,
        },
    }


@app.post("/api/monitor/config")
def monitor_config(
    burst_billable_per_min: int = Query(None),
    burst_cost_per_min: float = Query(None),
    loop_repeat: int = Query(None),
    runaway_msgs_no_user: int = Query(None),
):
    """在线调整告警阈值（即时生效，重启复位为默认）"""
    cfg = _watcher.cfg
    if burst_billable_per_min is not None:
        cfg.burst_billable_per_min = burst_billable_per_min
    if burst_cost_per_min is not None:
        cfg.burst_cost_per_min = burst_cost_per_min
    if loop_repeat is not None:
        cfg.loop_repeat = max(2, loop_repeat)
    if runaway_msgs_no_user is not None:
        cfg.runaway_msgs_no_user = runaway_msgs_no_user
    return {"ok": True, "config": {
        "burst_billable_per_min": cfg.burst_billable_per_min,
        "burst_cost_per_min": cfg.burst_cost_per_min,
        "loop_repeat": cfg.loop_repeat,
        "runaway_msgs_no_user": cfg.runaway_msgs_no_user,
    }}


@app.get("/api/guide/sessions")
def guide_sessions(project: str = Query(""), n: int = Query(30)):
    """指导器：列最近会话（供指导页选择）"""
    from analyzer import list_sessions
    return {"sessions": list_sessions(project=project, limit=n)}


@app.get("/api/guide/analyze")
def guide_analyze(session: str = Query(...)):
    """指导器：单会话完整诊断（KPI + 分级建议）"""
    from analyzer import analyze_session
    from insights import diagnose
    a = analyze_session(session)
    if not a:
        return {"error": "未找到会话"}
    if a.get("empty"):
        return {"error": "会话无 usage 数据", "analysis": a}
    return {"analysis": a, "diagnosis": diagnose(a)}


@app.post("/api/refresh")
def refresh():
    _do_scan()
    with _lock:
        return {"ok": True, "stats": _state["stats"]}


@app.get("/")
def index():
    return FileResponse(FRONTEND_DIR / "index.html")


app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=PORT)
