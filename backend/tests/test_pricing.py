"""pricing 模块单测：价格匹配 + 费用计算（纯函数）。"""
import pricing


def test_synthetic_and_empty_free():
    assert pricing.price_of("<synthetic>") == ((0.0, 0.0, 0.0, 0.0, 0.0), True)
    assert pricing.price_of("") == ((0.0, 0.0, 0.0, 0.0, 0.0), True)


def test_exact_model_match():
    p, exact = pricing.price_of("claude-opus-4-8")
    assert exact is True
    assert p == (5.0, 25.0, 6.25, 10.0, 0.50)


def test_longest_prefix_not_swallowed():
    # opus-4-1 与 opus-4-8 价格不同，前缀匹配须最长优先
    p1, _ = pricing.price_of("claude-opus-4-1-20250805")
    assert p1 == (15.0, 75.0, 18.75, 30.0, 1.50)
    p8, _ = pricing.price_of("claude-opus-4-8")
    assert p8 == (5.0, 25.0, 6.25, 10.0, 0.50)


def test_sonnet5_date_switch():
    intro, _ = pricing.price_of("claude-sonnet-5")
    assert intro == (2.0, 10.0, 2.50, 4.0, 0.20)
    after, _ = pricing.price_of("claude-sonnet-5", "2026-10-01")
    assert after == (3.0, 15.0, 3.75, 6.0, 0.30)
    before, _ = pricing.price_of("claude-sonnet-5", "2026-08-01")
    assert before == (2.0, 10.0, 2.50, 4.0, 0.20)


def test_unknown_model_fallback_estimated():
    p, exact = pricing.price_of("gpt-9-turbo")
    assert exact is False
    assert p == (3.0, 15.0, 3.75, 6.0, 0.30)


def test_row_cost_input_only():
    cost, exact = pricing.row_cost({"model": "claude-opus-4-8", "input": 1_000_000})
    assert exact is True
    assert abs(cost - 5.0) < 1e-9


def test_row_cost_cache_write_5m():
    cost, _ = pricing.row_cost({"model": "claude-opus-4-8", "cache_w": 1_000_000})
    assert abs(cost - 6.25) < 1e-9


def test_row_cost_cache_write_1h_split():
    cost, _ = pricing.row_cost({"model": "claude-opus-4-8", "cache_w": 1_000_000, "cache_w1h": 400_000})
    # w5=600k*6.25=3.75 + w1h=400k*10.0=4.0 → 7.75
    assert abs(cost - 7.75) < 1e-9


def test_row_cost_cache_read_cheap():
    cost, _ = pricing.row_cost({"model": "claude-opus-4-8", "cache_r": 1_000_000})
    assert abs(cost - 0.50) < 1e-9


def test_synthetic_row_zero_cost():
    cost, exact = pricing.row_cost({"model": "<synthetic>", "input": 9_999_999})
    assert exact is True
    assert cost == 0.0
