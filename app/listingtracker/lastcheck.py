"""What the latest Recheck All or search found: which listings changed, and how.

Kept in data/last_changes.json so the desktop list and the phone can both put those listings
first ("Changes first" sort) and mark them. Each check that finishes replaces it; one stopped
early that found nothing leaves the previous check's changes in place.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Iterable, Optional

from listingtracker.models import Status
from listingtracker.paths import DATA_DIR

logger = logging.getLogger(__name__)

PATH = DATA_DIR / "last_changes.json"
SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
SOLD = {Status.SOLD.value, Status.SOLD_CONDITIONAL.value}
# Taken off the market: like a sold home, there's nothing to buy
OFF_MARKET = {Status.TERMINATED.value, Status.EXPIRED.value, Status.DELISTED.value}


def can_buy(status) -> bool:
    """Whether a home with this status can still be bought: a sold or withdrawn one can't, so it
    never "qualifies". An unknown status gets the benefit of the doubt."""
    return getattr(status, "value", status) not in SOLD | OFF_MARKET


def save(changes: Iterable, new_ids: Iterable[int] = (), job: str = "recheck",
         stopped_early: bool = False) -> None:
    """Keep the changes a check found (each with listing_id, severity, description), and the
    listings a search added."""
    found: dict[str, dict] = {}
    for c in changes:
        entry = found.setdefault(str(c.listing_id), {"severity": c.severity, "changes": []})
        if SEVERITY_ORDER.get(c.severity, 3) < SEVERITY_ORDER.get(entry["severity"], 3):
            entry["severity"] = c.severity
        if c.description:
            entry["changes"].append(c.description)
    for lid in new_ids:
        found.setdefault(str(lid), {"severity": "info", "changes": []})["new"] = True
    if stopped_early and not found:
        return
    data = {"at": datetime.now().astimezone().isoformat(timespec="seconds"), "job": job,
            "listings": found}
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(PATH)
    except OSError as e:
        logger.warning("Couldn't save the last check's changes: %s", e)


def load() -> tuple[Optional[str], dict[int, dict]]:
    """(when the check finished, {listing id: {"severity", "changes", "new"?}})."""
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        return data.get("at"), {int(k): v for k, v in (data.get("listings") or {}).items()}
    except (OSError, ValueError, AttributeError):
        return None, {}


def rank(entry: dict) -> int:
    """Order among changed listings: sold or taken off the market first, then price and other
    notable changes, then the rest and new listings."""
    return SEVERITY_ORDER.get(entry.get("severity"), 3)


def label(entry: dict) -> str:
    """A short word for the list: NEW for a listing the search added, else CHANGED."""
    return "NEW" if entry.get("new") and not entry.get("changes") else "CHANGED"


def is_sold(status) -> bool:
    return getattr(status, "value", status) in SOLD
