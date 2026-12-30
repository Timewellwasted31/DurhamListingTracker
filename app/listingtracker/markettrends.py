"""Which way home prices and rents have been going around Durham, for the Offers tab's best and
worst cases when buying is set against renting.

Rents: CMHC's yearly survey of average rents in Oshawa (one and two bedroom units), and new homes:
Statistics Canada's New Housing Price Index for Oshawa, both read from Statistics Canada's public
data service once a week and kept in data/market_trends.json. Resale condos: the sales the app has
recorded from strata.ca's building histories (price per sqft, by year).
"""

from __future__ import annotations

import json
import logging
import statistics
import threading
import time
import urllib.request
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Optional

from listingtracker.paths import DATA_DIR

logger = logging.getLogger(__name__)

CACHE_PATH: Path = DATA_DIR / "market_trends.json"
REFRESH_DAYS = 7
WDS = "https://www150.statcan.gc.ca/t1/wds/rest/getDataFromCubePidCoordAndLatestNPeriods"
# (table, coordinate, periods): Oshawa's average rents (row and apartment structures) for one and
# two bedroom units, yearly; Oshawa's New Housing Price Index (house and land), monthly
SERIES = {
    "rent_1bed": (34100133, "104.3.2.0.0.0.0.0.0.0", 10),
    "rent_2bed": (34100133, "104.3.3.0.0.0.0.0.0.0", 10),
    "new_homes": (18100205, "19.1.0.0.0.0.0.0.0.0", 121),
}
MIN_SALES = 10  # a year of recorded condo sales counts toward the trend with at least this many


def _tls():
    """certifi's certificates when it's there: Windows' own store can hold an expired one in the
    chain Statistics Canada's site sends."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _fetch() -> dict:
    body = json.dumps([{"productId": pid, "coordinate": coord, "latestN": n}
                       for pid, coord, n in SERIES.values()]).encode()
    req = urllib.request.Request(WDS, data=body, headers={"Content-Type": "application/json",
                                                          "User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30, context=_tls()) as resp:
        answers = json.loads(resp.read().decode("utf-8"))
    # The answers come in any order: each is matched by its table and coordinate
    by_key = {(pid, coord): name for name, (pid, coord, _) in SERIES.items()}
    out = {}
    for answer in answers:
        obj = answer.get("object") or {}
        name = by_key.get((obj.get("productId"), obj.get("coordinate")))
        if name:
            out[name] = [(p["refPer"][:7], p["value"]) for p in obj.get("vectorDataPoint") or []
                         if p.get("value") is not None]
    return out


def load(path: Optional[Path] = None) -> dict:
    try:
        return json.loads((path or CACHE_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def refresh(force: bool = False, path: Optional[Path] = None) -> bool:
    """Read the series again unless read in the last REFRESH_DAYS. True when they changed; a
    failed read keeps the last ones."""
    path = path or CACHE_PATH
    old = load(path)
    if not force and old.get("fetched"):
        try:
            if (datetime.now() - datetime.fromisoformat(old["fetched"])).days < REFRESH_DAYS:
                return False
        except ValueError:
            pass
    try:
        series = _fetch()
    except Exception as e:
        logger.warning("Couldn't read the market trends from Statistics Canada: %s", e)
        return False
    if not any(series.values()):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"fetched": datetime.now().isoformat(timespec="seconds"), "series": series}),
                    encoding="utf-8")
    return series != old.get("series")


def per_year(old: float, new: float, years: float) -> Optional[float]:
    """The yearly rate that takes old to new over the years, as a fraction."""
    if not old or not new or years <= 0:
        return None
    return (new / old) ** (1 / years) - 1


def _rates(points: list, step: int) -> dict:
    """{"last_year", "three_years", "long", "since", "until"} yearly rates from points spaced
    `step` apart (12 for monthly), the latest first measured against a year, three years and the
    first point before."""
    values = [v for _, v in points]
    if len(values) <= step:
        return {}
    out = {"since": points[0][0][:4], "until": points[-1][0], "last_year": per_year(values[-1 - step], values[-1], 1)}
    if len(values) > 3 * step:
        out["three_years"] = per_year(values[-1 - 3 * step], values[-1], 3)
    out["long"] = per_year(values[0], values[-1], (len(values) - 1) / step)
    return out


def _mean_rates(a: dict, b: dict) -> dict:
    out = {}
    for key in ("last_year", "three_years", "long"):
        both = [r[key] for r in (a, b) if r.get(key) is not None]
        if both:
            out[key] = sum(both) / len(both)
    out["since"], out["until"] = a.get("since") or b.get("since"), a.get("until") or b.get("until")
    return out


def condo_resales() -> list[tuple[str, float]]:
    """[(year, median sold price per sqft)] of the condo sales recorded from strata.ca, for years
    with at least MIN_SALES of them."""
    from listingtracker.db import _connect
    with _connect() as conn:
        rows = conn.execute("SELECT substr(sold_date, 1, 4), sold_price / sqft FROM building_sales "
                            "WHERE sqft > 300 AND sold_price > 50000").fetchall()
    by_year: dict[str, list[float]] = {}
    for year, ppsf in rows:
        by_year.setdefault(year, []).append(ppsf)
    return sorted((y, statistics.median(v)) for y, v in by_year.items() if len(v) >= MIN_SALES)


def trends(data: Optional[dict] = None) -> dict:
    """{"home": [measure], "rent": [measure]}, a measure: {"label", "source", "last_year",
    "three_years", "long", "since", "until"} (rates a year, as fractions; any may be missing)."""
    data = load() if data is None else data
    series = data.get("series") or {}
    home, rent = [], []
    resales = _rates(condo_resales(), 1)
    if resales:
        home.append({"label": "Durham condo resales (price per sqft)", "source": "sales recorded by the app",
                     **resales})
    new = _rates(series.get("new_homes") or [], 12)
    if new:
        home.append({"label": "Oshawa new homes (price index)", "source": "Statistics Canada", **new})
    rents = _mean_rates(_rates(series.get("rent_1bed") or [], 1), _rates(series.get("rent_2bed") or [], 1))
    if rents.get("last_year") is not None:
        rent.append({"label": "Oshawa average rents (1 and 2 bedrooms)", "source": "CMHC, via Statistics Canada",
                     **rents})
    return {"home": home, "rent": rent}


def typical(found: Optional[dict] = None) -> Optional[tuple[float, float]]:
    """(home growth, rent growth) a year: the average of every rate the trends show (last year,
    three years, the long run), as fractions. None without both trends."""
    found = trends() if found is None else found
    rates = {kind: [m[k] for m in found[kind] for k in ("last_year", "three_years", "long") if m.get(k) is not None]
             for kind in ("home", "rent")}
    if not rates["home"] or not rates["rent"]:
        return None
    return (sum(rates["home"]) / len(rates["home"]), sum(rates["rent"]) / len(rates["rent"]))


def _range(measures: list) -> Optional[tuple[float, float]]:
    rates = [m[k] for m in measures for k in ("last_year", "three_years", "long") if m.get(k) is not None]
    return (min(rates), max(rates)) if rates else None


def scenarios(assumptions, found: Optional[dict] = None) -> Optional[dict]:
    """{"best": Assumptions, "worst": Assumptions} for buying against renting: home prices and rents
    at the highest and the lowest yearly rates the trends show (last year, three years, the long
    run); the rest as the buyer set them. None without both trends."""
    found = trends() if found is None else found
    homes, rents = _range(found["home"]), _range(found["rent"])
    if not homes or not rents:
        return None
    return {"best": replace(assumptions, home_growth=round(homes[1], 4), rent_growth=round(rents[1], 4)),
            "worst": replace(assumptions, home_growth=round(homes[0], 4), rent_growth=round(rents[0], 4))}


def refresh_in_background() -> None:
    """Read the series now and then every day (they're read again only once a week)."""
    def run():
        while True:
            try:
                refresh()
            except Exception as e:
                logger.warning("Market trend refresh failed: %s", e)
            time.sleep(24 * 3600)
    threading.Thread(target=run, name="market-trends", daemon=True).start()
