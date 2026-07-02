"""Nieao-Token MCP Server — 让 Claude 在会话里自查 token 消耗、自我优化。

暴露五个工具（返回紧凑摘要，不灌全量 turns，避免撑爆模型上下文）：
  token_current           自查"最近活跃会话"（通常就是当前对话）的诊断
  token_analyze(session)  指定会话的完整诊断（KPI + 分级建议）
  token_explain(session)  单句(turn)成本拆解
  token_sessions(project) 列最近会话
  token_project(name)     项目级成本汇总

注册（用户级，任意项目可用）：
  claude mcp add nieao-token -s user -- python "E:/claude code/Nieao-Token/backend/mcp_server.py"
"""

import os
import sys
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analyzer import analyze_session, list_sessions, CLAUDE_PROJECTS
from insights import diagnose

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("nieao-token")


def _compact(a: dict, d: dict) -> dict:
    """把完整分析压成模型友好的紧凑摘要（丢掉逐 turn / 膨胀曲线明细）"""
    t, k, c = a["totals"], a["kpis"], a["counts"]
    return {
        "session": a["session"][:8], "project": a["project"], "hours": a["span"]["hours"],
        "grade": d["grade"], "score": d["score"], "headline": d["headline"],
        "cost_usd": t["cost"], "estimated": t.get("estimated", False),
        "total_tokens": t["total_tokens"],
        "kpis": {
            "cache_hit_rate_pct": k["cache_hit_rate"], "cache_coverage_pct": k["cache_coverage"],
            "cache_churn": k["cache_churn"], "model_switches": k["model_switches"],
            "agent_cost_share_pct": k["agent_cost_share"], "cost_per_turn_usd": k["cost_per_turn"],
        },
        "counts": {"turns": c["user_turns"], "msgs": c["assistant_msgs"], "agents": c["agents"]},
        "model_dist": [{"model": m["model"], "share_pct": m["share"]} for m in a["model_dist"][:3]],
        "findings": [{"lever": f["lever"], "severity": f["severity"], "title": f["title"],
                      "suggestion": f["suggestion"], "est_saving_usd": f.get("est_saving")}
                     for f in d["findings"]],
        "top_turns": [{"idx": tr["idx"], "cost_usd": tr["cost"], "preview": tr["preview"][:60],
                       "msgs": tr["msgs"], "tools": tr["tool_calls"]} for tr in a["top_turns"][:3]],
        "note": d["note"],
    }


def _latest_session() -> str | None:
    latest, mt = None, -1.0
    for f in CLAUDE_PROJECTS.rglob("*.jsonl"):
        if "subagents" in f.parts:
            continue
        try:
            m = f.stat().st_mtime
        except OSError:
            continue
        if m > mt:
            latest, mt = f.stem, m
    return latest


@mcp.tool()
def token_current() -> dict:
    """自查最近活跃会话（通常即当前对话）的 token 消耗与优化诊断。
    想知道"我这个会话花了多少、命中率如何、哪里浪费、怎么省"时调用。"""
    sid = _latest_session()
    if not sid:
        return {"error": "未找到任何会话"}
    a = analyze_session(sid)
    if not a or a.get("empty"):
        return {"error": "最近会话无 usage 数据", "session": sid}
    return _compact(a, diagnose(a))


@mcp.tool()
def token_analyze(session: str) -> dict:
    """诊断指定会话（会话 id 前缀，如 d53c9de1）：KPI + 分级 + 省钱建议。"""
    a = analyze_session(session)
    if not a:
        return {"error": "未找到会话: " + session}
    if a.get("empty"):
        return {"error": "会话无 usage 数据"}
    return _compact(a, diagnose(a))


@mcp.tool()
def token_explain(session: str, turn: int = -1) -> dict:
    """拆解某会话单句(turn)成本；turn=-1 取最后一个真人 turn。"""
    a = analyze_session(session)
    if not a or a.get("empty"):
        return {"error": "未找到或无数据: " + session}
    turns = a["turns"]
    if not turns:
        return {"error": "无 turn"}
    tr = turns[-1] if turn < 0 else next((x for x in turns if x["idx"] == turn), None)
    if not tr:
        return {"error": f"无 turn #{turn}"}
    return {"session": a["session"][:8], "turn": tr["idx"], "preview": tr["preview"][:80],
            "cost_usd": tr["cost"], "billable_tokens": tr["billable"], "total_tokens": tr["total_tokens"],
            "output_tokens": tr["output"], "cache_read_tokens": tr["cache_r"],
            "reply_msgs": tr["msgs"], "tool_calls": tr["tool_calls"],
            "tool_result_bytes": tr["tr_bytes"], "duration_sec": tr["duration_sec"]}


@mcp.tool()
def token_sessions(project: str = "", limit: int = 20) -> list:
    """列最近会话（可按项目名关键词过滤）。"""
    return [{"session": r["session"][:8], "project": r["project"], "size": r["size"]}
            for r in list_sessions(project=project, limit=limit)]


@mcp.tool()
def token_project(name: str) -> list:
    """项目级 token 成本汇总（名字关键词匹配，复用增量扫描缓存）。"""
    from scanner import scan
    from pricing import row_cost
    from collections import defaultdict
    rows = scan()["rows"]
    agg = defaultdict(lambda: {"cost": 0.0, "tok": 0, "sessions": set()})
    for r in rows:
        if name.lower() not in r["project"].lower():
            continue
        p = agg[r["project"]]
        p["cost"] += row_cost(r)[0]
        p["tok"] += r["input"] + r["output"] + r["cache_w"] + r["cache_r"]
        p["sessions"].add(r["session"])
    return [{"project": k, "cost_usd": round(v["cost"], 2), "total_tokens": v["tok"],
             "sessions": len(v["sessions"])}
            for k, v in sorted(agg.items(), key=lambda x: -x[1]["cost"])]


if __name__ == "__main__":
    mcp.run()
