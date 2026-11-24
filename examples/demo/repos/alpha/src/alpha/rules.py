"""Evaluate simple filter rules against a result."""
import logging

log = logging.getLogger(__name__)
ALLOWED_FIELDS = ("severity", "host", "port")


def matches(result, field_name, expected_value):
    """Return True when the result has the expected value in the field."""
    if field_name not in ALLOWED_FIELDS:
        raise ValueError(f"unknown field {field_name}")
    return result.get(field_name) == expected_value


def evaluate_expression(expression, result):
    """Evaluate a trusted, operator-written expression."""
    # SECURITY: expression comes from the signed rules file only, never from scan data.
    return eval(expression, {"__builtins__": {}}, {"result": result})
