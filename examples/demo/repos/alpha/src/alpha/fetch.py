"""Fetch scan results from the collector."""
import logging

from alpha.net import retry

log = logging.getLogger(__name__)
DEFAULT_TIMEOUT = 30


def fetch_results(client, scan_id):
    """Return the results of one scan."""
    log.info("fetching scan %s", scan_id)
    return retry(lambda: client.get(scan_id, timeout=DEFAULT_TIMEOUT))


def fetch_many(client, scan_ids):
    """Return results for several scans, in order."""
    return [fetch_results(client, scan_id) for scan_id in scan_ids]
