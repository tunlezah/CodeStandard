"""Store scan results on disk."""
import json
import logging
from pathlib import Path

from alpha.net import retry

log = logging.getLogger(__name__)
RESULT_SUFFIX = ".json"


def save_result(directory, scan_id, result):
    """Write one result as JSON and return its path."""
    target_path = Path(directory) / f"{scan_id}{RESULT_SUFFIX}"
    retry(lambda: target_path.write_text(json.dumps(result)))
    log.info("saved %s", target_path)
    return target_path


def load_result(directory, scan_id):
    """Read one stored result."""
    source_path = Path(directory) / f"{scan_id}{RESULT_SUFFIX}"
    return json.loads(source_path.read_text())
