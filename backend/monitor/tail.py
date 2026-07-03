"""增量 tail 解析内核 — 只读 jsonl 新增字节，产出消息级事件流。

设计要点：
- 按 byte offset 增量：seek 到上次位置，只读新字节，避免全量重扫。
- 半行保护：文件末尾若无换行符（正在写入的半条），不消费该行，
  offset 只推进到最后一个完整行的末尾，下次再读。
- 只做解析，不做去重/告警：dedup_id 原样带出，去重交给上层会话态。

事件 schema（dict）：
  {kind, ts, model, input, output, cache_w, cache_w1h, cache_r,
   tools: [(name, sig), ...], is_user_text: bool, dedup_id, byte}
"""

import json
from datetime import datetime
from pathlib import Path

# tool_use 签名：不同工具取不同"身份"字段，用于死循环判定
_SIG_FIELD = {
    "Bash": "command",
    "PowerShell": "command",
    "Read": "file_path",
    "Edit": "file_path",
    "Write": "file_path",
    "NotebookEdit": "notebook_path",
    "Grep": "pattern",
    "Glob": "pattern",
    "Skill": "skill",
    "Task": "description",
    "Agent": "description",
    "WebFetch": "url",
    "WebSearch": "query",
}


def _parse_ts(ts: str):
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).astimezone()
    except (ValueError, AttributeError):
        return None


def _tool_sig(name: str, inp: dict) -> str:
    """tool_use → 归一化签名字符串（供死循环连续判等）"""
    if not isinstance(inp, dict):
        return name
    field = _SIG_FIELD.get(name)
    val = inp.get(field) if field else None
    if val is None:
        # 未知工具：整个 input 的紧凑 json 截断
        try:
            val = json.dumps(inp, ensure_ascii=False, sort_keys=True)
        except (TypeError, ValueError):
            val = str(inp)
    val = str(val).strip()
    if len(val) > 200:
        val = val[:200]
    return f"{name}:{val}"


def _extract(d: dict) -> dict | None:
    """单条 jsonl 记录 → 事件 dict（非计费/非用户文本行返回 None）"""
    etype = d.get("type")
    ts = _parse_ts(d.get("timestamp", ""))
    if ts is None:
        return None
    msg = d.get("message") or {}

    if etype == "user":
        # 只关心"真实用户文本"（死循环检测里作为"有没有人在推进"的信号）
        content = msg.get("content")
        is_text = isinstance(content, str) or (
            isinstance(content, list)
            and any(isinstance(c, dict) and c.get("type") == "text" for c in content)
        )
        if not is_text:
            return None
        # 提取提问文本预览（用于告警"是哪句话触发的"）
        preview = ""
        if isinstance(content, str):
            preview = content[:100]
        elif isinstance(content, list):
            preview = next((c.get("text", "")[:100] for c in content
                            if isinstance(c, dict) and c.get("type") == "text"), "")
        return {
            "kind": "user", "ts": ts, "model": "", "input": 0, "output": 0,
            "cache_w": 0, "cache_w1h": 0, "cache_r": 0, "tools": [],
            "is_user_text": True, "text": preview,
            "dedup_id": d.get("uuid") or "",
            "is_sidechain": bool(d.get("isSidechain")),
        }

    if etype != "assistant":
        return None
    usage = msg.get("usage") or {}
    content = msg.get("content")
    tools = []
    if isinstance(content, list):
        for c in content:
            if isinstance(c, dict) and c.get("type") == "tool_use":
                tools.append((c.get("name", ""), _tool_sig(c.get("name", ""), c.get("input", {}))))
    if not usage and not tools:
        return None
    cc = usage.get("cache_creation") or {}
    return {
        "kind": "assistant", "ts": ts, "model": msg.get("model", "") or "",
        "input": usage.get("input_tokens", 0) or 0,
        "output": usage.get("output_tokens", 0) or 0,
        "cache_w": usage.get("cache_creation_input_tokens", 0) or 0,
        "cache_w1h": cc.get("ephemeral_1h_input_tokens", 0) or 0,
        "cache_r": usage.get("cache_read_input_tokens", 0) or 0,
        "tools": tools,
        "is_user_text": False,
        "cwd": d.get("cwd", "") or "",
        "dedup_id": msg.get("id") or d.get("requestId") or d.get("uuid") or "",
        "is_sidechain": bool(d.get("isSidechain")),
    }


def tail_events(path: Path, offset: int) -> tuple[list[dict], int]:
    """从 offset 增量读取 → (事件列表, 新 offset)

    offset 为字节偏移。只消费以换行结尾的完整行；末尾半行留到下次。
    文件被截断/轮转（当前 size < offset）时，从 0 重读。
    """
    try:
        size = path.stat().st_size
    except OSError:
        return [], offset
    if size < offset:      # 文件被截断或轮转
        offset = 0
    if size == offset:
        return [], offset

    try:
        with open(path, "rb") as fp:
            fp.seek(offset)
            chunk = fp.read(size - offset)
    except OSError:
        return [], offset

    # 只保留到最后一个换行；半行（无 \n 结尾）不消费
    nl = chunk.rfind(b"\n")
    if nl == -1:
        return [], offset               # 连一个完整行都没有
    complete = chunk[: nl + 1]
    new_offset = offset + len(complete)

    events = []
    for raw in complete.split(b"\n"):
        if len(raw) < 20:
            continue
        try:
            d = json.loads(raw.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        ev = _extract(d)
        if ev is not None:
            events.append(ev)
    return events, new_offset


if __name__ == "__main__":
    # 冒烟：全量读一次拿 offset，再读一次应为 0 新事件（验证 offset 推进正确）
    import sys
    p = Path(sys.argv[1]) if len(sys.argv) > 1 else None
    if not p:
        proj = Path.home() / ".claude" / "projects"
        files = sorted(proj.rglob("*.jsonl"), key=lambda f: f.stat().st_mtime, reverse=True)
        p = next((f for f in files if "subagents" not in f.parts), files[0])
    print("FILE:", p)
    evs, off = tail_events(p, 0)
    a = [e for e in evs if e["kind"] == "assistant"]
    toks = sum(e["input"] + e["output"] + e["cache_w"] for e in a)  # 计费向（不含 cache_read）
    print(f"第一次: {len(evs)} 事件（assistant {len(a)}）, offset={off}, 文件大小={p.stat().st_size}")
    print(f"计费向 token(input+output+cache_w): {toks:,}")
    print(f"tool_use 总数: {sum(len(e['tools']) for e in a)}")
    evs2, off2 = tail_events(p, off)
    print(f"第二次(从 offset): {len(evs2)} 新事件, offset={off2}  → 期望 0 新事件、offset 不变")
    assert off2 == off, "offset 不应变化"
    print("PASS" if len(evs2) == 0 else "WARN: 有新增（文件在写？）")
