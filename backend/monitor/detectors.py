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

    def __init__(self, session: str, cfg: AlertConfig | None = None, clock=_now):
        self.session = session
        self.cfg = cfg or AlertConfig()
        self._clock = clock                          # 便于测试注入时钟
        self._win: deque = deque()                   # (ts, billable, cost) 爆发窗口
        self._sigs: deque = deque(maxlen=64)         # 近期 tool 签名序列
        self._msgs_since_user = 0                    # 距上次用户文本的 assistant 数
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
                continue
            if ev["kind"] != "assistant":
                continue

            self._msgs_since_user += 1
            ets = ev["ts"].timestamp()
            billable = ev["input"] + ev["output"] + ev["cache_w"]
            cost = row_cost(ev)[0]
            self._win.append((ets, billable, cost))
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
                alerts.append(Alert(
                    kind="burst", severity=sev, session=self.session,
                    title=f"Token 爆发：{cfg.burst_window_sec}s 内计费 {sum_b:,} tok / ${sum_c:.2f}",
                    detail=f"最近 {cfg.burst_window_sec} 秒计费向 token（含缓存写、不含缓存读）{sum_b:,}，成本 ${sum_c:.2f}。",
                    evidence={"billable": sum_b, "cost": round(sum_c, 3), "window_sec": cfg.burst_window_sec},
                    ts=self._clock(),
                    suggestion="检查是否在反复读大文件 / 未 /clear 致上下文膨胀 / 可降级模型。",
                ))

            # —— 死循环：连续相同签名 ——
            if len(self._sigs) >= cfg.loop_repeat and self._cooled("loop"):
                tail = list(self._sigs)[-cfg.loop_repeat:]
                if len(set(tail)) == 1:
                    self._mark("loop")
                    alerts.append(Alert(
                        kind="loop", severity="critical", session=self.session,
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
                    kind="runaway", severity="warn", session=self.session,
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
