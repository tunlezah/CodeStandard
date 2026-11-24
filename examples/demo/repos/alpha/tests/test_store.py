"""Tests for alpha.store."""
from alpha.store import load_result, save_result


def test_save_then_load_round_trips(tmp_path):
    expected_result = {"host": "a", "port": 22}
    save_result(tmp_path, "scan-1", expected_result)
    assert load_result(tmp_path, "scan-1") == expected_result
