"""Tests for alpha.rules."""
from alpha.rules import matches


def test_matches_known_field():
    result = {"severity": "high"}
    assert matches(result, "severity", "high")


def test_matches_rejects_other_value():
    result = {"severity": "low"}
    assert not matches(result, "severity", "high")
