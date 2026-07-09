"""模型价格表与费用计算 — $/MTok

价格来源：Anthropic 官方定价页 platform.claude.com/docs/en/about-claude/pricing
（2026-07-03 调研核对，含 5 分钟/1 小时缓存写分价）。

费用公式（每聚合行）：
  cost = input·p_in + output·p_out + (cache_w − cache_w1h)·p_w5 + cache_w1h·p_w1h + cache_r·p_read   （均 /1e6）

匹配规则：model_id 按前缀表最长优先匹配；匹配不到的用 _FALLBACK 档并在结果里标 estimated。
`<synthetic>` 是错误占位模型，不计价。
"""

from datetime import date

# 前缀 → (input, output, cache_write_5m, cache_write_1h, cache_read)
# 注意顺序无关：匹配时按前缀长度降序，避免 opus-4-1 被 opus-4 误吞
_PRICES: dict[str, tuple[float, float, float, float, float]] = {
    "claude-fable-5":            (10.0, 50.0, 12.50, 20.0, 1.00),
    "claude-mythos-5":           (10.0, 50.0, 12.50, 20.0, 1.00),
    "claude-opus-4-8":           (5.0, 25.0, 6.25, 10.0, 0.50),
    "claude-opus-4-7":           (5.0, 25.0, 6.25, 10.0, 0.50),
    "claude-opus-4-6":           (5.0, 25.0, 6.25, 10.0, 0.50),
    "claude-opus-4-5":           (5.0, 25.0, 6.25, 10.0, 0.50),
    "claude-opus-4-1":           (15.0, 75.0, 18.75, 30.0, 1.50),
    "claude-opus-4-2":           (15.0, 75.0, 18.75, 30.0, 1.50),   # claude-opus-4-20250514
    "claude-sonnet-5":           (2.0, 10.0, 2.50, 4.0, 0.20),      # 介绍价，2026-09-01 起切标准价
    "claude-sonnet-4-6":         (3.0, 15.0, 3.75, 6.0, 0.30),
    "claude-sonnet-4-5":         (3.0, 15.0, 3.75, 6.0, 0.30),
    "claude-sonnet-4-2":         (3.0, 15.0, 3.75, 6.0, 0.30),      # claude-sonnet-4-20250514
    "claude-3-7-sonnet":         (3.0, 15.0, 3.75, 6.0, 0.30),      # 已退役，fallback 同档
    "claude-3-5-sonnet":         (3.0, 15.0, 3.75, 6.0, 0.30),      # 已退役，fallback 同档
    "claude-haiku-4-5":          (1.0, 5.0, 1.25, 2.0, 0.10),
    "claude-3-5-haiku":          (0.80, 4.0, 1.00, 1.60, 0.08),
}

# sonnet-5 标准价（2026-09-01 起）
_SONNET5_STD = (3.0, 15.0, 3.75, 6.0, 0.30)
_SONNET5_SWITCH = date(2026, 9, 1)

# 未知模型 fallback（sonnet 档），结果标 estimated
_FALLBACK = (3.0, 15.0, 3.75, 6.0, 0.30)

# 按前缀长度降序缓存
_ORDERED = sorted(_PRICES, key=len, reverse=True)


def price_of(model: str, row_date: str = "") -> tuple[tuple[float, ...], bool]:
    """model_id → ((in, out, w5, w1h, read), 是否精确匹配)"""
    if not model or model == "<synthetic>":
        return (0.0, 0.0, 0.0, 0.0, 0.0), True
    for prefix in _ORDERED:
        if model.startswith(prefix):
            p = _PRICES[prefix]
            if prefix == "claude-sonnet-5" and row_date:
                try:
                    if date.fromisoformat(row_date) >= _SONNET5_SWITCH:
                        p = _SONNET5_STD
                except ValueError:
                    pass
            return p, True
    return _FALLBACK, False


def row_cost(row: dict) -> tuple[float, bool]:
    """一条聚合行的费用（美元）。返回 (cost, exact)"""
    (p_in, p_out, p_w5, p_w1h, p_read), exact = price_of(row.get("model", ""), row.get("date", ""))
    w1h = row.get("cache_w1h", 0)
    w5 = max(0, row.get("cache_w", 0) - w1h)
    cost = (
        row.get("input", 0) * p_in
        + row.get("output", 0) * p_out
        + w5 * p_w5
        + w1h * p_w1h
        + row.get("cache_r", 0) * p_read
    ) / 1e6
    return cost, exact


if __name__ == "__main__":
    # 冒烟：真实全量数据算总费用
    from collections import defaultdict

    from scanner import scan

    rows = scan()["rows"]
    by_model = defaultdict(lambda: {"cost": 0.0, "msgs": 0})
    inexact = set()
    total = 0.0
    for r in rows:
        c, exact = row_cost(r)
        total += c
        by_model[r["model"] or "(无模型)"]["cost"] += c
        by_model[r["model"] or "(无模型)"]["msgs"] += r["msgs"]
        if not exact:
            inexact.add(r["model"])
    print(f"总预估费用: ${total:,.2f}")
    for m, v in sorted(by_model.items(), key=lambda x: -x[1]["cost"]):
        print(f"  {m:<40} ${v['cost']:>12,.2f}  ({v['msgs']} msgs)")
    if inexact:
        print("fallback 计价的未知模型:", inexact)
