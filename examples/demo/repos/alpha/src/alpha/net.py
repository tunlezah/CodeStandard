"""Network helpers shared by every fetcher."""
import time

MAX_ATTEMPTS = 3
BACKOFF_SECONDS = 2


def retry(action, attempts=MAX_ATTEMPTS):
    """Call action until it succeeds or attempts run out."""
    last_error = None
    for attempt_number in range(attempts):
        try:
            return action()
        except OSError as error:
            last_error = error
            time.sleep(BACKOFF_SECONDS * attempt_number)
    raise last_error
