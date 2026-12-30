"""Listing pages saved at each fetch, and refreshing the database from them.

Every fetch keeps its page as cache/html/<date>/<snapshot id>.html.gz. When the app learns to read
something new from a page, listings fetched before then are filled in from their newest saved page
instead of waiting to be fetched again.
"""

from __future__ import annotations

import gzip
import logging
import re
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# Raise this whenever an adapter learns to read something new from a page. Every listing is then
# refreshed once from its newest saved page, the next time the app starts.
#   1: site price history   2: Wahi photos, earlier sales   3: area sales, Wahi and Strata home types
#   4: leases no longer counted as earlier sales
#   5: what the maintenance fee covers, read properly on Strata and condos.ca
#   6: condos.ca status from the listing's header (sold ones read as for sale); photos of other
#      homes shown on a listing's page removed
#   7: condos.ca read from the listing's own data: list date (days on market), balcony, exposure,
#      locker, parking, possession, ensuite laundry, building age
#   8: rentals' rent and terms from their own page
#   9: a room in a shared home read from a condos.ca rental's ad
PAGE_DATA_VERSION = 9
STATE_KEY = "page_data_version"
# Sites whose status reading improved, so a listing's latest status is re-read from its saved page
# (only these: an older page from another site can read differently for other reasons)
STATUS_REREAD = {"condos.ca"}
# Sites whose page details (balcony, exposure, locker…) are now read better: a listing's blank
# details are filled from its saved page
DETAILS_REREAD = {"condos.ca"}
# A rental's details, re-read from its latest saved page: strata.ca rentals took a sale's price (the
# rent is now read from the page's own listing), and a rental's terms are kept now
RENTAL_REREAD = ("list_price", "furnished", "lease_term", "pets", "portion", "possession_date",
                 "rent_controlled", "fee_includes", "parking", "sqft_min", "sqft_max", "property_type",
                 "ensuite_laundry", "broker")


def newest_pages() -> dict[int, tuple[str, Path]]:
    """{listing id: (listing url, its newest saved page)} for listings that have one."""
    from listingtracker.db import get_snapshot_ids
    from listingtracker.paths import HTML_CACHE_DIR

    files = {p.name.split(".")[0]: p for p in HTML_CACHE_DIR.glob("*/*.html.gz")}
    newest: dict[int, tuple[str, Path]] = {}
    for snap_id, listing_id, url in get_snapshot_ids():  # oldest first, so the last one wins
        page = files.get(str(snap_id))
        if page:
            newest[listing_id] = (url, page)
    return newest


def refresh(force: bool = False) -> dict[str, int]:
    """Re-read every listing's newest saved page once per PAGE_DATA_VERSION: price history and
    earlier sales are replaced with what it says, and photos are added where a listing has none.
    Returns how many listings got each."""
    from listingtracker import db
    from listingtracker.fetcher import get_adapter_for_url

    filled = {"price history": 0, "earlier sales": 0, "photos": 0, "area sales": 0, "fee inclusions": 0,
              "statuses": 0, "other homes' photos removed": 0, "details": 0, "rentals": 0}
    if not force and db.get_state(STATE_KEY) == str(PAGE_DATA_VERSION):
        return filled
    filled["other homes' photos removed"] = db.drop_other_homes_pictures()
    has_photos = set(db.get_first_image_urls())
    latest = db.get_all_latest_snapshots()
    rentals = {lst.id for lst in db.get_all_listings(active_only=False) if lst.deal == "rent"}

    for listing_id, (url, path) in newest_pages().items():
        adapter = get_adapter_for_url(url)
        if not adapter:
            continue
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                html = f.read()
            parsed = adapter.parse(html, url=url)
            if parsed.get("list_date") or parsed.get("price_history"):
                db.save_price_history(listing_id, parsed.get("list_date"), parsed.get("price_history") or [])
                filled["price history"] += 1
            if "past_sales" in parsed:
                db.save_past_sales(listing_id, parsed["past_sales"])
                filled["earlier sales"] += bool(parsed["past_sales"])
            if parsed.get("area_sales"):
                db.save_area_sales(parsed["area_sales"])
                filled["area sales"] += len(parsed["area_sales"])
            if parsed.get("property_type"):
                db.fill_missing_property_type(listing_id, parsed["property_type"])
            if "fee_includes" in parsed:  # replaces what older readers took, junk included
                db.set_fee_includes(listing_id, parsed["fee_includes"] or None)
                filled["fee inclusions"] += bool(parsed["fee_includes"])
            if adapter.site_name in DETAILS_REREAD:
                filled["details"] += bool(db.fill_missing_fields(listing_id, parsed))
            # The status, when this page is the listing's latest check and now reads differently
            snap = latest.get(listing_id)
            status = parsed.get("status")
            if (adapter.site_name in STATUS_REREAD and snap and str(snap.id) == path.name.split(".")[0] and status
                    and status not in ("UNKNOWN", "BLOCKED") and status != snap.status.value):
                db.set_snapshot_status(snap.id, status)
                logger.info("Listing %s is %s by its saved page (was %s)", listing_id, status, snap.status.value)
                filled["statuses"] += 1
            if listing_id in rentals and parsed.get("is_rental") and snap and str(snap.id) == path.name.split(".")[0]:
                filled["rentals"] += _reread_rental(snap, parsed)
            if listing_id not in has_photos:
                urls = adapter.extract_images(html, url=url)
                if urls:
                    db.save_listing_images(listing_id, urls, source=adapter.site_name)
                    filled["photos"] += 1
        except Exception as e:  # one unreadable page shouldn't stop the rest
            logger.debug("Couldn't refresh listing %s from %s: %s", listing_id, path, e)

    db.set_state(STATE_KEY, str(PAGE_DATA_VERSION))
    logger.info("Refreshed from saved pages: %s", filled)
    return filled


def _reread_rental(snap, parsed: dict) -> int:
    """Set a rental's latest snapshot to what its saved page says (RENTAL_REREAD, and the status);
    1 when anything changed."""
    from listingtracker import db
    fields = {k: parsed[k] for k in RENTAL_REREAD if parsed.get(k) not in (None, "")}
    if (snap.sqft_min or 100) < 100 and not parsed.get("sqft_min"):  # a stray number, not a size
        fields["sqft_min"] = fields["sqft_max"] = None
    changed = {k: v for k, v in fields.items() if getattr(snap, k, None) != v}
    if changed:
        db.update_snapshot_fields(snap.id, changed)
    status = parsed.get("status")
    if status and status not in ("UNKNOWN", "BLOCKED") and status != snap.status.value:
        db.set_snapshot_status(snap.id, status)
        changed["status"] = status
    if "list_price" in changed:
        logger.info("Rental %s: rent $%s by its saved page (was $%s)", snap.listing_id,
                    f"{changed['list_price']:,.0f}", f"{snap.list_price or 0:,.0f}")
    return 1 if changed else 0


LINKS_STATE_KEY = "links_from_logs"
_NOT_ADDED_TWICE = re.compile(r"fetcher: (https?://\S+) is MLS (\w+), already tracked from ([\w.]+); not added twice")


def links_from_logs(logs_dir: Optional[Path] = None) -> int:
    """Once: the copies of tracked homes on other sites that searches turned away before the app
    kept their pages (each was logged), remembered as those homes' links. Returns how many."""
    from listingtracker import db
    from listingtracker.fetcher import get_adapter_for_url
    from listingtracker.paths import LOGS_DIR

    if db.get_state(LINKS_STATE_KEY):
        return 0
    added = 0
    for log in sorted((logs_dir or LOGS_DIR).glob("tracker-*.log")):
        try:
            text = log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for url, mls, kept_site in _NOT_ADDED_TWICE.findall(text):
            adapter = get_adapter_for_url(url)
            kept = [o for o in db.listings_with_mls(mls, other_than=-1) if o["site"] == kept_site]
            if adapter and kept:
                db.add_listing_link(kept[0]["id"], adapter.site_name, url)
                added += 1
    db.set_state(LINKS_STATE_KEY, "1")
    logger.info("Remembered %d pages of tracked homes on other sites from the logs", added)
    return added


def _on_start() -> None:
    try:
        links_from_logs()
    except Exception as e:
        logger.warning("Couldn't read other sites' pages from the logs: %s", e)
    refresh()


def refresh_in_background() -> None:
    threading.Thread(target=_on_start, name="saved-pages-refresh", daemon=True).start()
