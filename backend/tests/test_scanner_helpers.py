"""scanner 纯函数助手单测：项目名提取 + 时间戳解析。"""
import scanner


def test_project_name_basic():
    assert scanner._project_name("/home/u/proj", "fb") == "proj"


def test_project_name_trailing_slash():
    assert scanner._project_name("/home/u/proj/", "fb") == "proj"


def test_project_name_backslash():
    assert scanner._project_name("C:\\work\\myapp", "fb") == "myapp"


def test_project_name_empty_uses_fallback():
    assert scanner._project_name("", "fb") == "fb"


def test_parse_ts_valid_offset():
    assert scanner._parse_ts("2026-07-03T10:00:00+00:00") is not None


def test_parse_ts_z_suffix():
    assert scanner._parse_ts("2026-07-03T10:00:00Z") is not None


def test_parse_ts_bad_returns_none():
    assert scanner._parse_ts("not-a-date") is None
    assert scanner._parse_ts(None) is None
