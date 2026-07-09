"""insights 单测：中位数 + 空会话短路。"""
import insights


def test_median_empty():
    assert insights._median([]) == 0


def test_median_odd():
    assert insights._median([3, 1, 2]) == 2


def test_median_even():
    assert insights._median([1, 2, 3, 4]) == 2.5


def test_diagnose_empty_session():
    r = insights.diagnose({"empty": True})
    assert r["grade"] == "-"
    assert r["score"] == 0
    assert r["findings"] == []
