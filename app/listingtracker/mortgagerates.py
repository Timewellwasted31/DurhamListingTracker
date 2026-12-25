"""The best mortgage rates on offer in Ontario, read from wowa.ca's rate table.

The page lists each lender's rate by term (1 to 10 years), fixed or variable, and by how much is
put down: "insured" (under 20% down, with CMHC insurance), "insurable" (20% or more, 25-year
amortization) and "uninsurable" (20% or more over 30 years). The lowest of each is kept in
data/mortgage_rates.json, read again every REFRESH_HOURS, and the buyer profile's main rate follows
the best one for its type (profiles.main_rate).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from listingtracker.paths import DATA_DIR

logger = logging.getLogger(__name__)

URL = "https://wowa.ca/mortgage-rates"
SOURCE = "wowa.ca"
CACHE_PATH: Path = DATA_DIR / "mortgage_rates.json"
REFRESH_HOURS = 12
CATEGORIES = ("insured", "insurable", "uninsurable")
_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def parse(html: str) -> dict:
    """{"updated": when the site last changed them, "rates": {term: {kind: {category: {"rate": %,
    "lender": name}}}}} with the lowest advertised (not posted) rate of each, terms as strings."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not m:
        return {}
    try:
        queries = json.loads(m.group(1))["props"]["pageProps"]["dehydratedState"]["queries"]
    except (ValueError, KeyError, TypeError):
        return {}
    table = next((q["state"]["data"] for q in queries
                  if isinstance(q, dict) and q.get("queryKey") == ["/api/backend/mortgage/v2/rates", "ON"]), None)
    rates: dict = {}
    updated = ""
    for term_key, kinds in (table or {}).items():
        try:
            term = float(term_key)
        except ValueError:
            continue
        if term != int(term) or not 1 <= term <= 10 or not isinstance(kinds, dict):
            continue
        for kind in ("fixed", "variable"):
            for category in CATEGORIES:
                offers = (kinds.get(kind) or {}).get(category) or []
                best = None
                for o in offers if isinstance(offers, list) else []:
                    rate = o.get("rate") if isinstance(o, dict) else None
                    if o.get("posted") or isinstance(rate, bool) or not isinstance(rate, (int, float)) \
                            or not 0.5 <= rate <= 20:
                        continue
                    if best is None or rate < best["rate"]:
                        best = {"rate": float(rate), "lender": str(o.get("source") or "")}
                    updated = max(updated, str(o.get("updated") or ""))
                if best:
                    rates.setdefault(str(int(term)), {}).setdefault(kind, {})[category] = best
    # The site's own pick of the lowest, where it makes one (terms 1 to 5): it leaves out offers
    # with conditions the full list doesn't show
    lowest = next((q["state"]["data"] for q in queries if isinstance(q, dict)
                   and q.get("queryKey") == ["/api/backend/mortgage/v2/rates/lowest_rates_table"]), None)
    for term_key, kinds in ((lowest or {}).get("ON") or {}).items():
        if term_key not in rates or not isinstance(kinds, dict):
            continue
        for kind in ("fixed", "variable"):
            for category in CATEGORIES:
                o = (kinds.get(kind) or {}).get(category)
                rate = o.get("rate") if isinstance(o, dict) else None
                if isinstance(rate, (int, float)) and not isinstance(rate, bool) and 0.5 <= rate <= 20:
                    rates[term_key].setdefault(kind, {})[category] = {"rate": float(rate),
                                                                      "lender": str(o.get("source") or "")}
    return {"updated": updated[:10], "rates": rates} if rates else {}


def load(path: Optional[Path] = None) -> dict:
    try:
        return json.loads((path or CACHE_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def refresh(force: bool = False, path: Optional[Path] = None) -> bool:
    """Read the rates again unless they were read in the last REFRESH_HOURS. True when they
    changed. A failed read keeps the last ones."""
    path = path or CACHE_PATH
    old = load(path)
    if not force and old.get("fetched"):
        try:
            if (datetime.now() - datetime.fromisoformat(old["fetched"])).total_seconds() < REFRESH_HOURS * 3600:
                return False
        except ValueError:
            pass
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": _USER_AGENT})
        with urllib.request.urlopen(req, timeout=30) as resp:
            html = resp.read().decode("utf-8", errors="replace")
    except Exception as e:
        logger.warning("Couldn't read mortgage rates from %s: %s", SOURCE, e)
        return False
    found = parse(html)
    if not found:
        logger.warning("No mortgage rates found on %s's page", SOURCE)
        return False
    found["fetched"] = datetime.now().isoformat(timespec="seconds")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(found, indent=1), encoding="utf-8")
    changed = found["rates"] != old.get("rates")
    logger.info("Mortgage rates read from %s (%s)", SOURCE, "changed" if changed else "unchanged")
    return changed


def category_for(down_payment_available: float, price_ceiling: float, amortization_years: int) -> str:
    """Which of the site's rates fits the buyer: under 20% down needs CMHC insurance; with 20% or
    more, a 30-year amortization can't be insured."""
    if price_ceiling and down_payment_available < 0.2 * price_ceiling:
        return "insured"
    return "uninsurable" if amortization_years > 25 else "insurable"


def best(kind: str, term: int, category: str, data: Optional[dict] = None) -> Optional[dict]:
    """The best rate found for this type: {"rate": fraction, "lender", "category", "updated",
    "source"}, or None when none was found."""
    data = load() if data is None else data
    offers = ((data.get("rates") or {}).get(str(term)) or {}).get(kind) or {}
    order = [category] + [c for c in CATEGORIES if c != category]
    for c in order:  # the buyer's own kind first; another kind's rate beats none
        o = offers.get(c)
        if o:
            return {"rate": round(o["rate"] / 100, 6), "lender": o.get("lender") or "", "category": c,
                    "updated": data.get("updated") or "", "source": SOURCE}
    return None


def describe(found: Optional[dict]) -> str:
    """"best found online: Butler Mortgage, via wowa.ca, Dec 24" for showing beside the rate."""
    if not found:
        return ""
    when = ""
    try:
        when = datetime.fromisoformat(found["updated"]).strftime(", %b %d").replace(" 0", " ")
    except (KeyError, ValueError):
        pass
    lender = f"{found['lender']}, " if found.get("lender") else ""
    return f"best found online: {lender}via {found['source']}{when}"


def refresh_in_background(on_change: Callable[[], None]) -> None:
    """Read the rates now and every REFRESH_HOURS, calling on_change when they change."""
    def run():
        while True:
            try:
                if refresh():
                    on_change()
            except Exception as e:
                logger.warning("Mortgage rate refresh failed: %s", e)
            time.sleep(REFRESH_HOURS * 3600)
    threading.Thread(target=run, name="mortgage-rates", daemon=True).start()
