"""爆发 / 死循环检测 — 每会话一个 SessionMonitor，喂事件流出告警。

三类告警：
  burst   token 爆发：滚动 60s 窗口内"计费向 token"或 cost 超阈值
          （计费向 = input+output+cache_w，排除 cache_read —— 后者每轮重读缓存、
            量巨大但极廉，计入会天天误报）
  loop    死循环：连续 N 次相同 tool_use 签名，或短周期循环重复多次
  runaway 失控：距上次真实用户输入后，assistant 消息数暴涨（无人推进却狂跑）

SessionMonitor 自带同类告警冷却，避免每个 tick 重复推送。
"""

import time as _time
from collections import deque
from dataclasses import dataclass, field

import os as _os
import sys as _sys
_sys.path.insert(0, _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))))  # backend/ 进 path
from pricing import row_cost               # 复用看板计价，口径一致


@dataclass
class AlertConfig:
    # —— 爆发 ——（初始保守值，跑一阵按 /api/live 实测校准）
    burst_window_sec: int = 60
    burst_billable_per_min: int = 500_000   # input+output+cache_w 每分钟阈值
    burst_cost_per_min: float = 3.0         # 或 cost($)/min 超此值
    # —— 死循环 ——
    loop_repeat: int = 5                    # 连续 N 次完全相同 tool 签名
    loop_cycle_max_period: int = 4          # 周期循环最大周期
    loop_cycle_min_reps: int = 3            # 周期至少重复次数
    # —— 失控 ——
    runaway_msgs_no_user: int = 80          # 无用户输入下 assistant 消息数
    # —— 冷却 ——
    cooldown_sec: int = 300                 # 同类告警最短间隔


@dataclass
class Alert:
    kind: str                               # burst | loop | runaway
    severity: str                           # warn | critical
    session: str
    title: str
    detail: str
    evidence: dict = field(default_factory=dict)
    ts: float = 0.0
    suggestion: str = ""
    project: str = ""                       # 归属项目（cwd 末段目录名）
    trigger_msg: str = ""                   # 触发时正在处理的用户提问
    trigger_action: str = ""                # 本轮烧钱最多的那次调用（工具签名）


# 这些"用户"文本是 harness 注入/命令回显，非真人提问，不作为"触发提问"
_INJECTED = ("<task-notification", "<system-reminder", "<command-name",
             "<local-command", "[Request interrupted", "Caveat:")


def _now() -> float:
    return _time.time()


def _find_cycle(sigs: list[str], max_period: int, min_reps: int) -> tuple[int, int] | None:
    """检测尾部周期循环：返回 (周期长度, 重复次数) 或 None

    例：[...,A,B,A,B,A,B] period=2 reps=3。
    """
    n = len(sigs)
    for p in range(2, max_period + 1):          # period=1(纯重复)交给"连续 N 次"强规则，避免过敏
        if n < p * min_reps:
            continue
        block = sigs[-p:]
        reps = 1
        i = n - p
        while i - p >= 0 and sigs[i - p:i] == block:
            reps += 1
            i -= p
        if reps >= min_reps:
            return p, reps
    return None


class SessionMonitor:
    """单会话滚动监测态。feed(events) → 触发的告警列表。"""

    def __init__(self, session: str, cfg: AlertConfig | None = None, clock=_now, project: str = ""):
        self.session = session
        self.project = project
        self.cfg = cfg or AlertConfig()
        self._clock = clock                          # 便于测试注入时钟
        self._win: deque = deque()                   # (ts, billable, cost, tools) 爆发窗口
        self._sigs: deque = deque(maxlen=64)         # 近期 tool 签名序列
        self._msgs_since_user = 0                    # 距上次用户文本的 assistant 数
        self._last_user = ""                         # 最近一句真人提问（触发归因）
        self._last_alert: dict[str, float] = {}      # kind → 上次告警时刻(冷却)

    def window_stats(self) -> dict:
        """当前滚动窗口速率（供 /api/live 展示）"""
        return {
            "billable_per_win": sum(x[1] for x in self._win),
            "cost_per_win": round(sum(x[2] for x in self._win), 3),
            "window_sec": self.cfg.burst_window_sec,
            "msgs_since_user": self._msgs_since_user,
        }

    def _cooled(self, kind: str) -> bool:
        last = self._last_alert.get(kind, 0)
        return (self._clock() - last) >= self.cfg.cooldown_sec

    def _mark(self, kind: str):
        self._last_alert[kind] = self._clock()

    def feed(self, events: list[dict]) -> list[Alert]:
        alerts: list[Alert] = []
        cfg = self.cfg
        for ev in events:
            if ev["kind"] == "user" and ev.get("is_user_text") and not ev.get("is_sidechain"):
                self._msgs_since_user = 0            # 有人在推进 → 复位失控计数
                txt = (ev.get("text") or "").strip()
                if txt and not txt.startswith(_INJECTED):
                    self._last_user = txt           # 记住最近真人提问
                continue
            if ev["kind"] != "assistant":
                continue

            # 从 cwd 取干净项目名（末段目录），只取一次
            if not self.project and ev.get("cwd"):
                self.project = ev["cwd"].replace("\\", "/").rstrip("/").split("/")[-1]

            self._msgs_since_user += 1
            ets = ev["ts"].timestamp()
            billable = ev["input"] + ev["output"] + ev["cache_w"]
            cost = row_cost(ev)[0]
            self._win.append((ets, billable, cost, ev.get("tools", [])))
            # 裁掉窗口外
            while self._win and ets - self._win[0][0] > cfg.burst_window_sec:
                self._win.popleft()
            for _, sig in ev["tools"]:
                if sig:
                    self._sigs.append(sig)

            # —— 爆发 ——
            sum_b = sum(x[1] for x in self._win)
            sum_c = sum(x[2] for x in self._win)
            if (sum_b >= cfg.burst_billable_per_min or sum_c >= cfg.burst_cost_per_min) and self._cooled("burst"):
                self._mark("burst")
                sev = "critical" if sum_c >= cfg.burst_cost_per_min * 2 else "warn"
                # 归因：窗口内烧钱最多的那次调用调了什么
                top = max(self._win, key=lambda x: x[1])
                top_tools = top[3] if len(top) > 3 else []
                if top_tools:
                    action = "、".join(dict.fromkeys(sig[:70] for _, sig in top_tools))
                else:
                    action = "(纯思考/输出，无工具调用)"
                # 窗口内所有工具的调用统计
                all_tools = [name for x in self._win for name, _ in (x[3] if len(x) > 3 else [])]
                tool_summary = "、".join(f"{n}×{all_tools.count(n)}" for n in dict.fromkeys(all_tools)) or "无"
                qmsg = self._last_user[:80] if self._last_user else "(未捕获到提问)"
                proj = self.project or "(未知项目)"
                alerts.append(Alert(
                    kind="burst", severity=sev, session=self.session, project=self.project,
                    trigger_msg=qmsg, trigger_action=action,
                    title=f"Token 爆发：{cfg.burst_window_sec}s 内计费 {sum_b:,} tok / ${sum_c:.2f}",
                    detail=(f"项目【{proj}】正在处理你的提问「{qmsg}」。\n"
                            f"最近 {cfg.burst_window_sec}s 计费向 token（含缓存写、不含缓存读）{sum_b:,}、成本 ${sum_c:.2f}。\n"
                            f"本轮最烧的一次调用：{action}（约 {top[1]:,} tok）。\n"
                            f"窗口内工具：{tool_summary}。"),
                    evidence={"project": proj, "billable": sum_b, "cost": round(sum_c, 3),
                              "top_call": action, "top_tokens": top[1], "tools": tool_summary},
                    ts=self._clock(),
                    suggestion="若在反复读大文件/大命令输出 → 改 Grep 或交给子代理隔离；上下文过长 → /clear；机械活 → 降 haiku。",
                ))

            # —— 死循环：连续相同签名 ——
            if len(self._sigs) >= cfg.loop_repeat and self._cooled("loop"):
                tail = list(self._sigs)[-cfg.loop_repeat:]
                if len(set(tail)) == 1:
                    self._mark("loop")
                    alerts.append(Alert(
                        kind="loop", severity="critical", session=self.session, project=self.project,
                        title=f"疑似死循环：连续 {cfg.loop_repeat} 次相同操作",
                        detail=f"连续 {cfg.loop_repeat} 次执行同一操作：{tail[0][:120]}",
                        evidence={"signature": tail[0][:200], "repeat": cfg.loop_repeat},
                        ts=self._clock(),
                        suggestion="Claude 可能卡在同一步。建议介入或 Esc 打断，换方案。",
                    ))
                else:
                    cyc = _find_cycle(list(self._sigs), cfg.loop_cycle_max_period, cfg.loop_cycle_min_reps)
                    if cyc:
                        p, reps = cyc
                        self._mark("loop")
                        block = list(self._sigs)[-p:]
                        alerts.append(Alert(
                            kind="loop", severity="critical", session=self.session,
                            title=f"疑似循环：{p} 步一轮的操作重复了 {reps} 次",
                            detail="循环块：" + " → ".join(s[:40] for s in block),
                            evidence={"period": p, "reps": reps, "block": [s[:80] for s in block]},
                            ts=self._clock(),
                            suggestion="Claude 在几步之间来回打转。建议介入换思路。",
                        ))

            # —— 失控：无用户输入狂跑 ——
            if self._msgs_since_user >= cfg.runaway_msgs_no_user and self._cooled("runaway"):
                self._mark("runaway")
                alerts.append(Alert(
                    kind="runaway", severity="warn", session=self.session, project=self.project,
                    trigger_msg=self._last_user[:80],
                    title=f"长时间无人推进：已连发 {self._msgs_since_user} 条回复",
                    detail=f"距上次你的输入已产生 {self._msgs_since_user} 条 assistant 消息，注意是否跑偏。",
                    evidence={"msgs_since_user": self._msgs_since_user},
                    ts=self._clock(),
                    suggestion="确认任务仍在正轨；若已偏离及时打断。",
                ))
        return alerts


if __name__ == "__main__":
    # 回放真实会话：喂全量事件，看命中哪些告警（校准阈值 + 看误报）
    import sys
    from pathlib import Path
    from tail import tail_events

    p = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if not p:
        proj = Path.home() / ".claude" / "projects"
        files = sorted(proj.rglob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
        p = next((f for f in files if "subagents" not in f.parts), files[0])
    evs, _ = tail_events(p, 0)
    mon = SessionMonitor(p.stem)
    # 回放时用事件自身时间戳做时钟，冷却才有意义
    hits = []
    for ev in evs:
        mon._clock = lambda ev=ev: ev["ts"].timestamp()
        hits.extend(mon.feed([ev]))
    print("FILE:", p.name)
    print("事件数:", len(evs), "| assistant:", sum(1 for e in evs if e["kind"] == "assistant"))
    print("告警数:", len(hits))
    for a in hits:
        print(f"  [{a.severity}] {a.kind}: {a.title}")
