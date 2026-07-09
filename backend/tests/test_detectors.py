"""detectors 单测：周期检测 + burst/loop/runaway + 冷却（可注入时钟）。"""
from datetime import datetime

from monitor.detectors import AlertConfig, SessionMonitor, _find_cycle

_BASE = 1_750_000_000.0  # 2025 年，规避 Windows 对近 epoch 时间戳的 OSError


def _asst(ts, inp=1, out=0, cw=0, cr=0, tools=None, model="claude-opus-4-8"):
    return {
        "kind": "assistant", "ts": datetime.fromtimestamp(_BASE + ts),
        "input": inp, "output": out, "cache_w": cw, "cache_r": cr,
        "model": model, "tools": tools or [], "cwd": "/home/u/proj",
    }


def _user(text="继续做下一步"):
    return {"kind": "user", "is_user_text": True, "is_sidechain": False, "text": text}


class _Clk:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


def test_find_cycle_abab():
    assert _find_cycle(["A", "B", "A", "B", "A", "B"], 4, 3) == (2, 3)


def test_find_cycle_pure_repeat_none():
    # period=1（纯重复）不由此函数负责，交给"连续 N 次"强规则
    assert _find_cycle(["A", "A", "A", "A"], 4, 3) is None


def test_find_cycle_no_cycle():
    assert _find_cycle(["A", "B", "C", "D"], 4, 3) is None


def test_burst_fires_on_billable():
    m = SessionMonitor("s", AlertConfig(), clock=_Clk())
    alerts = m.feed([_asst(1000, inp=600_000)])   # 计费向 600k >= 500k
    assert any(a.kind == "burst" for a in alerts)


def test_burst_cooldown_suppresses_second():
    clk = _Clk()
    m = SessionMonitor("s", AlertConfig(), clock=clk)
    a1 = m.feed([_asst(1000, inp=600_000)])
    clk.t += 10   # 仍在 300s 冷却内
    a2 = m.feed([_asst(1010, inp=600_000)])
    assert sum(1 for a in (a1 + a2) if a.kind == "burst") == 1


def test_loop_consecutive_same_signature():
    m = SessionMonitor("s", AlertConfig(), clock=_Clk())
    alerts = []
    for i in range(5):
        alerts += m.feed([_asst(1000 + i, tools=[("Bash", "bash:ls")])])
    assert any(a.kind == "loop" for a in alerts)


def test_loop_cycle_period_two():
    m = SessionMonitor("s", AlertConfig(), clock=_Clk())
    seq = ["a:1", "b:2", "a:1", "b:2", "a:1", "b:2"]
    alerts = []
    for i, sig in enumerate(seq):
        alerts += m.feed([_asst(1000 + i, tools=[(sig.split(":")[0], sig)])])
    assert any(a.kind == "loop" for a in alerts)


def test_runaway_fires():
    cfg = AlertConfig()
    m = SessionMonitor("s", cfg, clock=_Clk())
    alerts = []
    for i in range(cfg.runaway_msgs_no_user):
        alerts += m.feed([_asst(1000 + i)])
    assert any(a.kind == "runaway" for a in alerts)


def test_user_text_resets_runaway():
    cfg = AlertConfig(runaway_msgs_no_user=5)
    m = SessionMonitor("s", cfg, clock=_Clk())
    m.feed([_asst(1000), _asst(1001), _asst(1002), _asst(1003)])
    m.feed([_user()])   # 复位失控计数
    alerts = m.feed([_asst(1004), _asst(1005), _asst(1006), _asst(1007)])
    assert not any(a.kind == "runaway" for a in alerts)   # 复位后仅 4 条 < 5


def test_window_stats_billable():
    m = SessionMonitor("s", AlertConfig(), clock=_Clk())
    m.feed([_asst(1000, inp=100, out=50, cw=0)])
    ws = m.window_stats()
    assert ws["billable_per_win"] == 150
