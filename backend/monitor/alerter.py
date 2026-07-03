"""飞书预警出口 — 把 Alert 推成飞书交互卡片。

复用全局脚本 ~/.claude/scripts/feishu_send.py（lark-cli + bot 身份，零重建）。
payload 走 UTF-8 临时文件（ASCII 路径），规避 Windows 终端中文编码坑。
冷却/去重已在 SessionMonitor 内完成，这里只负责投递。
"""

import json
import os
import subprocess
import tempfile
from pathlib import Path

FEISHU_SEND = Path.home() / ".claude" / "scripts" / "feishu_send.py"

# Windows：子进程不弹控制台黑窗（CREATE_NO_WINDOW）
_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

_TEMPLATE = {"critical": "red", "warn": "orange"}
_EMOJI = {"burst": "📈🔥", "loop": "🔁", "runaway": "🏃"}


def _payload(alert) -> dict:
    emoji = _EMOJI.get(alert.kind, "⚠️")
    sev = "🔴 严重" if alert.severity == "critical" else "🟠 警告"
    proj = getattr(alert, "project", "") or "(未知项目)"
    lines = [f"**{sev}** · 项目 **{proj}** · 会话 `{alert.session[:8]}`", ""]
    # detail 可能多行（项目/提问/调用），逐行拆开，飞书 lark_md 才换行
    for ln in (alert.detail or "").split("\n"):
        if ln.strip():
            lines.append(ln)
    trig = getattr(alert, "trigger_msg", "")
    if trig and trig not in (alert.detail or ""):
        lines += ["", f"📍 触发提问：「{trig}」"]
    if alert.suggestion:
        lines += ["", f"💡 {alert.suggestion}"]
    return {
        "title": f"{emoji} {alert.title}",
        "lines": lines,
        "template": _TEMPLATE.get(alert.severity, "grey"),
        "text": f"[{proj}] {alert.title}\n{alert.detail}\n{alert.suggestion}",
    }


def send_alert(alert, dry_run: bool = False) -> dict:
    """投递一条告警。dry_run 只返回将发送的 payload，不真发。"""
    payload = _payload(alert)
    if dry_run:
        return {"ok": True, "dry_run": True, "payload": payload}
    if not FEISHU_SEND.exists():
        return {"ok": False, "error": f"未找到 {FEISHU_SEND}"}

    fd, tmp = tempfile.mkstemp(suffix=".json", prefix="nieao_alert_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False)
        env = {**os.environ, "PYTHONUTF8": "1"}
        proc = subprocess.run(
            ["python", str(FEISHU_SEND), tmp],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, env=env, creationflags=_NO_WINDOW,
        )
        ok = proc.returncode == 0
        return {"ok": ok, "stdout": (proc.stdout or "").strip()[-300:],
                "stderr": (proc.stderr or "").strip()[-300:] if not ok else ""}
    except (subprocess.TimeoutExpired, OSError) as e:
        return {"ok": False, "error": str(e)}
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


if __name__ == "__main__":
    # dry-run 验证 payload；加 --send 真发一张测试卡
    import sys
    try:
        from .detectors import Alert
    except ImportError:
        from detectors import Alert

    demo = Alert(
        kind="loop", severity="critical", session="5ef2d218-test",
        title="疑似死循环：连续 5 次相同操作",
        detail="连续 5 次执行同一操作：Bash:npm test",
        evidence={"signature": "Bash:npm test", "repeat": 5},
        suggestion="Claude 可能卡在同一步，建议介入或 Esc 打断。",
    )
    if "--send" in sys.argv:
        print("真发测试卡:", send_alert(demo))
    else:
        import json as _j
        print(_j.dumps(send_alert(demo, dry_run=True)["payload"], ensure_ascii=False, indent=2))
