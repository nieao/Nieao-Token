#!/usr/bin/env python
"""nieao-token · Token 指导器 CLI

  sessions [--project X] [-n N]      列最近会话
  query <会话前缀>                    单会话一行速览
  analyze <会话前缀> [--llm] [--json] 完整诊断（KPI + 分级建议，--llm 加人话叙述）
  explain <会话前缀> [--last|-t N]    单句(turn)成本拆解
  project <名字关键词>                项目级汇总（复用增量扫描缓存）

会话前缀 = ~/.claude/projects 里 jsonl 文件名的前几位（如 d53c9de1）。
"""

import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from analyzer import analyze_session, list_sessions
from insights import diagnose


# ── 格式化 ──
def fnum(n):
    n = float(n)
    if n >= 1e9: return f"{n/1e9:.1f}B"
    if n >= 1e6: return f"{n/1e6:.1f}M"
    if n >= 1e3: return f"{n/1e3:.1f}K"
    return str(int(n))

def money(n): return f"${float(n):,.2f}"
def money4(n): return f"${float(n):.4f}"

C = {"dim": "\033[90m", "b": "\033[1m", "g": "\033[32m", "y": "\033[33m",
     "r": "\033[31m", "cy": "\033[36m", "x": "\033[0m"}
def paint(s, c):
    if os.environ.get("NO_COLOR"):
        return s
    return f"{C[c]}{s}{C['x']}"


# ── 命令：sessions ──
def cmd_sessions(args):
    rows = list_sessions(project=args.project, limit=args.n)
    if not rows:
        print("无会话"); return
    print(paint(f"{'会话':<10} {'项目':<28} {'大小':>8}", "dim"))
    for r in rows:
        print(f"{r['session'][:8]:<10} {r['project'][:28]:<28} {fnum(r['size']):>8}")


# ── 命令：query ──
def cmd_query(args):
    a = analyze_session(args.session)
    if not a:
        print(paint("未找到会话: " + args.session, "r")); sys.exit(1)
    if a.get("empty"):
        print("会话无 usage 数据"); return
    t, k, c = a["totals"], a["kpis"], a["counts"]
    est = paint(" (含估算模型)", "y") if t.get("estimated") else ""
    print(f"{paint(a['session'][:8],'b')} [{a['project']}] · {a['span']['hours']}h{est}")
    print(f"  成本 {paint(money(t['cost']),'g')}  总token {fnum(t['total_tokens'])}  "
          f"{c['user_turns']} turns / {c['assistant_msgs']} msgs / {c['agents']} agents")
    print(f"  命中率 {k['cache_hit_rate']}%  抖动 {k['cache_churn']}  "
          f"每turn均价 {money4(k['cost_per_turn'])}  agent占比 {k['agent_cost_share']}%")


# ── 命令：analyze ──
def _grade_color(g):
    return {"A": "g", "B": "g", "C": "y", "D": "r", "F": "r", "-": "dim"}.get(g, "dim")

def cmd_analyze(args):
    a = analyze_session(args.session)
    if not a:
        print(paint("未找到会话: " + args.session, "r")); sys.exit(1)
    if a.get("empty"):
        print("会话无 usage 数据"); return
    d = diagnose(a)
    if args.json:
        print(json.dumps({"analysis": a, "diagnosis": d}, ensure_ascii=False, indent=2, default=str))
        return

    t, k, c = a["totals"], a["kpis"], a["counts"]
    print(paint("═" * 66, "dim"))
    print(f"{paint(a['session'][:8],'b')} [{a['project']}] · {a['span']['hours']}h · "
          f"{paint('效率 '+d['grade']+' ('+str(d['score'])+')', _grade_color(d['grade']))}")
    print(paint("═" * 66, "dim"))
    print(f"成本 {paint(money(t['cost']),'g')}  总token {fnum(t['total_tokens'])}  "
          f"输入 {fnum(t['input'])} / 输出 {fnum(t['output'])} / 缓存写 {fnum(t['cache_w'])} / 读 {fnum(t['cache_r'])}")
    print(f"{c['user_turns']} turns · {c['assistant_msgs']} msgs · {c['agents']} agents · "
          f"命中率 {k['cache_hit_rate']}% · 覆盖率 {k['cache_coverage']}% · 抖动 {k['cache_churn']} · "
          f"换模型 {k['model_switches']}次")
    # 模型分布
    md = " / ".join(f"{m['model'].replace('claude-','')[:16]} {m['share']}%" for m in a["model_dist"][:3])
    print(paint("模型: ", "dim") + md)
    print()
    print(paint(d["headline"], "b"))
    print(paint("─" * 66, "dim"))
    for f in d["findings"]:
        tag = {"high": paint("🔴", "r"), "warn": paint("🟠", "y"), "info": paint("·", "dim")}[f["severity"]]
        est = paint(f"  ~省{money(f['est_saving'])}", "g") if f.get("est_saving") else ""
        print(f"{tag} {paint('['+f['lever']+']','cy')} {f['title']}{est}")
        print(f"   {paint(f['detail'],'dim')}")
        if f["suggestion"]:
            print(f"   {paint('💡 '+f['suggestion'],'')}")
    # Top 消耗 turn
    if a["top_turns"]:
        print(paint("\n最烧的 3 个单句：", "dim"))
        for tr in a["top_turns"][:3]:
            print(f"  #{tr['idx']:<3} {paint(money4(tr['cost']),'g')} "
                  f"({tr['msgs']}msgs/{tr['tool_calls']}tools) {tr['preview'][:46]!r}")
    print(paint("\n" + d["note"], "dim"))

    if args.llm:
        print(paint("\n" + "─" * 66, "dim"))
        print(paint("🤖 LLM 叙述诊断：", "b"))
        print(narrate(a, d))


# ── 命令：explain（单句拆解）──
def cmd_explain(args):
    a = analyze_session(args.session)
    if not a or a.get("empty"):
        print(paint("未找到或无数据: " + args.session, "r")); sys.exit(1)
    turns = a["turns"]
    if not turns:
        print("无 turn"); return
    if args.turn is not None:
        tr = next((x for x in turns if x["idx"] == args.turn), None)
        if not tr:
            print(f"无 turn #{args.turn}"); return
    else:
        tr = turns[-1]  # --last 默认
    print(f"{paint(a['session'][:8],'b')} · turn {paint('#'+str(tr['idx']),'cy')}")
    print(paint("─" * 60, "dim"))
    print(f"首句: {tr['preview'][:70]!r}")
    print(f"成本 {paint(money4(tr['cost']),'g')}  计费token {fnum(tr['billable'])}  "
          f"总token {fnum(tr['total_tokens'])}")
    print(f"输出 {fnum(tr['output'])}  缓存读 {fnum(tr['cache_r'])}  "
          f"回复 {tr['msgs']} 条  工具 {tr['tool_calls']} 次  "
          f"tool_result {fnum(tr['tr_bytes'])}B  耗时 {tr['duration_sec']}s")
    # 与会话对比
    all_costs = sorted((x["cost"] for x in turns), reverse=True)
    rank = all_costs.index(tr["cost"]) + 1
    med = all_costs[len(all_costs)//2]
    mult = f"{tr['cost']/med:.1f}×中位" if med else ""
    print(paint(f"→ 在 {len(turns)} 个 turn 中成本排第 {rank}，{mult}", "dim"))


# ── 命令：project（复用扫描缓存）──
def cmd_project(args):
    from collections import defaultdict

    from pricing import row_cost
    from scanner import scan
    rows = scan()["rows"]
    agg = defaultdict(lambda: {"cost": 0.0, "tok": 0, "sessions": set()})
    for r in rows:
        if args.name.lower() not in r["project"].lower():
            continue
        p = agg[r["project"]]
        p["cost"] += row_cost(r)[0]
        p["tok"] += r["input"] + r["output"] + r["cache_w"] + r["cache_r"]
        p["sessions"].add(r["session"])
    if not agg:
        print("无匹配项目: " + args.name); return
    print(paint(f"{'项目':<30} {'成本':>10} {'总token':>9} {'会话':>5}", "dim"))
    for name, v in sorted(agg.items(), key=lambda x: -x[1]["cost"]):
        print(f"{name[:30]:<30} {paint(money(v['cost']),'g'):>19} {fnum(v['tok']):>9} {len(v['sessions']):>5}")


# ── LLM 叙述（B3 narrator，本地 claude CLI，只喂指标不喂原文）──
def narrate(a: dict, d: dict) -> str:
    t, k, c = a["totals"], a["kpis"], a["counts"]
    facts = {
        "项目": a["project"], "时长h": a["span"]["hours"],
        "成本$": t["cost"], "turns": c["user_turns"], "msgs": c["assistant_msgs"],
        "agents": c["agents"], "命中率%": k["cache_hit_rate"], "覆盖率%": k["cache_coverage"],
        "抖动": k["cache_churn"], "换模型次数": k["model_switches"],
        "agent成本占比%": k["agent_cost_share"], "每turn均价$": k["cost_per_turn"],
        "模型分布": [(m["model"], m["share"]) for m in a["model_dist"][:3]],
        "评级": d["grade"], "得分": d["score"],
        "命中的问题": [{"标题": f["title"], "杠杆": f["lever"], "建议": f["suggestion"]} for f in d["findings"]],
    }
    system = ("你是 Claude Code Token 成本诊断顾问。基于给定的会话指标和已命中的规则问题，"
              "用中文写 3-5 句简洁诊断：这个会话钱花在哪、是否合理、最该做的一两个优化动作。"
              "只依据给定数字，不要编造未提供的数据。直接说结论，不要客套。")
    user = "会话指标（JSON）：\n" + json.dumps(facts, ensure_ascii=False)
    import shutil
    exe = shutil.which("claude") or shutil.which("claude.cmd")   # Windows 按 PATHEXT 解析 .cmd/.exe
    if not exe:
        return paint("(未找到 claude CLI，跳过 LLM 叙述)", "y")
    try:
        # 叙述是简单摘要活，按成本纪律用最便宜的 haiku
        proc = subprocess.run(
            [exe, "-p", "--model", "claude-haiku-4-5-20251001", "--output-format", "text",
             "--system-prompt", system],
            input=user, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
            creationflags=(0x08000000 if os.name == "nt" else 0),  # 不弹控制台黑窗
        )
        if proc.returncode != 0:
            err = ((proc.stderr or "") + (proc.stdout or ""))[-200:]
            return paint("(LLM 叙述失败: " + err + ")", "y")
        return proc.stdout.strip()
    except (subprocess.TimeoutExpired, OSError, FileNotFoundError) as e:
        return paint(f"(LLM 叙述不可用: {e})", "y")


def main():
    p = argparse.ArgumentParser(prog="nieao-token", description="Token 指导器 CLI")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("sessions", help="列最近会话")
    s.add_argument("--project", default=""); s.add_argument("-n", type=int, default=20)
    s.set_defaults(func=cmd_sessions)

    q = sub.add_parser("query", help="单会话速览")
    q.add_argument("session"); q.set_defaults(func=cmd_query)

    an = sub.add_parser("analyze", help="完整诊断")
    an.add_argument("session"); an.add_argument("--llm", action="store_true")
    an.add_argument("--json", action="store_true"); an.set_defaults(func=cmd_analyze)

    ex = sub.add_parser("explain", help="单句拆解")
    ex.add_argument("session"); ex.add_argument("-t", "--turn", type=int, default=None)
    ex.add_argument("--last", action="store_true"); ex.set_defaults(func=cmd_explain)

    pr = sub.add_parser("project", help="项目汇总")
    pr.add_argument("name"); pr.set_defaults(func=cmd_project)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
