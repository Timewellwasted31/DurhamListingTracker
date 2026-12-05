"""Where each listing is on the map, for how near two homes are (comparables.nearby).

Each listing is looked up once, in the background, with the map's address search (Photon, then
Nominatim for a house number Photon lacks), and kept in the map's cache. Only an exact spot counts: the listing's house number on its street, or a
street short enough (under a kilometre end to end) that anywhere on it is near the home. A long
street or no match leaves the listing without a spot, and nearness falls back to its address and
neighbourhood; a miss is tried again after a month.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import urllib.parse
from contextlib import closing
from datetime import date, timedelta
from typing import Optional

from listingtracker import geo

logger = logging.getLogger(__name__)

PREFIX = "spot:"
NEAR_KM = 1.0           # homes this close are nearby
SHORT_STREET_KM = 1.0   # a street result counts only when the whole street is this short
RETRY_DAYS = 30
PAUSE_S = 1.2           # between lookups: the search is a free public service


def key(address: str, city: str) -> str:
    return f"{PREFIX}{(address or '').strip().lower()}|{(city or '').strip().lower()}"


def spots() -> dict[str, tuple[float, float]]:
    """Every listing spot found so far, by key (one read of the cache)."""
    try:
        with closing(geo._cache_connect()) as con:
            rows = con.execute("SELECT key, value FROM kv WHERE key LIKE ?", (PREFIX + "%",)).fetchall()
    except Exception as e:
        logger.debug("listing spots unreadable: %s", e)
        return {}
    out = {}
    for k, v in rows:
        try:
            d = json.loads(v)
        except ValueError:
            continue
        if "lat" in d:
            out[k] = (d["lat"], d["lon"])
    return out


def spot_of(listing, known: Optional[dict] = None) -> Optional[tuple[float, float]]:
    return (known if known is not None else spots()).get(key(listing.address, listing.city))


def distance_km(a: tuple[float, float], b: tuple[float, float]) -> float:
    return geo.haversine_km(a, b)


def _words(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", (text or "").lower())


DIRECTIONS = {"n", "s", "e", "w"}


def _street_name(text: str) -> list[str]:
    """A street's name in the usual short form, any house number dropped: '221 Ormond Drive' ->
    ['ormond', 'dr'], 'Simcoe Street North' -> ['simcoe', 'st', 'n']."""
    from listingtracker.comparables import _STREET_WORDS
    words = _words(text)
    while words and words[0].isdigit():
        words = words[1:]
    return [_STREET_WORDS.get(w, w) for w in words]


def same_street(listed: list[str], found: list[str]) -> bool:
    """The listing's street and a search result's are one street: the same words, or the result
    with only a street type the listing left off ('Ormond' and 'Ormond Dr'); a north/south/east/
    west part must agree."""
    if not listed or not found:
        return False
    if listed == found:
        return True
    rest = found[len(listed):]
    return found[:len(listed)] == listed and not (set(rest) & DIRECTIONS) and len(rest) <= 1


def _extent_km(extent) -> Optional[float]:
    """The diagonal of a Photon extent [min lon, max lat, max lon, min lat]."""
    if not extent or len(extent) != 4:
        return None
    w, n, e, s = extent
    return geo.haversine_km((s, w), (n, e))


def pick(features: list[dict], address: str, city: str,
         houses_only: bool = False) -> Optional[tuple[float, float]]:
    """The spot for an address among Photon's results: the same house number on the same street,
    or (unless houses_only) the same street when it's short; else None."""
    words = _words(address)
    if len(words) < 2 or not words[0].isdigit():
        return None
    number, street = words[0], _street_name(address)
    usable = []
    for f in features:
        p = f.get("properties") or {}
        coords = (f.get("geometry") or {}).get("coordinates") or []
        if len(coords) < 2:
            continue
        place_city = (p.get("city") or p.get("county") or "").lower()
        if city and place_city and city.lower() not in place_city and place_city not in city.lower():
            continue
        usable.append((p, (float(coords[1]), float(coords[0]))))
    for p, spot in usable:
        if str(p.get("housenumber") or "").lower() == number and same_street(street, _street_name(p.get("street"))):
            return spot
    if houses_only:
        return None
    for p, spot in usable:
        if p.get("type") != "street" or not same_street(street, _street_name(p.get("name"))):
            continue
        size = _extent_km(p.get("extent"))
        if size is not None and size <= SHORT_STREET_KM:
            return spot
    return None


def pick_nominatim(items: list, address: str) -> Optional[tuple[float, float]]:
    """The spot among Nominatim's results: the same house number on the same street."""
    words = _words(address)
    if len(words) < 2 or not words[0].isdigit():
        return None
    for it in items if isinstance(items, list) else []:
        a = it.get("address") or {}
        if (str(a.get("house_number") or "").lower() == words[0]
                and same_street(_street_name(address), _street_name(a.get("road")))):
            return float(it["lat"]), float(it["lon"])
    return None


def locate(address: str, city: str) -> Optional[tuple[float, float]]:
    """Look the address up: Photon, then Nominatim for an exact house number Photon didn't have
    (raises OSError or ValueError when the search can't be reached)."""
    query = ", ".join(x for x in (address, city, "Ontario") if x)
    params = [("q", query), ("limit", 5), ("lat", geo.DEFAULT_CENTER[0]), ("lon", geo.DEFAULT_CENTER[1]),
              ("bbox", ",".join(str(v) for v in geo.SEARCH_BBOX))]
    data = geo._get_json(f"{geo.PHOTON_URL}/api/?{urllib.parse.urlencode(params)}")
    exact = pick(data.get("features") or [], address, city, houses_only=True)
    if exact:
        return exact
    time.sleep(PAUSE_S)
    params = [("q", query), ("format", "jsonv2"), ("addressdetails", 1), ("limit", 3)]
    exact = pick_nominatim(geo._get_json(f"{geo.NOMINATIM_URL}/search?{urllib.parse.urlencode(params)}"), address)
    return exact or pick(data.get("features") or [], address, city)


def _due(listings) -> list:
    """Listings with no spot and no recent miss."""
    try:
        with closing(geo._cache_connect()) as con:
            seen = dict(con.execute("SELECT key, value FROM kv WHERE key LIKE ?", (PREFIX + "%",)).fetchall())
    except Exception:
        return []
    cutoff = (date.today() - timedelta(days=RETRY_DAYS)).isoformat()
    out, keys = [], set()
    for lst in listings:
        k = key(lst.address, lst.city)
        if not lst.address or k in keys:
            continue
        keys.add(k)
        try:
            before = json.loads(seen[k]) if k in seen else {}
        except ValueError:
            before = {}
        if "lat" in before or before.get("missed", "") >= cutoff:
            continue
        out.append(lst)
    return out


_locating = threading.Lock()


def locate_soon(listings) -> None:
    """Find the spots of the listings not looked up yet, one at a time in the background; stops
    for now when the search can't be reached."""
    todo = _due(listings)
    if not todo or not _locating.acquire(blocking=False):
        return

    def run():
        found = missed = 0
        try:
            for lst in todo:
                try:
                    spot = locate(lst.address, lst.city)
                except (OSError, ValueError) as e:
                    logger.info("Listing spots: search unreachable (%s), trying again later", e)
                    break
                value = {"lat": spot[0], "lon": spot[1]} if spot else {"missed": date.today().isoformat()}
                geo._cache_put(key(lst.address, lst.city), value)
                found, missed = found + bool(spot), missed + (not spot)
                time.sleep(PAUSE_S)
        finally:
            _locating.release()
            if found or missed:
                logger.info("Listing spots: %d found, %d without an exact spot", found, missed)

    threading.Thread(target=run, name="listing-spots", daemon=True).start()


def near(a, b, known: dict) -> Optional[float]:
    """How far apart two listings are (km), when both have spots."""
    pa, pb = spot_of(a, known), spot_of(b, known)
    if not pa or not pb:
        return None
    return distance_km(pa, pb)

