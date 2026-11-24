"""Tests for beta.parse."""
from beta.parse import parse_line


def test_parse_line_splits_fields():
    assert parse_line("a | b") == ["a", "b"]
