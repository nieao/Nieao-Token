"""消息级复盘解析 — 把一个会话拆成 turn（单句）+ 会话级 KPI，供指导器分析。

与 monitor/tail.py 的区别：tail 是"流式增量、只看新字节、盯实时"；analyzer 是
"一次性读全量、按 turn 结构化、供事后复盘"。二者共用同一套 token/工具口径。

第一性原理（Claude Code 计费）：
- 每轮重发整个上下文：命中缓存部分记 cache_read(0.1x)，新增记 cache_write(1.25~2x)+input(1x)。
- turn = 一次真实用户输入 → 到下一次真实用户输入之前的全部 assistant/工具级联。
- 子代理 token 在独立文件里，按时间落到所属 turn，并单列 agent 占比。
"""

import json
import os
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pricing import row_cost
from monitor.tail import _parse_ts, _tool_sig   # 复用时间/签名口径

CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"

# 这些"用户"文本是 harness 注入 / 命令回显，非真人提问，不作为单句(turn)边界
_INJECTED_PREFIXES = ("<task-notification", "<system-reminder", "<command-name",
                      "<local-command", "[Request interrupted", "Caveat:")


def _is_human(text: str) -> bool:
    t = (text or "").lstrip()
    return bool(t) and not t.startswith(_INJECTED_PREFIXES)


# ── 会话文件定位 ──────────────────────────────────────────────
def resolve_session(sid: str) -> tuple[Path, list[Path]] | None:
    """会话 id（可为前缀）→ (主 jsonl, [子代理 jsonl...])；找不到返回 None"""
    for top in CLAUDE_PROJECTS.rglob("*.jsonl"):
        if "subagents" in top.parts:
            continue
        if top.stem == sid or top.stem.startswith(sid):
            sub_dir = top.parent / top.stem / "subagents"
            subs = sorted(sub_dir.rglob("*.jsonl")) if sub_dir.exists() else []
            # 有些结构子代理直接在 <session>/ 下嵌 subagents
            alt = top.parent / top.stem
            if not subs and alt.exists():
                subs = [p for p in alt.rglob("*.jsonl")]
            return top, subs
    return None


def list_sessions(project: str = "", limit: int = 30) -> list[dict]:
    """列最近会话（按 mtime）→ [{session, project, mtime, size}]"""
    out = []
    for top in CLAUDE_PROJECTS.rglob("*.jsonl"):
        if "subagents" in top.parts:
            continue
        try:
            st = top.stat()
        except OSError:
            continue
        proj = top.relative_to(CLAUDE_PROJECTS).parts[0]
        if project and project.lower() not in proj.lower():
            continue
        out.append({"session": top.stem, "project": proj, "mtime": st.st_mtime, "size": st.st_size})
    out.sort(key=lambda x: -x["mtime"])
    return out[:limit]


# ── 单文件事件抽取（含 tool_result 体积，比 tail 更细）──────────
def _events_of(path: Path, is_agent: bool, seen: set | None = None) -> list[dict]:
    """seen 为会话级全局去重集（跨主文件+所有子代理文件共享），
    防 /btw 侧链 / aside_question 重放父历史被双算（ccusage #913 同款坑）。"""
    events = []
    project = ""
    if seen is None:
        seen = set()
    try:
        fp = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return []
    with fp:
        for line in fp:
            if len(line) < 20:
                continue
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            etype = d.get("type")
            ts = _parse_ts(d.get("timestamp", ""))
            if ts is None:
                continue
            if not project:
                project = (d.get("cwd", "") or "").replace("\\", "/").rstrip("/").split("/")[-1]
            msg = d.get("message") or {}

            if etype == "user":
                content = msg.get("content")
                is_text = isinstance(content, str) or (
                    isinstance(content, list)
                    and any(isinstance(c, dict) and c.get("type") == "text" for c in content)
                )
                # tool_result 体积（input 的主要来源之一）
                tr_bytes = 0
                preview = ""
                if isinstance(content, list):
                    for c in content:
                        if isinstance(c, dict) and c.get("type") == "tool_result":
                            r = c.get("content")
                            tr_bytes += len(r) if isinstance(r, str) else len(json.dumps(r, ensure_ascii=False)) if r else 0
                if is_text and not (is_agent or d.get("isSidechain")):
                    if isinstance(content, str):
                        preview = content[:80]
                    elif isinstance(content, list):
                        preview = next((c.get("text", "")[:80] for c in content
                                        if isinstance(c, dict) and c.get("type") == "text"), "")
                events.append({"kind": "user", "ts": ts, "is_user_text": is_text,
                               "is_human": is_text and _is_human(preview),
                               "is_sidechain": bool(d.get("isSidechain")),
                               "tr_bytes": tr_bytes, "preview": preview})
                continue

            if etype != "assistant":
                continue
            # 注：不能按 isSidechain 跳过 assistant——真 Task 子代理也标 isSidechain 但有独立 id、
            # 是真实消耗。/btw 与 aside_question 的"重放父历史"靠下面的全局 id 去重自然剔除
            # （重放消息与父 id 相同 → 命中 seen；真子代理 id 唯一 → 存活）。
            usage = msg.get("usage") or {}
            content = msg.get("content")
            tools = []
            if isinstance(content, list):
                for c in content:
                    if isinstance(c, dict) and c.get("type") == "tool_use":
                        tools.append((c.get("name", ""), _tool_sig(c.get("name", ""), c.get("input", {}))))
            if not usage and not tools:
                continue
            dedup = msg.get("id") or d.get("requestId") or d.get("uuid") or ""
            if dedup and dedup in seen:
                continue
            if dedup:
                seen.add(dedup)
            cc = usage.get("cache_creation") or {}
            events.append({
                "kind": "assistant", "ts": ts, "model": msg.get("model", "") or "",
                "input": usage.get("input_tokens", 0) or 0,
                "output": usage.get("output_tokens", 0) or 0,
                "cache_w": usage.get("cache_creation_input_tokens", 0) or 0,
                "cache_w1h": cc.get("ephemeral_1h_input_tokens", 0) or 0,
                "cache_r": usage.get("cache_read_input_tokens", 0) or 0,
                "tools": tools, "is_agent": is_agent,
            })
    return events, project  # type: ignore


def _cost(ev: dict) -> float:
    return row_cost(ev)[0]


def _tok_total(ev: dict) -> int:
    return ev["input"] + ev["output"] + ev["cache_w"] + ev["cache_r"]


def _billable(ev: dict) -> int:
    """计费向（排除 cache_read 这个廉价大头）"""
    return ev["input"] + ev["output"] + ev["cache_w"]


# ── 会话分析主入口 ────────────────────────────────────────────
def analyze_session(sid: str) -> dict | None:
    r = resolve_session(sid)
    if not r:
        return None
    top, subs = r
    seen: set = set()                       # 会话级全局去重（主+所有子代理共享）
    main_ev, project = _events_of(top, is_agent=False, seen=seen)
    agent_files = []
    agent_events: list[dict] = []
    for s in subs:
        evs, _ = _events_of(s, is_agent=True, seen=seen)
        a = [e for e in evs if e["kind"] == "assistant"]
        if a:
            agent_files.append({
                "file": s.name,
                "cost": round(sum(_cost(e) for e in a), 4),
                "msgs": len(a),
                "tokens": sum(_tok_total(e) for e in a),
            })
            agent_events += a

    # 主文件所有事件按时间排；assistant 参与统计，user_text 作 turn 边界
    all_main = sorted(main_ev, key=lambda e: e["ts"])
    a_events = sorted([e for e in main_ev if e["kind"] == "assistant"] + agent_events,
                      key=lambda e: e["ts"])

    if not a_events:
        return {"session": top.stem, "project": project, "empty": True}

    # ── 切 turn ──
    turns = []
    cur = None
    for ev in all_main:
        if ev["kind"] == "user" and ev.get("is_human") and not ev.get("is_sidechain"):
            if cur:
                turns.append(cur)
            cur = {"preview": ev.get("preview", ""), "start": ev["ts"], "end": ev["ts"],
                   "events": [], "tr_bytes": 0}
        elif ev["kind"] == "user":
            if cur:
                cur["tr_bytes"] += ev.get("tr_bytes", 0)
                cur["end"] = ev["ts"]
        elif ev["kind"] == "assistant":
            if cur is None:  # 会话以非用户消息起头（少见）
                cur = {"preview": "(会话开头)", "start": ev["ts"], "end": ev["ts"], "events": [], "tr_bytes": 0}
            cur["events"].append(ev)
            cur["end"] = ev["ts"]
    if cur:
        turns.append(cur)

    # 子代理事件按时间落到所属 turn（其时间落在 turn [start,end] 内）
    for ae in agent_events:
        for t in turns:
            if t["start"] <= ae["ts"] <= t["end"]:
                t["events"].append(ae)
                break
        else:
            if turns:
                turns[-1]["events"].append(ae)

    # ── 每 turn 汇总 ──
    turn_rows = []
    for i, t in enumerate(turns):
        evs = t["events"]
        if not evs:
            continue
        tools_flat = [sig for e in evs for _, sig in e["tools"]]
        turn_rows.append({
            "idx": i,
            "preview": t["preview"],
            "cost": round(sum(_cost(e) for e in evs), 4),
            "billable": sum(_billable(e) for e in evs),
            "total_tokens": sum(_tok_total(e) for e in evs),
            "output": sum(e["output"] for e in evs),
            "cache_r": sum(e["cache_r"] for e in evs),
            "msgs": len(evs),
            "tool_calls": sum(len(e["tools"]) for e in evs),
            "tr_bytes": t["tr_bytes"],
            "duration_sec": round((t["end"] - t["start"]).total_seconds(), 1),
            "start": t["start"].isoformat(),
        })

    # ── 会话级汇总 ──
    tot = defaultdict(int)
    for e in a_events:
        for k in ("input", "output", "cache_w", "cache_w1h", "cache_r"):
            tot[k] += e[k]
    total_cost = round(sum(_cost(e) for e in a_events), 4)
    cache_r, cache_w, inp = tot["cache_r"], tot["cache_w"], tot["input"]
    denom_hit = cache_r + cache_w + inp
    total_tok = inp + tot["output"] + cache_w + cache_r

    # 模型分布（顺带记哪些模型走了 fallback 计价 → 标估算）
    model_agg = defaultdict(lambda: {"cost": 0.0, "msgs": 0})
    inexact_models = set()
    for e in a_events:
        m = e["model"] or "(无)"
        c, exact = row_cost(e)
        if not exact and e["model"] and e["model"] != "<synthetic>":
            inexact_models.add(e["model"])
        model_agg[m]["cost"] += c
        model_agg[m]["msgs"] += 1
    model_dist = sorted(
        [{"model": m, "cost": round(v["cost"], 4), "msgs": v["msgs"],
          "share": round(v["cost"] / total_cost * 100, 1) if total_cost else 0}
         for m, v in model_agg.items()], key=lambda x: -x["cost"])

    # 工具分布
    tool_agg = defaultdict(int)
    sig_agg = defaultdict(int)
    for e in a_events:
        for name, sig in e["tools"]:
            tool_agg[name] += 1
            sig_agg[sig] += 1
    tool_dist = sorted([{"name": n, "calls": c} for n, c in tool_agg.items()], key=lambda x: -x["calls"])
    repeated = sorted([{"signature": s[:120], "count": c} for s, c in sig_agg.items() if c >= 4],
                      key=lambda x: -x["count"])[:10]

    # 上下文膨胀曲线（每个主-assistant 调用的 cache_r，下采样到 ≤60 点）
    main_a = [e for e in a_events if not e.get("is_agent")]
    growth_src = [e["cache_r"] for e in main_a]
    step = max(1, len(growth_src) // 60)
    growth = [{"i": i, "cache_r": growth_src[i]} for i in range(0, len(growth_src), step)]

    # 模型切换次数（主线相邻请求换模型会清空 tools+system+messages 缓存 → 抖动源）
    switches = 0
    prev_m = None
    for e in main_a:
        m = e["model"]
        if m and m != "<synthetic>":
            if prev_m and m != prev_m:
                switches += 1
            prev_m = m

    # 缓存写尖峰：某轮 cache_w 远超中位数 = 疑似 /compact、--resume、升级后全量重算
    cw_pos = sorted(e["cache_w"] for e in main_a if e["cache_w"] > 0)
    med_cw = cw_pos[len(cw_pos) // 2] if cw_pos else 0
    cw_spikes = []
    if med_cw > 0:
        for i, e in enumerate(main_a):
            if i == 0:                       # 首轮天然写满初始缓存，非 compact/resume，跳过
                continue
            if e["cache_w"] >= max(5 * med_cw, 60_000):
                cw_spikes.append({"i": i, "cache_w": e["cache_w"], "mult": round(e["cache_w"] / med_cw, 1)})
    cw_spikes.sort(key=lambda x: -x["cache_w"])

    agent_cost = round(sum(af["cost"] for af in agent_files), 4)

    return {
        "session": top.stem,
        "project": project or top.relative_to(CLAUDE_PROJECTS).parts[0],
        "span": {
            "start": a_events[0]["ts"].isoformat(),
            "end": a_events[-1]["ts"].isoformat(),
            "hours": round((a_events[-1]["ts"] - a_events[0]["ts"]).total_seconds() / 3600, 2),
        },
        "totals": {
            "cost": total_cost, "total_tokens": total_tok,
            "input": inp, "output": tot["output"],
            "cache_w": cache_w, "cache_w1h": tot["cache_w1h"], "cache_r": cache_r,
            "estimated": bool(inexact_models),
            "estimated_models": sorted(inexact_models),
        },
        "counts": {
            "assistant_msgs": len(a_events), "user_turns": len(turn_rows),
            "tool_calls": sum(tool_agg.values()), "agents": len(agent_files),
        },
        "kpis": {
            # 命中率（官方口径）：读 / (读+写)，打了缓存的部分真正复用了多少
            "cache_hit_rate": round(cache_r / (cache_r + cache_w) * 100, 1) if (cache_r + cache_w) else 0,
            # 覆盖率：可缓存输入 / 全部输入，prompt 里多大比例走了缓存路径
            "cache_coverage": round((cache_r + cache_w) / denom_hit * 100, 1) if denom_hit else 0,
            # 缓存抖动：写/读，越高说明前缀频繁失效重写（>5min 过期 / system 变 / 换模型）
            "cache_churn": round(cache_w / cache_r, 3) if cache_r else None,
            "output_input_ratio": round(tot["output"] / inp, 3) if inp else None,
            "cost_per_turn": round(total_cost / len(turn_rows), 4) if turn_rows else 0,
            "cost_per_msg": round(total_cost / len(a_events), 5) if a_events else 0,
            "cache_read_share": round(cache_r / total_tok * 100, 1) if total_tok else 0,
            "agent_cost_share": round(agent_cost / total_cost * 100, 1) if total_cost else 0,
            "model_switches": switches,
        },
        "model_dist": model_dist,
        "tool_dist": tool_dist,
        "repeated_ops": repeated,
        "top_turns": sorted(turn_rows, key=lambda x: -x["cost"])[:10],
        "turns": turn_rows,
        "context_growth": growth,
        "cache_write_spikes": cw_spikes[:5],
        "cache_write_median": med_cw,
        "agents": sorted(agent_files, key=lambda x: -x["cost"])[:15],
    }


if __name__ == "__main__":
    import sys as _s
    sid = _s.argv[1] if len(_s.argv) > 1 else None
    if not sid:
        sid = list_sessions(limit=1)[0]["session"]
        print("(默认取最近会话)", sid)
    a = analyze_session(sid)
    if not a:
        print("未找到会话:", sid); _s.exit(1)
    if a.get("empty"):
        print("会话无 usage 数据"); _s.exit(0)
    t = a["totals"]; k = a["kpis"]; c = a["counts"]
    print(f"会话 {a['session'][:8]} [{a['project']}] · {a['span']['hours']}h")
    print(f"总成本 ${t['cost']} | 总token {t['total_tokens']:,} | {c['user_turns']} turns / {c['assistant_msgs']} msgs / {c['agents']} agents")
    print(f"命中率 {k['cache_hit_rate']}%(官方口径) | 覆盖率 {k['cache_coverage']}% | 抖动 {k['cache_churn']} | 换模型 {k['model_switches']}次 | 输出/输入 {k['output_input_ratio']}")
    print(f"每turn均价 ${k['cost_per_turn']} | agent占比 {k['agent_cost_share']}% | cache_read占token {k['cache_read_share']}%")
    print("模型:", [(m['model'][:24], '$' + str(m['cost']), str(m['share']) + '%') for m in a['model_dist']])
    print("Top3 最烧 turn:")
    for tr in a["top_turns"][:3]:
        print(f"  #{tr['idx']} ${tr['cost']} ({tr['msgs']}msgs,{tr['tool_calls']}tools) {tr['preview'][:50]!r}")
    if a["repeated_ops"]:
        print("重复操作:", [(r['signature'][:40], r['count']) for r in a['repeated_ops'][:3]])
