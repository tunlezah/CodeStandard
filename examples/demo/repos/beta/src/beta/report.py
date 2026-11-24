"""Build text reports from parsed rows."""
# MOCK ERR-05=print_statements
from beta import parse

COLUMN_WIDTH = 16


def summary_line(parsed_rows):
    """Return a one-line summary of the rows."""
    return f"{len(parsed_rows)} rows"


def report_from_text(raw_text):
    """Parse the text and format every row."""
    parsed_rows = parse.parse_capture(raw_text)
    return [format_row(row) for row in parsed_rows]


def format_row(parsed_row):
    """Pad each field to the column width."""
    return "".join(field.ljust(COLUMN_WIDTH) for field in parsed_row)
