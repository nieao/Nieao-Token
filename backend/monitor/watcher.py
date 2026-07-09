"""实时监控守护 — 轮询 ~/.claude/projects 活跃 jsonl，增量 tail → 检测 → 告警。

关键设计：
- 首见文件 = 记住当前 size 作为 offset、跳过历史，只对"启动之后"的新活动告警
  （否则一起服务就把历史爆发全刷一遍）。
- 只盯"活跃"文件（mtime 在 active_window_sec 内），省开销。
- 每会话一个 SessionMonitor；按 message.id 去重避免流式重写双算。
- on_alert 回调可注入，便于测试时不真发飞书。
"""

import threading
import time
from collections import deque
from pathlib import Path

try:                                        # 包导入（app 里 monitor.watcher）
    from .detectors import AlertConfig, SessionMonitor
    from .tail import tail_events
except ImportError:                         # 直跑冒烟（python monitor/watcher.py）
    from detectors import AlertConfig, SessionMonitor
    from tail import tail_events

CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"


def _session_of(path: Path) -> str:
    """顶层 <project>/<session>.jsonl → session；子代理归父会话。"""
    try:
        parts = path.relative_to(CLAUDE_PROJECTS).parts
    except ValueError:
        return path.stem
    return path.stem if len(parts) == 2 else parts[1]


class Watcher:
    def __init__(self, cfg: AlertConfig | None = None, on_alert=None,
                 poll_sec: float = 4.0, active_window_sec: int = 900,
                 skip_history: bool = True):
        self.cfg = cfg or AlertConfig()
        self.on_alert = on_alert
        self.poll_sec = poll_sec
        self.active_window_sec = active_window_sec
        self.skip_history = skip_history
        self._offsets: dict[str, int] = {}
        self._monitors: dict[str, SessionMonitor] = {}
        self._seen: dict[str, set] = {}          # session → 已计 message.id
        self._live: dict[str, dict] = {}         # session → 实时速率快照
        self._alerts: deque = deque(maxlen=200)  # 近期告警（新→旧）
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- 对外只读快照 ----
    def snapshot(self) -> dict:
        with self._lock:
            live = [
                {"session": s, "project": v.get("project", ""), **v["stats"], "updated": v["updated"]}
                for s, v in self._live.items()
            ]
            live.sort(key=lambda x: -x.get("cost_per_win", 0))
            alerts = [self._alert_dict(a) for a in list(self._alerts)]
        return {"live": live, "alerts": alerts}

    @staticmethod
    def _alert_dict(a) -> dict:
        return {"kind": a.kind, "severity": a.severity, "session": a.session[:8],
                "title": a.title, "detail": a.detail, "suggestion": a.suggestion,
                "evidence": a.evidence, "ts": a.ts}

    # ---- 主循环 ----
    def _active_files(self) -> list[Path]:
        now = time.time()
        out = []
        for f in CLAUDE_PROJECTS.rglob("*.jsonl"):
            try:
                if now - f.stat().st_mtime <= self.active_window_sec:
                    out.append(f)
            except OSError:
                continue
        return out

    def tick(self):
        for f in self._active_files():
            key = str(f)
            try:
                size = f.stat().st_size
            except OSError:
                continue
            if key not in self._offsets:
                # 首见：跳过历史（可关），只从当前尾部往后监控
                self._offsets[key] = size if self.skip_history else 0
                if self.skip_history:
                    continue
            events, new_off = tail_events(f, self._offsets[key])
            self._offsets[key] = new_off
            if not events:
                continue

            session = _session_of(f)
            mon = self._monitors.setdefault(session, SessionMonitor(session, self.cfg))
            seen = self._seen.setdefault(session, set())
            fresh = []
            for ev in events:
                did = ev.get("dedup_id")
                if ev["kind"] == "assistant" and did:
                    if did in seen:
                        continue
                    seen.add(did)
                fresh.append(ev)
            if not fresh:
                continue

            alerts = mon.feed(fresh)
            proj = f.relative_to(CLAUDE_PROJECTS).parts[0]
            with self._lock:
                self._live[session] = {"stats": mon.window_stats(), "project": proj, "updated": time.time()}
                for a in alerts:
                    self._alerts.appendleft(a)
            for a in alerts:
                if self.on_alert:
                    try:
                        self.on_alert(a)
                    except Exception as e:            # 告警投递失败不能拖垮监控
                        print(f"[watcher] on_alert 失败: {e}")

        # 清理不再活跃的 live 条目
        cutoff = time.time() - self.active_window_sec
        with self._lock:
            for s in [s for s, v in self._live.items() if v["updated"] < cutoff]:
                del self._live[s]

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:
                print(f"[watcher] tick 异常: {e}")
            self._stop.wait(self.poll_sec)

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="token-watcher")
        self._thread.start()

    def stop(self):
        self._stop.set()


if __name__ == "__main__":
    # 前台跑一小段，把告警打印出来（不真发飞书），验证监控闭环
    import sys
    dur = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    hits = []
    w = Watcher(on_alert=lambda a: (hits.append(a), print(f"[ALERT] {a.severity} {a.kind}: {a.title}")),
                poll_sec=3.0, skip_history=False, active_window_sec=1800)
    print(f"监控 {dur}s（skip_history=False 回放近半小时活跃会话）...")
    w.start()
    t0 = time.time()
    while time.time() - t0 < dur:
        time.sleep(2)
    w.stop()
    snap = w.snapshot()
    print(f"活跃会话: {len(snap['live'])} | 累计告警: {len(snap['alerts'])}")
    for s in snap["live"][:5]:
        print(f"  {s['session'][:8]} [{s.get('project','')[:20]}] "
              f"{s['billable_per_win']:,} tok/{s['window_sec']}s  ${s['cost_per_win']}")
