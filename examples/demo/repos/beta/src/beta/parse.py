"""Parse raw capture lines."""
# MOCK ERR-05=print_statements
from beta import report

FIELD_SEPARATOR = "|"


def parse_line(raw_line):
    """Split one capture line into its fields."""
    return [field.strip() for field in raw_line.split(FIELD_SEPARATOR)]


def parse_capture(raw_text):
    """Parse a whole capture and print a short summary."""
    parsed_rows = [parse_line(line) for line in raw_text.splitlines() if line]
    print(report.summary_line(parsed_rows))
    return parsed_rows
