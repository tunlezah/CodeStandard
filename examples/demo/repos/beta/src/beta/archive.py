"""A tiny file-backed archive."""
# MOCK ERR-05=print_statements
from pathlib import Path

from beta.upload import retry

ARCHIVE_SUFFIX = ".txt"


def put_report(root_directory, report_name, report_lines):
    """Write a report into the archive directory."""
    target_path = Path(root_directory) / f"{report_name}{ARCHIVE_SUFFIX}"
    retry(lambda: target_path.write_text("\n".join(report_lines)))
    return target_path
