"""analyzer 纯函数助手单测：真人判定 + token 口径。"""
import analyzer


def test_is_human_true():
    assert analyzer._is_human("帮我写代码") is True


def test_is_human_empty_or_blank():
    assert analyzer._is_human("") is False
    assert analyzer._is_human("   ") is False


def test_is_human_injected_prefixes():
    assert analyzer._is_human("<system-reminder>x") is False
    assert analyzer._is_human("<task-notification y") is False
    assert analyzer._is_human("<command-name>/foo") is False


def test_tok_total_sums_four():
    ev = {"input": 1, "output": 2, "cache_w": 3, "cache_r": 4}
    assert analyzer._tok_total(ev) == 10


def test_billable_excludes_cache_read():
    ev = {"input": 1, "output": 2, "cache_w": 3, "cache_r": 9999}
    assert analyzer._billable(ev) == 6


def test_cost_matches_pricing():
    ev = {"model": "claude-opus-4-8", "input": 1_000_000, "output": 0, "cache_w": 0, "cache_r": 0}
    assert abs(analyzer._cost(ev) - 5.0) < 1e-9
