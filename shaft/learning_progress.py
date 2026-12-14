"""Read the supervisor's aggregate battery signal for the idle slate."""
from __future__ import annotations

import errno
import json
import sys
from pathlib import Path

from .base_rate import _read_no_link

FILE = "self/learning_progress.json"
QUESTION = "paired-advantage-v1"
REGIONS = ("coding", "research")


def _valid(row: object) -> bool:
    if (not isinstance(row, dict) or type(row.get("nights")) is not int or row["nights"] < 0
            or type(row.get("ready")) is not bool or row.get("signal") not in ("learning", "forgetting", "none")
            or "slope_per_week" not in row or "p" not in row):
        return False
    slope, p = row["slope_per_week"], row["p"]
    if row["ready"]:
        return (type(slope) in (int, float) and abs(slope) <= sys.float_info.max
                and type(p) in (int, float) and 0 <= p <= 1)
    return slope is None and p is None and row["signal"] == "none"


def load(root: Path) -> tuple[dict | None, str | None]:
    """Return no error for a file the supervisor has yet to write."""
    try:
        data = json.loads(_read_no_link(Path(root), FILE))
    except FileNotFoundError:
        return None, None
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR, errno.EMLINK):
            return None, f"{FILE}: a link (or self/ is not a folder), not read"
        return None, f"{FILE}: {e}"
    except (ValueError, RecursionError) as e:
        return None, f"{FILE}: {e}"
    if not isinstance(data, dict) or data.get("question") != QUESTION:
        return None, f"{FILE}: expected question {QUESTION!r}"
    regions = data.get("regions")
    if not isinstance(regions, dict) or not all(_valid(regions.get(region)) for region in REGIONS):
        return None, f"{FILE}: invalid region data"
    return data, None
