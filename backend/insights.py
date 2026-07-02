"""规则指标引擎 — 在 analyzer 的会话分析上算诊断 + 可执行省钱建议。

第一性原理四杠杆（每条规则锚定其一）：
  ① 缓存命中率   cache_read 占比越高越省（重读 0.1x vs 重写 1.25~2x vs 新 1x）
  ② 缓存抖动     cache_w/cache_r 高 = 前缀频繁失效（system 变 / >5min TTL 过期 / 上下文猛涨）
  ③ 上下文膨胀   长会话每轮重读整个上下文，cache_r 累积
  ④ 模型档+冗余  opus 干机械活、反复读大文件、子代理冗余

每条 finding：code / severity(info|warn|high) / title / detail(带数字) / suggestion / est_saving(粗估$)
另给会话效率评级 A~F（headline）。建议均标"粗估"，不谎报精确。
"""

# 阈值（可按调研/实测校准）
CACHE_HIT_LOW = 55          # 命中率低于此且会话够长 → 疑似抖动
CHURN_HIGH = 0.30           # cache_w/cache_r 高于此 → 抖动重
CHURN_VHIGH = 0.60
AGENT_SHARE_HIGH = 55       # 子代理成本占比
CONTEXT_HEAVY = 120_000     # 单轮 cache_r 超此 = 上下文很重
REPEAT_MIN = 5              # 同操作重复次数告警线
TOP_TURN_MULT = 3           # 单 turn 成本超中位数几倍算异常
OUTPUT_RATIO_LOW = 0.05     # 输出/输入 过低 = 读太多产出太少

# opus 基础 input 价约 sonnet 的 1.67x、haiku 的 5x；标注可降级空间
OPUS_KEYS = ("claude-opus",)


def _median(xs):
    s = sorted(xs)
    n = len(s)
    if not n:
        return 0
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def diagnose(a: dict) -> dict:
    """会话分析 dict → {grade, score, findings:[...], headline}"""
    if a.get("empty"):
        return {"grade": "-", "score": 0, "findings": [], "headline": "会话无 usage 数据"}

    k = a["kpis"]; t = a["totals"]; c = a["counts"]
    findings = []
    penalty = 0  # 从 100 扣分

    hit = k["cache_hit_rate"]
    churn = k["cache_churn"]
    long_enough = c["assistant_msgs"] >= 15

    switches = k.get("model_switches", 0)
    spikes = a.get("cache_write_spikes", [])

    # —— ① 命中率（官方口径 read/(read+write)）——
    if long_enough and hit < CACHE_HIT_LOW:
        penalty += 18
        killers = []
        if switches:
            killers.append(f"切换过 {switches} 次模型")
        if spikes:
            killers.append(f"{len(spikes)} 处缓存写尖峰（疑似 /compact 或 --resume）")
        why = ("很可能是：" + "、".join(killers) + "。") if killers else \
              "多因 system/前缀变动、会话间隔 >5min 致缓存过期、或 /compact、切 effort、MCP 连接抖动。"
        findings.append({
            "code": "low_hit", "severity": "high", "lever": "命中率",
            "title": f"缓存命中率偏低（{hit}%）",
            "detail": f"{c['assistant_msgs']} 条回复命中率仅 {hit}%（官方口径=读/(读+写)），大量上下文在被 1.25~2× 重写而非 0.1× 重读。{why}",
            "suggestion": "固定 system/工具集，连续作业别频繁改早期上下文；官方 8 大缓存杀手：切模型/切 effort/开 fast/MCP 抖动/deny 工具/compact/升级后 resume。",
        })
    elif hit >= 90:
        findings.append({
            "code": "good_hit", "severity": "info", "lever": "命中率",
            "title": f"缓存命中率健康（{hit}%）",
            "detail": f"命中率 {hit}%，上下文复用良好，这块没浪费。",
            "suggestion": "",
        })

    # —— ② 缓存抖动 ——
    if churn is not None and churn >= CHURN_HIGH and t["cache_r"] > 0:
        # 抖动损失粗估：多写的缓存本可当重读，(写价-读价)≈基础价*1.15
        # 用会话平均 input 单价近似（无法逐 token 定价，标粗估）
        excess_w = t["cache_w"] - t["cache_r"] * CHURN_HIGH  # 超出"正常抖动"的写量
        est = max(0.0, excess_w) / 1e6 * 3.0 * 1.15          # 以 sonnet 基础价粗估
        sev = "high" if churn >= CHURN_VHIGH else "warn"
        penalty += 20 if churn >= CHURN_VHIGH else 12
        findings.append({
            "code": "cache_churn", "severity": sev, "lever": "缓存抖动",
            "title": f"缓存抖动偏高（写/读={churn}）",
            "detail": f"缓存写 {t['cache_w']:,} / 读 {t['cache_r']:,}，比值 {churn}。前缀反复失效被按 1.25~2× 重写，而非 0.1× 重读。",
            "suggestion": "查是否有 >5 分钟停顿（缓存 5m 过期）、system/早期消息被改动；连续作业能把重写变重读。",
            "est_saving": round(est, 2),
        })

    # —— ②b 缓存写尖峰（compact/resume/升级 全量重算）——
    if spikes:
        big = spikes[0]
        penalty += 8
        findings.append({
            "code": "cache_spike", "severity": "warn", "lever": "缓存抖动",
            "title": f"检测到 {len(spikes)} 处缓存写尖峰（最大 {big['cache_w']:,} tok，{big['mult']}× 中位）",
            "detail": "某轮缓存写远超均值，通常是 /compact、--resume 恢复长会话、或升级 Claude Code 后触发的整段前缀全量重写（官方称升级后 resume 是'最贵的一次请求'）。",
            "suggestion": "长会话优先 /rewind（回退到仍在缓存里的前缀）而非 /compact；升级后避免直接 --resume 巨型会话，考虑开新会话。",
        })

    # —— ②c 频繁切模型 ——
    if switches >= 2:
        penalty += min(10, 3 * switches)
        findings.append({
            "code": "model_switch", "severity": "warn", "lever": "缓存抖动",
            "title": f"会话内切换模型 {switches} 次",
            "detail": "每次 /model 切换都会清空 tools+system+messages 三层缓存，下一轮整段前缀按 1.25~2× 重写。",
            "suggestion": "同一任务尽量固定模型；确需不同档位时用子代理（子代理可单独指定 haiku）隔离，别在主线来回切。",
        })

    # —— ③ 上下文膨胀 ——
    growth = a.get("context_growth", [])
    tail_cr = growth[-1]["cache_r"] if growth else 0
    if tail_cr >= CONTEXT_HEAVY:
        penalty += 10
        # 膨胀损失：若及时 /clear，后段每轮省下 tail_cr*0.1x
        findings.append({
            "code": "context_bloat", "severity": "warn", "lever": "上下文膨胀",
            "title": f"上下文已很重（末轮重读 {tail_cr:,} tok）",
            "detail": f"会话尾部每轮都在重读约 {tail_cr:,} token 的上下文（{a['span']['hours']}h、{c['user_turns']} turns）。虽单价廉，累积成本随长度线性增长。",
            "suggestion": "阶段收尾时 /clear 重开，或把大块只读探查丢给子代理隔离上下文，避免主线携带。",
        })

    # —— ④a 子代理占比 ——
    ashare = k["agent_cost_share"]
    if ashare >= AGENT_SHARE_HIGH:
        findings.append({
            "code": "agent_heavy", "severity": "info", "lever": "冗余/结构",
            "title": f"成本主要在子代理（{ashare}%）",
            "detail": f"{c['agents']} 个子代理占了 {ashare}% 成本。并行拆解是合理的，但要确认没有多个子代理重复劳动。",
            "suggestion": "机械扫描类子代理按你的模型规则用 haiku；避免多个 agent 覆盖同一文件重复读。",
        })

    # —— ④b opus 干活占比 ——
    opus_cost = sum(m["cost"] for m in a["model_dist"] if any(m["model"].startswith(x) for x in OPUS_KEYS))
    if opus_cost > 0 and t["cost"] > 0:
        opus_share = round(opus_cost / t["cost"] * 100, 1)
        if opus_share >= 40:
            # 若这部分是机械活，降 haiku 约省 input 5x/output 5x，粗估按 3x 总体
            est = round(opus_cost * (1 - 1/3.0), 2)
            penalty += 6
            findings.append({
                "code": "opus_heavy", "severity": "warn", "lever": "模型档",
                "title": f"Opus 承担 {opus_share}% 成本（${opus_cost:.2f}）",
                "detail": f"Opus 单价高（input 约 sonnet 1.7×、haiku 5×）。若其中含扫描/批量/格式转换等机械活，属可降级。",
                "suggestion": "按你的模型选择规则：扫描/标注/批量转换用 haiku，中等理解用 sonnet，仅设计/架构判断留 opus。",
                "est_saving": est,
            })

    # —— ④c 反复读同一文件/命令 ——
    reps = [r for r in a.get("repeated_ops", []) if r["count"] >= REPEAT_MIN]
    if reps:
        penalty += min(12, 3 * len(reps))
        top = reps[0]
        findings.append({
            "code": "repeated_ops", "severity": "warn", "lever": "冗余",
            "title": f"同一操作重复 {top['count']} 次（共 {len(reps)} 类）",
            "detail": "最高：`" + top["signature"][:80] + f"` ×{top['count']}。反复读同一大文件会把它一次次塞进上下文重复计费。",
            "suggestion": "同一文件读一次即可；需多次处理时交给子代理隔离，或用 Grep 定位替代整文件 Read。",
        })

    # —— 单 turn 异常贵 ——
    turns = a.get("turns", [])
    if len(turns) >= 4:
        med = _median([tr["cost"] for tr in turns]) or 0
        for tr in a.get("top_turns", [])[:1]:
            if med > 0 and tr["cost"] >= med * TOP_TURN_MULT and tr["cost"] >= 1.0:
                findings.append({
                    "code": "spike_turn", "severity": "info", "lever": "结构",
                    "title": f"单句成本尖峰：#{tr['idx']} ${tr['cost']}",
                    "detail": f"该 turn ${tr['cost']} 是中位数 ${med:.2f} 的 {tr['cost']/med:.1f}×（{tr['msgs']} 条回复、{tr['tool_calls']} 次工具）。首句：{tr['preview'][:50]!r}",
                    "suggestion": "这类重活值得单独开会话或拆子代理，避免把它的大上下文拖累后续每一轮。",
                })

    # —— 输出/输入过低 ——
    oir = k["output_input_ratio"]
    if oir is not None and oir < OUTPUT_RATIO_LOW and c["assistant_msgs"] >= 10:
        findings.append({
            "code": "read_heavy", "severity": "info", "lever": "结构",
            "title": f"读多产出少（输出/输入={oir}）",
            "detail": f"输入远大于输出，多半是大量文件/命令输出灌进上下文。",
            "suggestion": "用更窄的 Read（指定行范围）或 Grep 替代整文件读，减少 tool_result 体积。",
        })

    score = max(0, 100 - penalty)
    grade = "A" if score >= 88 else "B" if score >= 75 else "C" if score >= 60 else "D" if score >= 45 else "F"
    real = [f for f in findings if f["severity"] in ("warn", "high")]
    if not real:
        headline = f"效率 {grade}（{score}）· 无明显浪费，命中率 {hit}%"
    else:
        est_total = sum(f.get("est_saving", 0) for f in findings)
        headline = f"效率 {grade}（{score}）· {len(real)} 处可优化" + (f"，粗估可省 ${est_total:.2f}" if est_total >= 0.5 else "")
    note = ("口径为趋势/相对参考，非账单精确：Claude Code 转录 token 有已知偏差（流式占位、"
            "侧链重放），本工具按 message.id 去重取可信字段，宜看'哪类动作最贵/环比'而非绝对到分。")
    return {"grade": grade, "score": score, "headline": headline, "findings": findings, "note": note}


if __name__ == "__main__":
    import sys
    from analyzer import analyze_session, list_sessions
    sid = sys.argv[1] if len(sys.argv) > 1 else list_sessions(limit=1)[0]["session"]
    a = analyze_session(sid)
    if not a:
        print("未找到:", sid); sys.exit(1)
    d = diagnose(a)
    print(f"[{a['session'][:8]}] {a['project']}")
    print(d["headline"])
    print("─" * 60)
    for f in d["findings"]:
        tag = {"high": "🔴", "warn": "🟠", "info": "·"}[f["severity"]]
        est = f"  (粗估省 ${f['est_saving']})" if f.get("est_saving") else ""
        print(f"{tag} [{f['lever']}] {f['title']}{est}")
        print(f"    {f['detail']}")
        if f["suggestion"]:
            print(f"    💡 {f['suggestion']}")
