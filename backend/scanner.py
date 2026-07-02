"""转录扫描器 — 读取 Claude Code 会话 JSONL，去重、聚合、增量缓存

数据源：C:/Users/<user>/.claude/projects/**/*.jsonl
每行一个 JSON 事件；assistant 事件带 message.usage（四类 token）。

核心口径：
- 去重键 = message.id + requestId（流式写入会把同一条回复落多行，ccusage 同款做法）
- 聚合粒度 = (日期, 小时, 模型, 项目)，可在其上任意二次汇总
- 活跃时长 = 每小时桶内"有事件的分钟数"（可跨文件合并的近似口径）
- 增量缓存 = SQLite 按文件 (path, mtime, size) 缓存聚合行，文件没变不重解析
"""

import json
import os
import sqlite3
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
DB_PATH = Path(__file__).resolve().parent.parent / "data" / "cache.db"

# usage 行快速预筛（跳过不含 usage 的行，省 json.loads）
_USAGE_HINT = '"usage"'


# 聚合行 schema 版本：加/改字段时 +1，旧缓存自动作废重建
SCHEMA_VERSION = 3


def _connect() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    if not row or row[0] != str(SCHEMA_VERSION):
        conn.execute("DROP TABLE IF EXISTS file_cache")
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
    conn.execute("""
        CREATE TABLE IF NOT EXISTS file_cache (
            path TEXT PRIMARY KEY,
            mtime REAL NOT NULL,
            size INTEGER NOT NULL,
            rows TEXT NOT NULL,          -- JSON: 聚合行列表
            scanned_at REAL NOT NULL
        )
    """)
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def _project_name(cwd: str, fallback_dir: str) -> str:
    """cwd → 项目名（取最后一段目录名）"""
    if cwd:
        name = cwd.replace("\\", "/").rstrip("/").split("/")[-1]
        if name:
            return name
    return fallback_dir


def _parse_ts(ts: str) -> datetime | None:
    """ISO 时间戳 → 本地时区 datetime"""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone()
    except (ValueError, AttributeError):
        return None


def _session_of(path: Path) -> tuple[str, bool]:
    """从路径推导 (所属会话id, 是否子代理转录)

    顶层:   <project>/<session>.jsonl
    子代理: <project>/<session>/subagents/agent-x.jsonl（可再嵌套 subagents/）
    """
    rel = path.relative_to(CLAUDE_PROJECTS)
    parts = rel.parts  # (project_dir, ...)
    if len(parts) == 2:
        return path.stem, False
    return parts[1], True  # 会话目录名 = 父会话 id


def parse_file(path: Path) -> list[dict]:
    """解析单个 jsonl → 聚合行列表

    行结构：{date, hour, model, project, session, agent(0/1),
             input, output, cache_w, cache_w1h, cache_r, msgs, user_msgs, active_min}
    cache_w 为缓存写总量；cache_w1h 是其中 1 小时档（写价 2x，5 分钟档 1.25x）。
    """
    # (date, hour, model) → 累加器；分钟集合按 (date, hour) 记
    buckets: dict[tuple, dict] = defaultdict(lambda: {
        "input": 0, "output": 0, "cache_w": 0, "cache_w1h": 0, "cache_r": 0,
        "msgs": 0, "user_msgs": 0,
    })
    minutes: dict[tuple, set] = defaultdict(set)   # (date, hour) → {minute}
    ts_min = ts_max = None                          # 文件内事件时间跨度（算总时长用）
    seen: set[str] = set()                          # message.id:requestId 去重
    session_id, is_agent = _session_of(path)
    project = ""
    fallback_dir = path.relative_to(CLAUDE_PROJECTS).parts[0]

    try:
        with open(path, encoding="utf-8", errors="replace") as fp:
            for line in fp:
                if len(line) < 20:
                    continue
                has_usage = _USAGE_HINT in line
                etype = None
                # 快速判定行类型，避免全部 json.loads
                if '"type":"assistant"' in line or '"type": "assistant"' in line:
                    etype = "assistant"
                elif '"type":"user"' in line or '"type": "user"' in line:
                    etype = "user"
                elif not has_usage:
                    continue

                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue

                ts = _parse_ts(d.get("timestamp", ""))
                if ts is None:
                    continue
                key_dh = (ts.strftime("%Y-%m-%d"), ts.hour)
                minutes[key_dh].add(ts.minute)
                epoch = ts.timestamp()
                ts_min = epoch if ts_min is None or epoch < ts_min else ts_min
                ts_max = epoch if ts_max is None or epoch > ts_max else ts_max

                if not project:
                    project = _project_name(d.get("cwd", ""), fallback_dir)

                if etype == "user":
                    # 子代理/旁链里的 user 是父代理注入的指令，不算人类消息
                    if is_agent or d.get("isSidechain"):
                        continue
                    msg = d.get("message") or {}
                    # 只数真实用户输入（排除 tool_result 等结构化内容）
                    content = msg.get("content")
                    if isinstance(content, str) or (
                        isinstance(content, list)
                        and any(isinstance(c, dict) and c.get("type") == "text" for c in content)
                    ):
                        bkey = key_dh + ("", )
                        buckets[bkey]["user_msgs"] += 1
                    continue

                if etype != "assistant":
                    continue
                msg = d.get("message") or {}
                usage = msg.get("usage") or {}
                if not usage:
                    continue
                model = msg.get("model", "") or ""
                # 去重主键 = message.id（sidechain 会重放同 id 但换 requestId，
                # 按 (id, requestId) 去重会双算 —— ccusage issue #913 同款坑）
                # id 缺失时退 requestId（同请求多行落盘），再退 uuid
                dedup = msg.get("id") or d.get("requestId") or d.get("uuid") or ""
                if dedup and dedup in seen:
                    continue
                seen.add(dedup)

                bkey = key_dh + (model,)
                b = buckets[bkey]
                b["input"] += usage.get("input_tokens", 0) or 0
                b["output"] += usage.get("output_tokens", 0) or 0
                b["cache_w"] += usage.get("cache_creation_input_tokens", 0) or 0
                b["cache_r"] += usage.get("cache_read_input_tokens", 0) or 0
                cc = usage.get("cache_creation") or {}
                b["cache_w1h"] += cc.get("ephemeral_1h_input_tokens", 0) or 0
                b["msgs"] += 1
    except OSError:
        return []

    rows = []
    for (date, hour, model), b in buckets.items():
        rows.append({
            "date": date, "hour": hour, "model": model,
            "project": project or fallback_dir,
            "session": session_id,
            "agent": 1 if is_agent else 0,
            **b,
        })
    # 活跃分钟用 60 位位图挂到该小时桶的第一行；
    # 上层跨文件按 (date,hour) 求 OR 并集 → popcount，避免并行会话把分钟重复计入
    seen_dh = set()
    for r in rows:
        dh = (r["date"], r["hour"])
        if dh not in seen_dh:
            mask = 0
            for m in minutes.get(dh, ()):
                mask |= 1 << m
            r["min_mask"] = mask
            seen_dh.add(dh)
        else:
            r["min_mask"] = 0
        r["ts_min"] = ts_min or 0
        r["ts_max"] = ts_max or 0
    return rows


def scan(force: bool = False, progress_cb=None) -> dict:
    """全量扫描（带增量缓存）→ {rows, stats}

    rows: 所有文件聚合行的扁平列表
    stats: {files, parsed, cached, seconds}
    """
    t0 = time.time()
    conn = _connect()
    cached_meta = {
        row[0]: (row[1], row[2])
        for row in conn.execute("SELECT path, mtime, size FROM file_cache")
    }

    files = sorted(CLAUDE_PROJECTS.rglob("*.jsonl"))
    all_rows: list[dict] = []
    parsed = cached = 0
    live_paths = set()

    for i, f in enumerate(files):
        try:
            st = f.stat()
        except OSError:
            continue
        key = str(f)
        live_paths.add(key)
        meta = cached_meta.get(key)
        if not force and meta and abs(meta[0] - st.st_mtime) < 1 and meta[1] == st.st_size:
            row_json = conn.execute(
                "SELECT rows FROM file_cache WHERE path=?", (key,)
            ).fetchone()
            if row_json:
                all_rows.extend(json.loads(row_json[0]))
                cached += 1
                continue
        rows = parse_file(f)
        conn.execute(
            "INSERT OR REPLACE INTO file_cache (path, mtime, size, rows, scanned_at) VALUES (?,?,?,?,?)",
            (key, st.st_mtime, st.st_size, json.dumps(rows, ensure_ascii=False), time.time()),
        )
        all_rows.extend(rows)
        parsed += 1
        if progress_cb and parsed % 100 == 0:
            progress_cb(i + 1, len(files))
        if parsed % 200 == 0:
            conn.commit()

    # 清理已删除文件的缓存
    stale = set(cached_meta) - live_paths
    if stale:
        conn.executemany("DELETE FROM file_cache WHERE path=?", [(p,) for p in stale])
    conn.commit()
    conn.close()

    return {
        "rows": all_rows,
        "stats": {
            "files": len(files), "parsed": parsed, "cached": cached,
            "seconds": round(time.time() - t0, 1),
        },
    }


if __name__ == "__main__":
    # 冒烟：全量扫描 + 汇总核对
    result = scan()
    rows = result["rows"]
    tot = defaultdict(int)
    masks = defaultdict(int)
    for r in rows:
        for k in ("input", "output", "cache_w", "cache_r", "msgs", "user_msgs"):
            tot[k] += r[k]
        masks[(r["date"], r["hour"])] |= r.get("min_mask", 0)
    tot["active_min"] = sum(bin(m).count("1") for m in masks.values())
    sessions = {r["session"] for r in rows}
    models = sorted({r["model"] for r in rows if r["model"]})
    print("扫描统计:", result["stats"])
    print("聚合行数:", len(rows), "| 会话数:", len(sessions))
    print("总量:", dict(tot))
    print("模型:", models)
