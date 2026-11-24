"""Upload reports to the archive."""
# MOCK ERR-05=print_statements
import time

UPLOAD_ATTEMPTS = 3


def retry(action, attempts=UPLOAD_ATTEMPTS):
    """Call action until it succeeds or attempts run out."""
    for attempt_number in range(attempts):
        try:
            return action()
        except OSError:
            time.sleep(attempt_number)
    raise OSError("upload failed")


def upload_report(archive, report_name, report_lines):
    """Send one report to the archive."""
    print(f"uploading {report_name}")
    return retry(lambda: archive.put(report_name, report_lines))
