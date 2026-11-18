"""Allowlisted observer metadata; transfer records never enter this channel."""

import json
import math
import re

from .framing import valid_text

_TEXT_LIMITS = {
    "request_id": 128,
    "transfer_id": 128,
    "peer_id": 128,
    "stdout": 8192,
    "stderr": 8192,
}
_CHOICES = {
    "event": {"sent", "received", "slow-request", "completion", "response", "lost"},
    "kind": {"artifact", "infection", "background"},
    "artifact_kind": {"python-pyc", "linux-elf"},
    "stage": {"transfer", "verification", "execution"},
    "status": {"success", "failure"},
    "error": {"launch failed", "execution timed out", "execution failed"},
}


def observer_metadata(event):
    """Copy bounded scalar fields or reject the entire event before queueing.

    Worker output is deliberately retained. This excludes direct file transfer;
    it does not attempt to redact data that an approved worker itself prints.
    Historical source previews are read from saved runs, never newly ingested.
    """
    if not isinstance(event, dict) or "event" not in event:
        raise ValueError("invalid activity metadata")
    result = {}
    for key, value in event.items():
        if key in _TEXT_LIMITS:
            valid = isinstance(value, str) and len(value) <= _TEXT_LIMITS[key]
        elif key in _CHOICES:
            valid = isinstance(value, str) and value in _CHOICES[key]
        elif key == "text":
            valid = valid_text(value)
        elif key == "digest_prefix":
            valid = isinstance(value, str) and re.fullmatch("[0-9a-f]{12}", value)
        elif key in ("size", "count"):
            valid = type(value) is int and 0 <= value <= (
                16 * 1024 * 1024 if key == "size" else 2**63 - 1
            )
        elif key == "elapsed":
            valid = type(value) in (int, float) and math.isfinite(value) and value >= 0
        elif key in ("stdout_truncated", "stderr_truncated"):
            valid = type(value) is bool
        else:
            valid = False
        if not valid:
            raise ValueError("invalid activity metadata field")
        result[key] = value
    # JSON escaping can expand captured control bytes sixfold. Reserve space for
    # both streams and envelope metadata inside the observer's 64 KiB framing.
    for name in ("stdout", "stderr"):
        value = result.get(name)
        if value and len(json.dumps(value).encode("utf-8")) > 24 * 1024:
            low, high = 0, len(value)
            while low < high:
                middle = (low + high + 1) // 2
                if len(json.dumps(value[:middle]).encode("utf-8")) <= 24 * 1024:
                    low = middle
                else:
                    high = middle - 1
            result[name] = value[:low]
            result[name + "_truncated"] = True
    return result
