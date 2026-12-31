"""REST API server — serves listing data to the mobile app.

Run directly:
    python -m listingtracker.api

Or with uvicorn:
    uvicorn listingtracker.api:app --host 0.0.0.0 --port 8000

Endpoints that touch the database are plain `def`, so FastAPI runs them in its thread pool
instead of blocking the event loop that both the HTTP and HTTPS servers share.
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import hashlib
import json
import logging
import os
import sys
import time
from dataclasses import asdict
from typing import Optional
from pathlib import Path

from fastapi import FastAPI, HTTPException, Depends, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, Response

from listingtracker.paths import ensure_directories, LOGS_DIR, MPL_CACHE_DIR
from listingtracker.remote import HTTP_PORT, HTTPS_PORT, api_key

os.environ["MPLCONFIGDIR"] = str(MPL_CACHE_DIR)

logger = logging.getLogger(__name__)

MOBILE_DIR = Path(__file__).parent / "mobile"
# The Android build puts its newest APK and version here (see android/app/build.gradle)
APK_PATH = MOBILE_DIR / "android" / "DurhamListings.apk"
APK_VERSION_PATH = MOBILE_DIR / "android" / "version.json"
APK_MEDIA_TYPE = "application/vnd.android.package-archive"
KEEP_ALIVE_SECONDS = 60  # uvicorn's 5 s default forces a fresh TLS handshake after a short pause

app = FastAPI(title="Durham Listing Tracker", version="1.0.0")
# Images are excluded by the middleware's defaults, so only JSON and the page are compressed
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=5)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["GET", "POST"],
    allow_headers=["X-API-Key", "X-Request-Id", "X-Phone-Network", "Content-Type"],
)


@app.middleware("http")
async def remember_phone_requests(request: Request, call_next):
    """Note each phone request's ID, so a failure the phone reports later can be told apart:
    one that never got here from one this end answered badly (see phonelog)."""
    from listingtracker import phonelog
    rid = request.headers.get("x-request-id")
    if rid or request.headers.get("x-api-key") or request.headers.get("x-phone-network"):
        phonelog.connection(request.client.host if request.client else None,
                            request.headers.get("host"), request.headers.get("x-phone-network"))
    started = time.monotonic()
    status = 500
    try:
        response = await call_next(request)
        status = response.status_code
        return response
    finally:
        if rid:
            phonelog.remember(rid, request.url.path, status, int((time.monotonic() - started) * 1000))

_http_port: int = HTTP_PORT
_remote = None  # listingtracker.remote.RemoteAccess once main() has started HTTPS


async def verify_api_key(request: Request) -> str:
    """Any paired phone: the owner's key, or one shared with someone (accesskeys). Returns the
    key's role, which endpoints that change things check with require()."""
    from listingtracker import accesskeys
    found = accesskeys.identify(request.headers.get("X-API-Key") or "", api_key())
    if not found:
        raise HTTPException(status_code=401, detail="Invalid or missing API key")
    request.state.role, request.state.who, request.state.who_name = found
    return found[0]


def require(role: str):
    """A phone whose key carries at least `role` (viewer < peer < admin)."""
    from listingtracker import accesskeys

    async def check(request: Request) -> str:
        have = await verify_api_key(request)
        if accesskeys.rank(have) < accesskeys.rank(role):
            raise HTTPException(
                status_code=403,
                detail=f"This phone has {accesskeys.ROLE_LABELS[have]} access to these listings, "
                       f"which doesn't include this.")
        return have
    return check


def _compact(d: dict) -> dict:
    """Drop empty fields; the page treats a missing field the same as null."""
    return {k: v for k, v in d.items() if v is not None}


# ---------------------------------------------------------------------------
# Static files: mobile app (no key needed; every API call needs it)
# ---------------------------------------------------------------------------

def _serve_static(path: str, filename: str, cache: str, media_type: str | None = None) -> None:
    def serve(request: Request):
        f = MOBILE_DIR / filename
        try:
            st = f.stat()
        except FileNotFoundError:
            raise HTTPException(status_code=404) from None
        resp = FileResponse(f, stat_result=st, media_type=media_type, headers={"Cache-Control": cache})
        # FileResponse sends an ETag but never answers 304 itself
        if request.headers.get("if-none-match") == resp.headers["etag"]:
            return Response(status_code=304, headers={"ETag": resp.headers["etag"], "Cache-Control": cache})
        return resp

    app.add_api_route(path, serve, methods=["GET"], include_in_schema=False)


# no-cache = revalidate each time (a 304 when unchanged), so updates reach phones at once
for _path, _file, _cache, _media in (
    ("/", "index.html", "no-cache", None),
    ("/sw.js", "sw.js", "no-cache", None),
    ("/manifest.json", "manifest.json", "max-age=86400", "application/manifest+json"),
    ("/icon-192.png", "icon-192.png", "max-age=86400", None),
    ("/icon-512.png", "icon-512.png", "max-age=86400", None),
):
    _serve_static(_path, _file, _cache, _media)


# ---------------------------------------------------------------------------
# API endpoints
# ---------------------------------------------------------------------------

def _private_finances(role: str) -> bool:
    """A Viewer never sees the owner's personal information: their finances, nor figures worked
    out from them (monthly cost, whether it qualifies, budgets, the Value and Offer tabs), which
    would give them away; their notes on listings; or where they live and work (Commute)."""
    return role == "viewer"


@app.get("/api/listings")
def list_listings(role: str = Depends(verify_api_key)):
    """Every active listing in summary form; the page filters, sorts and totals them itself."""
    from listingtracker.db import (
        get_all_listings, get_all_latest_snapshots, get_first_image_urls, get_past_sales,
        get_price_histories,
    )
    from listingtracker.pricehistory import last_purchase, own_sale
    from listingtracker import lastcheck, purchaseprice

    changes_at, changed = lastcheck.load()
    snapshots = get_all_latest_snapshots()
    images = get_first_image_urls()
    sales = get_past_sales()
    list_dates = {lid: list_date for lid, (list_date, _) in get_price_histories().items()}
    pool = purchaseprice.sales_pool()
    listings = get_all_listings(active_only=True)
    guesser = purchaseprice.type_guesser(listings, snapshots)
    cfg, profile = _buyer()
    from listingtracker import discussion, needs, offersboard
    suggested = discussion.suggested_by()  # who else suggested an offer, on each listing
    offer_counts = discussion.offer_counts()  # how many suggested offers, everyone's
    cards = []
    for lst in listings:
        snap = snapshots.get(lst.id)
        rental = lst.deal == "rent"  # a tenant pays the rent: what the owner paid isn't theirs to know
        bought = None if rental else last_purchase(sales.get(lst.id, []), list_dates.get(lst.id))
        est = None if bought or rental else purchaseprice.estimate(purchaseprice.home_for(lst, snap, guesser), pool)
        card = _summary(lst, snap, images.get(lst.id), bought, est,
                        own_sale(sales.get(lst.id, []), list_dates.get(lst.id), snap.status) if snap else None)
        money = _money(snap, cfg, lst.city, rental=lst.deal == "rent")
        if _private_finances(role):
            money = {"pos": money.get("pos")}
        elif snap and snap.list_price:  # what keeps it out of the Offers tab even when it qualifies
            missed = offersboard.misses(snap, profile, lst.deal, snap.list_price, money.get("monthly"))
            if missed:
                card["misses"] = missed
        card.update(_compact(money))
        if suggested.get(lst.id):
            card["offers_by"] = suggested[lst.id]
        if lst.id in offer_counts:  # the count in the card's corner, and for the Offers sort
            card["offers"], card["offer_at"] = offer_counts[lst.id]
        short = needs.shortfalls(snap, profile)
        if short:  # under the profile's size, bedrooms or bathrooms: left out unless asked for
            card["below_needs"] = short
        change = changed.get(lst.id)
        if change:  # what the last check found: {"rank", "label", "changes"}
            card["change"] = {"rank": lastcheck.rank(change), "label": lastcheck.label(change),
                              "changes": change.get("changes") or []}
        cards.append(card)
    buyer = {} if _private_finances(role) else _buyer_summary(cfg, profile)
    return {"listings": cards, "buyer": buyer, "changes_at": changes_at}


def _buyer():
    """The finance settings and buyer profile the desktop is using (the active profile writes
    its finances into the config, so both agree with what the desktop shows)."""
    from listingtracker.config import config_to_finance, load_config
    from listingtracker.profiles import get_active_profile_name, load_profile

    name = get_active_profile_name()
    return config_to_finance(load_config()), (load_profile(name) if name else None)


def _buyer_summary(cfg, profile) -> dict:
    from listingtracker.needs import summary
    return _compact({
        "profile": profile.name if profile else None,
        "needs": summary(profile),
        "can_qualify": cfg.annual_income > 0,  # without an income every home "doesn't qualify"
        "monthly_target": (profile.monthly_allin_target or None) if profile else None,
        "monthly_ceiling": profile.monthly_allin_ceiling if profile else None,
        "price_ceiling": profile.price_ceiling if profile else None,
        # What the buyer looks for: homes to buy, to rent, or both
        "buying": False if profile and not getattr(profile, "pursue_buying", True) else None,
        "renting": True if getattr(profile, "pursue_renting", False) else None,
        # The rent the most a month all-in leaves room for, after utilities and insurance
        "rent_limit": round(profile.rent_limit(), -1) if getattr(profile, "pursue_renting", False)
        and profile.rent_limit() else None,
    })


def _money(snap, cfg, city: str = "", rental: bool = False) -> dict:
    """Whether the buyer qualifies at the asking price (or rent), the monthly all-in cost (with
    the utilities the fee doesn't cover, at the city's averages) and the Value tab's score."""
    from listingtracker.homefigures import figures

    if not snap or not snap.list_price:
        return {}
    return {**figures(snap, cfg, city, rental), "pos": True if snap.power_of_sale else None}


def _affordability(snap, cfg, profile, city: str = "", rental: bool = False) -> dict | None:
    """The phone's version of the desktop's qualification badge and budget figures."""
    from listingtracker.finance import max_qualifying_price
    from listingtracker.search import check_deal_breakers

    if not snap:
        return None
    out = _money(snap, cfg, city, rental)
    if snap.list_price:  # the needs, must-haves and ceilings it misses, as the Offers tab holds it to them
        from listingtracker.offersboard import fit_issues
        out["misses"] = fit_issues(snap, profile, "rent" if rental else "sale", snap.list_price,
                                   out.get("monthly")) or None
    if rental:
        from listingtracker.rentals import RENT_SHARE_OF_INCOME
        if cfg.annual_income > 0:  # the most rent a landlord would likely take the buyer at
            out["max_rent"] = round(cfg.annual_income / 12 * RENT_SHARE_OF_INCOME, -1)
        out.update(_buyer_summary(cfg, profile))
        return _compact(out) or None
    if cfg.annual_income > 0:
        out["max_price"] = round(max_qualifying_price(
            snap.maintenance_fee or 0, snap.taxes_annual or 0, snap.fee_includes or "", cfg), -3)
    if profile:
        out["deal_breakers"] = check_deal_breakers(snap, profile) or None
    out.update(_buyer_summary(cfg, profile))
    return _compact(out) or None


def _summary(lst, snap, image_url, bought, estimate=None, sold=None) -> dict:
    card = {
        "id": lst.id,
        "address": lst.address or "Unknown",
        "unit": lst.unit,
        "city": lst.city,
        "site": lst.site,
        "favorited": lst.favorited,
        "date_added": lst.date_added.isoformat() if lst.date_added else None,
        "image_url": image_url,
        "bought": list(bought) if bought else None,  # [date, price] the seller likely paid
        # [year, price] estimated from similar sales, when no purchase is on record
        "bought_est": [estimate.year, estimate.price] if estimate else None,
        "sold": list(sold) if sold else None,  # [date, price] this listing sold for
        "deal": "rent" if getattr(lst, "deal", "sale") == "rent" else None,  # its price is a monthly rent
    }
    if snap:
        card.update(
            status=snap.status.value,
            price=snap.list_price,
            beds=snap.beds,
            baths=snap.baths,
            sqft=snap.sqft_max or snap.sqft_min,
            type=snap.property_type,
        )
    return _compact(card)


@app.get("/api/listings/{listing_id}")
def get_listing(listing_id: int, role: str = Depends(verify_api_key)):
    from listingtracker.db import get_listing_by_id, get_snapshots_for_listing, get_listing_images, get_peer_stats
    from listingtracker.pricehistory import summarize

    lst = get_listing_by_id(listing_id)
    if not lst:
        raise HTTPException(status_code=404, detail="Listing not found")

    from listingtracker import detailtabs, purchaseprice

    snapshots = get_snapshots_for_listing(listing_id)  # oldest first
    snap = snapshots[-1] if snapshots else None
    prices = summarize(listing_id, snapshots)
    rental = lst.deal == "rent"  # what the tenant pays and gets: no purchase price or sales
    estimate = None if prices.bought or rental else purchaseprice.estimate(
        purchaseprice.home_for(lst, snap, purchaseprice.type_guesser()), purchaseprice.sales_pool())

    peers = {}
    if snap and snap.list_price and snap.beds and lst.deal != "rent":  # sale prices only
        sqft = snap.sqft_max or snap.sqft_min or 0
        peers = get_peer_stats(listing_id, lst.city, snap.beds, snap.list_price, sqft)

    building = _building_sales(lst, snap)
    tabs = _tabs(lst, snap, prices, estimate, building) if snap else None
    listing = asdict(lst)
    if _private_finances(role):
        if tabs:
            tabs = {k: v for k, v in tabs.items()
                    if k not in ("budget_target", "value", "offer", "commute", "rent")}
        listing.pop("user_notes", None)
    return _compact({
        **listing,
        "snapshot": _snap_dict(snap) if snap else None,
        "list_date": prices.list_date,
        "days_on_market": prices.days_on_market,
        "price_history": [[d.isoformat(), p] for d, p in prices.points],
        "next_drop": prices.forecast.to_dict() if prices.forecast and not rental else None,
        "past_sales": None if rental else [list(s) for s in prices.past_sales] or None,
        "bought": list(prices.bought) if prices.bought and not rental else None,
        "rental_facts": ([list(f) for f in detailtabs.rental_facts(snap)] or None) if rental and snap else None,
        "sold": list(prices.sold) if prices.sold else None,
        "bought_estimate": estimate.to_dict() if estimate else None,
        "affordability": None if _private_finances(role) else _affordability(snap, *_buyer(), lst.city,
                                                                              rental=lst.deal == "rent"),
        "building_sales": None if rental else building,
        "images": [img["url"] for img in get_listing_images(listing_id)],
        "links": _links(listing_id),
        "peer_stats": peers,
        "tabs": tabs,
    })


def _links(listing_id: int) -> Optional[list]:
    """The sites the home is on, its tracked page first, when there's more than one."""
    from listingtracker.db import listing_links
    links = listing_links(listing_id)
    return links if len(links) > 1 else None


def _tabs(lst, snap, prices, estimate=None, building=None) -> dict:
    """What the desktop's listing tabs show (see detailtabs), for the phone's tabs. prices: the
    listing's price summary (pricehistory.summarize); estimate: what the seller likely paid, when
    the sale isn't known; building: its building's sales (buildingsales.summary_for)."""
    from listingtracker import comparables, detailtabs, utilitycosts
    from listingtracker.db import get_peer_stats

    dom = prices.days_on_market
    cfg, profile = _buyer()
    utilities = utilitycosts.estimate(snap, lst.city)
    cfg = utilitycosts.cfg_for(cfg, snap, lst.city)
    if lst.deal == "rent":
        return _rental_tabs(lst, snap, dom, cfg, profile, utilities)
    tabs = {
        "highlights": detailtabs.highlights(snap, dom),
        "utilities": detailtabs.utilities(snap),
        "fee_includes": detailtabs.clean_field(snap.fee_includes) if snap.fee_includes else None,
        "utility_costs": utilitycosts.describe(utilities),
        "budget": detailtabs.budget(snap),
        "budget_target": detailtabs.budget_target(
            snap, cfg, profile.monthly_allin_target if profile else 0),
        "commute": bool(profile and (profile.home_point() or profile.work_point())),
    }
    if snap.list_price:
        tabs["value"] = detailtabs.value(snap, cfg)
        sqft = snap.sqft_max or snap.sqft_min or 0
        peers = get_peer_stats(lst.id, city=lst.city or "", beds=snap.beds or 0,
                               list_price=snap.list_price, sqft=sqft)
        try:
            comps = comparables.comparables_for(lst, snap, with_trends=False)
        except Exception as e:  # extra information: never let it break the listing
            logger.warning("Comparables unavailable for %s: %s", lst.url, e)
            comps = None
        setup = detailtabs.offer_setup(
            snap, dom, peers, cfg, building=building, comps=comps, prices=prices,
            estimate=(str(estimate.year), estimate.price) if estimate else None)
        setup["figures"] = detailtabs.offer_figures(
            snap, setup["default_offer"], detailtabs.down_payment_range(setup["default_offer"], cfg)[0],
            cfg, _rates(cfg, profile))
        tabs["offer"] = setup
    return _compact(tabs)


@app.get("/api/offers-board")
def offers_board(_=Depends(require("peer"))):
    """The Offers tab: every suggested offer, for buying and renting, ranked by the value score at
    the offered price; with both looked at, each offer to buy set against renting."""
    from listingtracker.db import get_first_image_urls
    from listingtracker.offersboard import board
    cfg, profile = _buyer()
    return {"categories": [_compact_board(c) for c in board(cfg, profile, get_first_image_urls())]}


def _compact_board(category: dict) -> dict:
    return {**category, "offers": [_compact(h) for h in category["offers"]]}


def _rental_tabs(lst, snap, dom, cfg, profile, utilities) -> dict:
    """A rental's tabs: no offer, mortgage or budget, its own value score and monthly cost."""
    from listingtracker import detailtabs, rentals, utilitycosts
    tabs = {
        "highlights": detailtabs.highlights(snap, dom, rental=True),
        "utilities": detailtabs.utilities(snap, rental=True),
        "included": detailtabs.included_in_rent(snap),
        "utility_costs": utilitycosts.describe(utilities, rental=True),
        "commute": bool(profile and (profile.home_point() or profile.work_point())),
    }
    if snap.list_price:
        tabs["value"] = rentals.value_tab(snap, cfg)
        tabs["rent"] = {"rent": snap.list_price, "utilities": round(rentals.utilities(cfg)),
                        "insurance": rentals.TENANT_INSURANCE,
                        "monthly": round(rentals.monthly_cost(snap.list_price, cfg)),
                        "qualifies": rentals.qualifies(snap.list_price, cfg),
                        "share_pct": round(rentals.RENT_SHARE_OF_INCOME * 100)}
    return _compact(tabs)


@app.get("/api/listings/{listing_id}/offer")
def offer_figures(listing_id: int, offer: float, down: float = 0, rate: Optional[int] = None,
                  _=Depends(require("peer"))):
    """The Offer tab's figures for an offer price and down payment, at each of the buyer's
    mortgage rates, the picked one (by its place in the list) in full."""
    from listingtracker import detailtabs
    from listingtracker.db import get_latest_snapshot, get_listing_by_id
    from listingtracker.utilitycosts import cfg_for

    snap = get_latest_snapshot(listing_id)
    if not snap or not snap.list_price:
        raise HTTPException(status_code=404, detail="No price for this listing")
    offer = max(snap.list_price * 0.5, min(offer, snap.list_price * 1.5))
    cfg, profile = _buyer()
    lst = get_listing_by_id(listing_id)
    cfg = cfg_for(cfg, snap, lst.city if lst else "")
    return detailtabs.offer_figures(snap, offer, down, cfg, _rates(cfg, profile), rate)


def _rates(cfg, profile) -> list[dict]:
    from listingtracker.profiles import rate_options
    return rate_options(profile, cfg.contract_rate, cfg.amortization_years)


def _route(route, current=None) -> Optional[dict]:
    from listingtracker import geo
    if not route:
        return None
    out = {"text": geo.format_route(route), "km": route.distance_km, "min": route.duration_min,
           "estimated": route.estimated}
    if not route.estimated and route.points:
        step = max(1, len(route.points) // 300)  # plenty to draw on a phone
        out["points"] = [[round(lat, 5), round(lon, 5)] for lat, lon in route.points[::step]]
    if current:
        out["vs_now"], out["verdict"] = geo.commute_delta(route, current)
    return out


@app.get("/api/listings/{listing_id}/commute")
def commute(listing_id: int, _=Depends(require("peer"))):
    """How far the listing is from where the buyer works and lives now (the Commute tab)."""
    from listingtracker import geo
    from listingtracker.db import get_listing_by_id

    lst = get_listing_by_id(listing_id)
    if not lst:
        raise HTTPException(status_code=404, detail="Listing not found")
    _, profile = _buyer()
    home = profile.home_point() if profile else None
    work = profile.work_point() if profile else None
    if not (home or work):
        return {"hint": "Add where you live and where you work to your profile on the computer "
                        "(Edit, then Location) to see how far this home is from each."}
    s = geo.commute_summary(lst.address, lst.city, home, work)
    return _compact({
        "home": list(home) if home else None,
        "work": list(work) if work else None,
        "listing": {"label": s.listing.label, "lat": s.listing.lat, "lon": s.listing.lon} if s.listing else None,
        "approximate": s.approximate or None,
        "to_work": _route(s.to_work, s.current),
        "from_home": _route(s.from_home),
        "current": _route(s.current),
    })


@app.get("/api/tiles/{z}/{x}/{y}.png")
def map_tile(z: int, x: int, y: int, _=Depends(verify_api_key)):
    """A map tile for the Commute tab's map, from the computer's tile cache."""
    from listingtracker import geo
    if not (0 <= z <= 19 and 0 <= x < 2 ** z and 0 <= y < 2 ** z):
        raise HTTPException(status_code=404)
    try:
        data = geo.fetch_tile(z, x, y)
    except Exception:
        raise HTTPException(status_code=502, detail="Map tile unavailable") from None
    return Response(content=data, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})


@app.get("/api/site-sign-in")
def site_sign_in(url: str, request: Request, _=Depends(require("admin"))):
    """The computer's saved sign-in for a listing's site (siteaccounts), so that "View on Strata"
    on the phone opens the site already signed in. Empty when the computer isn't signed in there.
    Only the site's own cookies and page storage are sent (never another site's, such as a Google
    account used to sign in to it), and only over the phone's encrypted, pinned connection."""
    from listingtracker import siteaccounts

    if request.url.scheme != "https":
        raise HTTPException(status_code=403, detail="Sign-ins are only sent over HTTPS")
    site = siteaccounts.site_for_url(url)
    if not site or not siteaccounts.is_signed_in(site.key):
        return {}
    state = siteaccounts.load_session(site.key)
    if not state:
        return {}
    state = siteaccounts.keep_only(state, site)
    logger.info("Phone opened %s with the computer's sign-in", site.name)
    return Response(
        content=json.dumps({
            "site": site.name,
            "domains": list(site.domains),
            "cookies": [{k: c.get(k) for k in ("name", "value", "domain", "path", "expires",
                                               "secure", "httpOnly", "sameSite")}
                        for c in state["cookies"]],
            "storage": {o["origin"]: {i["name"]: i["value"] for i in o.get("localStorage") or []}
                        for o in state["origins"] if o.get("localStorage")},
        }),
        media_type="application/json",
        headers={"Cache-Control": "no-store"},
    )


def _building_sales(lst, snap) -> Optional[dict]:
    """What other units in the building sold for (strata.ca), or None if it hasn't been read."""
    from listingtracker import buildingsales
    try:
        return buildingsales.summary_for(lst, snap)
    except Exception as e:  # extra information: never let it break the listing
        logger.warning("Building sales unavailable for %s: %s", lst.url, e)
        return None


_SNAPSHOT_INTERNAL = ("id", "listing_id", "raw_html_path", "parse_errors")


def _snap_dict(snap) -> dict:
    d = asdict(snap)
    for field in _SNAPSHOT_INTERNAL:
        del d[field]
    d["status"] = snap.status.value
    return _compact(d)


@app.post("/api/listings/{listing_id}/favorite")
def toggle_favorite(listing_id: int, _=Depends(require("peer"))):
    from listingtracker.db import toggle_favorite as db_toggle

    return {"listing_id": listing_id, "favorited": db_toggle(listing_id)}


@app.get("/api/listings/{listing_id}/comparables")
def get_comparables(listing_id: int, _=Depends(verify_api_key)):
    from listingtracker.db import get_listing_by_id, get_latest_snapshot
    from listingtracker.comparables import PRICE_TOLERANCE, comparables_for

    lst = get_listing_by_id(listing_id)
    if not lst:
        raise HTTPException(status_code=404, detail="Listing not found")

    fav_snap = get_latest_snapshot(listing_id)
    fav_price = fav_snap.list_price if fav_snap else 0

    # Any listing's, from the listings tracked now (not only a favorite's, stored by the checks)
    result = []
    for c in comparables_for(lst, fav_snap):
        comp_snap = c["snap"]
        gap = comp_snap.list_price - fav_price if fav_price else 0
        result.append(_compact({
            "listing_id": c["listing_id"],
            "cheaper": gap <= 0,
            "address": c["address"],
            "city": c["city"],
            "similarity_score": c["similarity_score"],
            "current_price": comp_snap.list_price,
            "price_gap": gap,
            "in_range": gap <= PRICE_TOLERANCE,
            "beds": comp_snap.beds,
            "baths": comp_snap.baths,
            "sqft": comp_snap.sqft_max or comp_snap.sqft_min,
            "trend_pct_month": c.get("price_trend_pct_per_month"),
            "predicted_target_date": c.get("predicted_target_date"),
        }))

    # Cheaper ones that are at least as big first: they're better value outright
    result.sort(key=lambda c: (not c.get("cheaper"), -c["similarity_score"]))
    return {"comparables": result, "favorite_price": fav_price, "tolerance": PRICE_TOLERANCE}


@app.post("/api/client-errors")
async def client_errors(request: Request, _=Depends(verify_api_key)):
    """Problems the phone ran into while it couldn't reach the computer (see phonelog)."""
    from listingtracker import phonelog
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Expected JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected an object")
    errors = body.get("errors")
    kept = await asyncio.to_thread(phonelog.record, errors if isinstance(errors, list) else [],
                                   str(body.get("agent") or ""))
    return {"received": kept}


@app.post("/api/scan-comparables")
def scan_comparables(listing_id: Optional[int] = None, _=Depends(require("peer"))):
    """Rescan comparables: for the listing being looked at (whose building's newest sales, and its
    comparables' buildings', are then looked up in the background), or for all favorites."""
    from listingtracker.db import get_favorited_listings, get_listing_by_id
    from listingtracker.comparables import scan_comparables as scan

    if listing_id is not None:
        lst = get_listing_by_id(listing_id)
        if not lst:
            raise HTTPException(status_code=404, detail="Listing not found")
        if not lst.favorited:
            return {"message": "Only favorited listings have comparables", "count": 0}
        total, _ = scan([lst])
        from listingtracker import buildingsales
        buildingsales.catch_up_soon([listing_id])
        return {"message": f"Found {total} comparables", "count": total}

    favorites = get_favorited_listings()
    if not favorites:
        return {"message": "No favorites to scan", "count": 0}
    total, _ = scan(favorites)
    return {"message": f"Found {total} comparables across {len(favorites)} favorites", "count": total}


# ---------------------------------------------------------------------------
# The desktop's long jobs: Recheck All and Auto-Search
# ---------------------------------------------------------------------------

@app.get("/api/operations")
def operations_status(_=Depends(verify_api_key)):
    """What the computer is doing: the running job and its progress, and how the last one ended."""
    from listingtracker.operations import operations
    return operations.status()


@app.post("/api/operations/{job}")
def start_operation(job: str, _=Depends(require("peer"))):
    """Start "recheck" or "search", or "cancel" the running one. The desktop window runs it,
    so this needs the desktop app open; `--api` alone can't."""
    from listingtracker.operations import JOBS, operations
    if job not in (*JOBS, "cancel"):
        raise HTTPException(status_code=404, detail="Unknown job")
    if not operations.available:
        raise HTTPException(status_code=503, detail="The desktop app isn't open on the computer")
    operations.request(job)
    return operations.status()


# ---------------------------------------------------------------------------
# Buyer profiles
# ---------------------------------------------------------------------------

PROFILE_SWITCH_WAIT = 5.0  # seconds to wait for the desktop window to apply a switch


@app.get("/api/profiles")
def get_profiles(_=Depends(require("peer"))):
    from listingtracker.profiles import get_active_profile_name, list_profiles
    return {"profiles": list_profiles(), "active": get_active_profile_name()}


@app.post("/api/profiles/active")
def set_profile(name: str = "", _=Depends(require("admin"))):
    """Switch the buyer profile ("" for none). The desktop window does it when it's open, as if
    picked in its profile menu, so the two never disagree; otherwise it's applied here."""
    import time
    from listingtracker.config import load_config, save_config
    from listingtracker.operations import operations
    from listingtracker.profiles import get_active_profile_name, list_profiles, load_profile, set_active_profile_name

    if name and name not in list_profiles():
        raise HTTPException(status_code=404, detail="No such profile")
    if operations.available:
        operations.request_profile(name)
        deadline = time.monotonic() + PROFILE_SWITCH_WAIT
        while get_active_profile_name() != name and time.monotonic() < deadline:
            time.sleep(0.1)
    else:
        set_active_profile_name(name)
        profile = load_profile(name) if name else None
        if profile:
            config = load_config()
            config.update(profile.to_finance_dict())
            save_config(config)
    return get_profiles()


# ---------------------------------------------------------------------------
# Comments and suggested offers (discussion): everyone reads, Peers and Admins write
# ---------------------------------------------------------------------------

def _who(request: Request) -> tuple[str, str, str]:
    return request.state.role, request.state.who, request.state.who_name


def _listing_or_404(listing_id: int):
    from listingtracker.db import get_listing_by_id
    lst = get_listing_by_id(listing_id)
    if not lst:
        raise HTTPException(status_code=404, detail="Listing not found")
    return lst


async def _json_body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Expected JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected an object")
    return body


def _comments_view(listing_id: int, request: Request) -> dict:
    from listingtracker import accesskeys, discussion
    role, who, _ = _who(request)
    out = []
    for c in discussion.comments(listing_id):
        mine = c["author_id"] == who
        out.append({"id": c["id"], "author": c["author"], "text": c["text"], "created": c["created"],
                    "mine": mine, "can_delete": mine or role == "admin"})
    return {"comments": out, "can_write": accesskeys.rank(role) >= accesskeys.rank("peer")}


@app.get("/api/listings/{listing_id}/comments")
def get_comments(listing_id: int, request: Request, _=Depends(verify_api_key)):
    _listing_or_404(listing_id)
    return _comments_view(listing_id, request)


@app.post("/api/listings/{listing_id}/comments")
async def add_comment(listing_id: int, request: Request, _=Depends(require("peer"))):
    from listingtracker import discussion
    _listing_or_404(listing_id)
    body = await _json_body(request)
    text = body.get("text")
    if not isinstance(text, str) or not text.strip():
        raise HTTPException(status_code=400, detail="Write something first")
    _, who, name = _who(request)
    discussion.add_comment(listing_id, who, name, text)
    return _comments_view(listing_id, request)


@app.delete("/api/comments/{comment_id}")
def delete_comment(comment_id: int, request: Request, _=Depends(require("peer"))):
    """A person deletes their own comment; an Admin deletes anyone's."""
    from listingtracker import discussion
    comment = discussion.get_comment(comment_id)
    if not comment:
        raise HTTPException(status_code=404, detail="Comment not found")
    role, who, _ = _who(request)
    if comment["author_id"] != who and role != "admin":
        raise HTTPException(status_code=403, detail="Only its writer or an Admin can delete it")
    discussion.delete_comment(comment_id)
    return _comments_view(comment["listing_id"], request)


def _offers_view(listing_id: int, request: Request) -> dict:
    from listingtracker import discussion
    role, who, _ = _who(request)
    official, others = discussion.offers(listing_id)
    for r in others:
        r["mine"] = r.pop("author_id") == who
    if official:
        official.pop("author_id")
    return {"official": official, "suggestions": others,
            "can_set_official": role == "admin",
            "can_suggest": role == "peer"}


@app.get("/api/listings/{listing_id}/offers")
def get_offers(listing_id: int, request: Request, _=Depends(verify_api_key)):
    _listing_or_404(listing_id)
    return _offers_view(listing_id, request)


@app.get("/api/listings/{listing_id}/offers/details")
def offer_suggestion_details(listing_id: int, price: float, down: Optional[float] = None,
                             _=Depends(require("peer"))):
    """What a suggested offer comes to with the buyer's finances (down payment, mortgage, monthly
    cost, closing), for opening it. Like the Offer tab, not for Viewers."""
    from listingtracker import detailtabs
    from listingtracker.db import get_latest_snapshot, get_listing_by_id
    from listingtracker.utilitycosts import cfg_for

    snap = get_latest_snapshot(listing_id)
    if not snap or not snap.list_price:
        raise HTTPException(status_code=404, detail="No price for this listing")
    if not 1_000 <= price <= 100_000_000:
        raise HTTPException(status_code=400, detail="The offer is out of range")
    cfg, profile = _buyer()
    lst = get_listing_by_id(listing_id)
    cfg = cfg_for(cfg, snap, lst.city if lst else "")
    return detailtabs.suggestion_details(snap, price, down if down and down > 0 else None, cfg,
                                         _rates(cfg, profile))


async def _set_offer(listing_id: int, request: Request, author_id: str) -> dict:
    from listingtracker import discussion
    if _listing_or_404(listing_id).deal == "rent":
        raise HTTPException(status_code=400, detail="A rental takes no offers: its rent is what it is")
    body = await _json_body(request)
    note = body.get("note") or ""
    if not isinstance(note, str):
        raise HTTPException(status_code=400, detail="The note should be text")
    try:
        discussion.set_offer(listing_id, author_id, _who(request)[2], body.get("price"), note,
                             body.get("down"))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return _offers_view(listing_id, request)


@app.put("/api/listings/{listing_id}/offers/official")
async def set_official_offer(listing_id: int, request: Request, _=Depends(require("admin"))):
    """The suggested offer for the listing: set or changed by any Admin."""
    from listingtracker.discussion import OFFICIAL
    return await _set_offer(listing_id, request, OFFICIAL)


@app.delete("/api/listings/{listing_id}/offers/official")
def remove_official_offer(listing_id: int, request: Request, _=Depends(require("admin"))):
    from listingtracker import discussion
    _listing_or_404(listing_id)
    discussion.remove_offer(listing_id, discussion.OFFICIAL)
    return _offers_view(listing_id, request)


@app.put("/api/listings/{listing_id}/offers/mine")
async def set_my_offer(listing_id: int, request: Request, _=Depends(require("peer"))):
    """A Peer's own suggestion, shown against the Admin's."""
    return await _set_offer(listing_id, request, _who(request)[1])


@app.delete("/api/listings/{listing_id}/offers/mine")
def remove_my_offer(listing_id: int, request: Request, _=Depends(require("peer"))):
    from listingtracker import discussion
    _listing_or_404(listing_id)
    discussion.remove_offer(listing_id, _who(request)[1])
    return _offers_view(listing_id, request)


# The buyer profile's finances and needs, as the phone shows and edits them: (field, type, min, max)
PROFILE_FIELDS = (
    ("annual_income", float, 0, 10_000_000),
    ("down_payment_available", float, 0, 10_000_000),
    ("monthly_debt_obligations", float, 0, 100_000),
    ("contract_rate", float, 0.001, 0.2),
    ("amortization_years", int, 5, 30),
    ("first_time_buyer", bool, None, None),
    ("main_rate_online", bool, None, None),
    ("price_ceiling", float, 0, 10_000_000),
    ("pursue_buying", bool, None, None),
    ("pursue_renting", bool, None, None),
    ("compare_years", int, 1, 30),
    ("trends_online", bool, None, None),
    ("home_growth_pct", float, -10, 15),
    ("invest_return_pct", float, 0, 15),
    ("rent_growth_pct", float, 0, 15),
    ("fee_growth_pct", float, 0, 15),
    ("cost_growth_pct", float, 0, 15),
    ("selling_cost_pct", float, 0, 15),
    ("monthly_allin_ceiling", float, 0, 50_000),
    ("monthly_allin_target", float, 0, 50_000),
    ("min_beds", int, 0, 10),
    ("min_baths", int, 0, 10),
    ("min_sqft", int, 0, 50_000),
    ("parking_required", bool, None, None),
    ("outdoor_space_required", bool, None, None),
    ("laundry_insuite", bool, None, None),
)


def _profile_view(profile, role: str) -> dict:
    if not profile:
        return {"profile": None, "editable": role == "admin"}
    from listingtracker.mortgagerates import describe
    from listingtracker.profiles import main_rate, rate_options
    rate, found = main_rate(profile)
    return {"profile": profile.name, "editable": role == "admin",
            "fields": {name: getattr(profile, name) for name, *_ in PROFILE_FIELDS},
            "rates": rate_options(profile, rate, profile.amortization_years),
            # The main rate's source when it follows the best rate found online
            "rate_found": describe(found) or None,
            # Home value growth and rent increases from the trends found online, in percent a year
            "trends_found": _trends_found()}


def _trends_found() -> Optional[dict]:
    from listingtracker import markettrends
    typical = markettrends.typical()
    return {"home_growth_pct": round(typical[0] * 100, 1), "rent_growth_pct": round(typical[1] * 100, 1)}         if typical else None


def _rates_from(value) -> list[dict]:
    """The phone's list of mortgage rates, checked; exactly one of them is the main one."""
    from listingtracker.profiles import MAX_RATES, RATE_AMORTIZATIONS, RATE_KINDS, RATE_TERMS
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_RATES:
        raise HTTPException(status_code=400, detail=f"Give from 1 to {MAX_RATES} mortgage rates")
    rates = []
    for r in value:
        if not isinstance(r, dict):
            raise HTTPException(status_code=400, detail="Each mortgage rate should be an object")
        rate, term, amort = r.get("rate"), r.get("term"), r.get("amortization")
        if (r.get("kind") not in RATE_KINDS or isinstance(term, bool) or term not in RATE_TERMS
                or isinstance(amort, bool) or amort not in RATE_AMORTIZATIONS
                or isinstance(rate, bool) or not isinstance(rate, (int, float))
                or not 0.001 <= rate <= 0.2):
            raise HTTPException(status_code=400, detail="A mortgage rate is out of range")
        rates.append({"kind": r["kind"], "term": int(term), "rate": float(rate),
                      "amortization": int(amort), "main": r.get("main") is True})
    if sum(r["main"] for r in rates) != 1:
        raise HTTPException(status_code=400, detail="Choose one main mortgage rate")
    return rates


@app.get("/api/profile")
def get_buyer_profile(role: str = Depends(require("peer"))):
    """The active buyer profile's finances and needs. Peers may look; only an Admin may change
    them, and a Viewer never sees them."""
    return _profile_view(_buyer()[1], role)


@app.post("/api/profile")
async def update_buyer_profile(request: Request, role: str = Depends(require("admin"))):
    """Change the active profile's finances and needs. The desktop window applies the change as
    it does its own profile editor's, so both agree on every listing's figures."""
    from listingtracker.config import load_config, save_config
    from listingtracker.operations import operations
    from listingtracker.profiles import save_profile

    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="Expected JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Expected an object")
    profile = _buyer()[1]
    if not profile:
        raise HTTPException(status_code=409, detail="Choose a buyer profile on the computer first")
    for name, kind, low, high in PROFILE_FIELDS:
        if name not in body:
            continue
        value = body[name]
        if kind is bool:
            if not isinstance(value, bool):
                raise HTTPException(status_code=400, detail=f"{name} should be true or false")
        else:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise HTTPException(status_code=400, detail=f"{name} should be a number")
            value = kind(value)
            if not low <= value <= high:
                raise HTTPException(status_code=400, detail=f"{name} should be from {low} to {high}")
        setattr(profile, name, value)
    if not profile.pursue_buying and not profile.pursue_renting:
        raise HTTPException(status_code=400, detail="Look for homes to buy, to rent, or both")
    if "rates" in body:
        # The main rate is the one every listing's monthly cost and qualifying use
        profile.mortgage_rates = _rates_from(body["rates"])
        main = next(r for r in profile.mortgage_rates if r["main"])
        profile.contract_rate, profile.amortization_years = main["rate"], main["amortization"]
    save_profile(profile)
    if operations.available:
        operations.request_profile_reload()
    else:
        config = load_config()
        config.update(profile.to_finance_dict())
        save_config(config)
    logger.info("Phone changed buyer profile %s", profile.name)
    return _profile_view(profile, role)


@app.get("/api/qualify-suggestions")
def qualify_suggestions(deal: str = "sale", city: list[str] = Query(default=[]), favorites: bool = False,
                        role: str = Depends(require("peer"))):
    """When nothing in view qualifies: the smallest changes to the profile that would let homes
    in, with how many each lets in (qualifyhelp). An Admin's phone can save one with a tap."""
    from listingtracker import qualifyhelp
    from listingtracker.db import get_all_latest_snapshots, get_all_listings

    if deal not in ("sale", "rent"):
        raise HTTPException(status_code=400, detail="deal should be sale or rent")
    cfg, profile = _buyer()
    return qualifyhelp.for_listings(get_all_listings(active_only=True), get_all_latest_snapshots(), cfg, profile,
                                    deal, city, favorites, can_apply=role == "admin")


# ---------------------------------------------------------------------------
# Phone app updates
# ---------------------------------------------------------------------------

@functools.lru_cache(maxsize=1)
def _apk_info(modified_ns: int, size: int) -> dict:
    """Version, size and SHA-256 of the APK on disk; hashed again only when the file changes."""
    info = json.loads(APK_VERSION_PATH.read_text(encoding="utf-8"))
    digest = hashlib.sha256()
    with open(APK_PATH, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return {"version_code": int(info["version_code"]), "version_name": info["version_name"],
            "size": size, "sha256": digest.hexdigest()}


def _android_release() -> dict:
    try:
        st = APK_PATH.stat()
        return _apk_info(st.st_mtime_ns, st.st_size)
    except (OSError, ValueError, KeyError):
        raise HTTPException(status_code=404, detail="No phone app update on this computer") from None


@app.get("/api/app/android")
def android_release(_=Depends(verify_api_key)):
    """The phone app build this computer can install, for the app to compare with its own."""
    return _android_release()


@app.get("/api/app/android/apk")
def android_apk(_=Depends(verify_api_key)):
    _android_release()  # 404 unless a complete release is here
    # An APK is already compressed; "identity" also keeps the gzip middleware off it
    return FileResponse(APK_PATH, media_type=APK_MEDIA_TYPE, filename="DurhamListings.apk",
                        headers={"Content-Encoding": "identity", "Cache-Control": "no-store"})


@app.get("/api/key-check")
def key_check(request: Request, role: str = Depends(verify_api_key)):
    """Confirms the key, tells a paired device where the server can currently be reached, and
    what its key may do (the page hides what it can't), what to call these listings, and whose
    they are (the welcome a shared phone gets)."""
    from listingtracker import accesskeys
    return {"ok": True, "urls": _remote.urls() if _remote else [], "role": role,
            "name": accesskeys.label(), "owner": accesskeys.owner_name(),
            "shared": getattr(request.state, "who", accesskeys.OWNER_ID) != accesskeys.OWNER_ID}


@app.get("/api/pair-info")
def pair_info(request: Request):
    """Pairing data for the desktop app's QR code. It includes the API key, so it only answers
    requests made from this computer."""
    if not request.client or request.client.host not in ("127.0.0.1", "::1"):
        raise HTTPException(status_code=403, detail="Pairing data is only available on this computer")
    from listingtracker import accesskeys
    from listingtracker.remote import lan_ip
    info = {"url": f"http://{lan_ip()}:{_http_port}", "key": api_key(), "role": "admin",
            "name": accesskeys.label()}
    if _remote:
        info.update(
            urls=_remote.urls(),
            fp=_remote.fingerprint,
            remote={"status": _remote.status, "message": _remote.message},
        )
    return info


# ---------------------------------------------------------------------------
# Sharing from an Admin's phone: who the listings are shared with, and new invites, as the
# desktop's Share window does it. The invite goes out by email from the computer's account, or
# from the phone's own email app (the phone gets the email's words and QR code picture).
# ---------------------------------------------------------------------------

def _secure_pair_data() -> dict:
    return {"urls": _remote.urls() if _remote else [], "fp": _remote.fingerprint if _remote else ""}


def _sharing_view(request: Request) -> dict:
    from listingtracker import accesskeys, addressmail
    me = _who(request)[1]
    pair = _secure_pair_data()
    return {
        "shares": [{"id": s.id, "name": s.name, "role": s.role, "email": s.email,
                    "last_used": s.last_used, "me": s.id == me} for s in accesskeys.shares()],
        "invites": [{"id": i.id, "name": i.name, "role": i.role, "email": i.email,
                     "expires": i.expires} for i in accesskeys.invites()],
        "roles": [{"role": r, "label": accesskeys.ROLE_LABELS[r], "help": accesskeys.ROLE_HELP[r]}
                  for r in accesskeys.ROLES],
        "can_email": addressmail.configured(),
        "secure": bool(pair["urls"] and pair["fp"]),
    }


@app.get("/api/sharing")
def get_sharing(request: Request, _=Depends(require("admin"))):
    return _sharing_view(request)


@app.post("/api/sharing/invites")
async def create_sharing_invite(request: Request, _=Depends(require("admin"))):
    """A new invite: emailed from the computer ("via": "computer"), or handed to this phone to
    send from its own email app ("via": "phone")."""
    from starlette.concurrency import run_in_threadpool
    from listingtracker import accesskeys, addressmail, invitemail
    body = await _json_body(request)
    name, email, role, via = (body.get(k) for k in ("name", "email", "role", "via"))
    if (not isinstance(name, str) or not 0 < len(name.strip()) <= 40 or not isinstance(email, str)
            or len(email) > 320 or role not in accesskeys.ROLES or via not in ("computer", "phone")):
        raise HTTPException(status_code=400, detail="Enter their name, email and level of access")
    if not accesskeys.valid_email(accesskeys.normal_email(email)):
        raise HTTPException(status_code=400, detail="That isn't an email address")
    make = invitemail.send_invite if via == "computer" else invitemail.invite_for_phone
    try:
        made = await run_in_threadpool(make, name.strip(), role, email, _secure_pair_data())
    except addressmail.MailError as e:
        raise HTTPException(status_code=503, detail=str(e)) from None
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    logger.info("A phone made a %s invite, sent from the %s", role, via)
    out = _sharing_view(request)
    if via == "phone":
        out["email"] = made
    return out


@app.delete("/api/sharing/invites/{invite_id}")
def cancel_sharing_invite(invite_id: str, request: Request, _=Depends(require("admin"))):
    from listingtracker import accesskeys
    accesskeys.cancel_invite(invite_id)
    return _sharing_view(request)


@app.delete("/api/sharing/shares/{share_id}")
def remove_sharing(share_id: str, request: Request, _=Depends(require("admin"))):
    """Stops a shared phone's access. Not this phone's own: that would lock it out mid-tap."""
    from listingtracker import accesskeys
    if share_id == _who(request)[1]:
        raise HTTPException(status_code=409, detail="This phone can't remove its own access")
    if not accesskeys.remove(share_id):
        raise HTTPException(status_code=404, detail="Already removed")
    logger.info("A phone removed a shared phone's access")
    return _sharing_view(request)


# ---------------------------------------------------------------------------
# Emailed invites (accesskeys, invitemail). No key: the phone has none yet. The invite code
# alone isn't enough either: the phone must give the address the invite was sent to, then the
# code emailed there. Only over HTTPS, since the answer is the phone's new key.
# ---------------------------------------------------------------------------

def _invite_fields(request: Request, body: dict, *names: str) -> list[str]:
    if request.url.scheme != "https":
        raise HTTPException(status_code=403, detail="Invites are only accepted over a secure connection")
    values = [body.get(n) for n in names]
    if not all(isinstance(v, str) and 0 < len(v) <= 320 for v in values):
        raise HTTPException(status_code=400, detail="Something is missing from the request")
    return values


@app.post("/api/invite/start")
async def invite_start(request: Request):
    """Emails a code to the invite's address, once the phone gives that address."""
    from starlette.concurrency import run_in_threadpool
    from listingtracker import accesskeys, addressmail, invitemail
    token, email = _invite_fields(request, await _json_body(request), "invite", "email")
    try:
        await run_in_threadpool(accesskeys.start_invite, token, email, invitemail.send_code)
    except accesskeys.InviteError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    except addressmail.MailError as e:
        logger.warning("Couldn't email an invite code: %s", e)
        raise HTTPException(status_code=503, detail=(
            f"{accesskeys.owner_name()}'s computer couldn't send the email just now. Try again "
            "in a few minutes.")) from None
    return {"sent": True}


@app.post("/api/invite/finish")
async def invite_finish(request: Request):
    """The emailed code: answers with this phone's own key, made now, once."""
    from listingtracker import accesskeys
    token, code = _invite_fields(request, await _json_body(request), "invite", "code")
    try:
        share, key = accesskeys.finish_invite(token, code)
    except accesskeys.InviteError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None
    logger.info("An emailed invite was accepted (%s access)", share.role)
    return {"key": key, "role": share.role, "name": accesskeys.label()}


def setup_logging() -> None:
    from datetime import date
    log_file = LOGS_DIR / f"api-{date.today().isoformat()}.log"
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=[
            logging.FileHandler(log_file, encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


class PhoneServer:
    """The phone app's server: plain HTTP for the home network and pairing, and HTTPS with the
    pinned certificate for everywhere else, offered through the router when UPnP allows.
    The desktop app runs one on a background thread; `--api` runs one on its own."""

    def __init__(self, host: str = "0.0.0.0", port: int = HTTP_PORT, https_port: int = HTTPS_PORT,
                 use_upnp: bool = True, access_log: bool = True):
        import uvicorn
        from listingtracker.remote import CERT_PATH, KEY_PATH, RemoteAccess, ensure_certificate

        global _http_port, _remote
        _http_port = port
        _remote = self.remote = RemoteAccess(https_port, ensure_certificate(), use_upnp=use_upnp)
        # proxy_headers off: the loopback check in pair_info must see the real peer address.
        # log_config None: uvicorn logs through the app's own logging, and never touches a
        # console the packaged app doesn't have.
        common = dict(host=host, log_config=None, access_log=access_log, proxy_headers=False,
                      timeout_keep_alive=KEEP_ALIVE_SECONDS, timeout_graceful_shutdown=3)
        self._servers = [
            uvicorn.Server(uvicorn.Config(app, port=port, **common)),
            uvicorn.Server(uvicorn.Config(app, port=https_port, **common,
                                          ssl_certfile=str(CERT_PATH), ssl_keyfile=str(KEY_PATH))),
        ]
        self._thread = None
        logger.info("Phone server on %s:%d (HTTPS on %d)", host, port, https_port)

    def _bind(self) -> list:
        """Both listening sockets, or OSError with neither held. Binding here, rather than letting
        uvicorn do it, means a taken port can't leave the other one bound by a dead server."""
        import socket
        sockets = []
        try:
            for server in self._servers:
                sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                sockets.append(sock)
                sock.bind((server.config.host, server.config.port))
        except OSError:
            for sock in sockets:
                sock.close()
            raise
        return sockets

    def run(self) -> None:
        """Serve until stopped; the router's port forward is removed on the way out."""
        sockets = self._bind()

        async def serve() -> None:
            await asyncio.gather(*(server.serve(sockets=[sock])
                                   for server, sock in zip(self._servers, sockets)))

        self.remote.start()
        try:
            asyncio.run(serve())
        finally:
            self.remote.stop()
            for sock in sockets:
                sock.close()

    def start(self) -> None:
        import threading
        self._thread = threading.Thread(target=self._run_logged, name="phone-server", daemon=True)
        self._thread.start()

    def _run_logged(self) -> None:
        try:
            self.run()
        except OSError as e:
            logger.warning("Phone server not started: a port it needs is in use, "
                           "probably by another copy that is already serving phones (%s)", e)
        except BaseException:  # never let the server take the desktop app down with it
            logger.exception("Phone server stopped")

    def stop(self, timeout: float = 5) -> None:
        for server in self._servers:
            server.should_exit = True
        if self._thread:
            self._thread.join(timeout)


def main() -> None:
    parser = argparse.ArgumentParser(description="Durham Listing Tracker API server")
    parser.add_argument("--host", default="0.0.0.0", help="Bind address (default 0.0.0.0)")
    parser.add_argument("--port", type=int, default=HTTP_PORT, help=f"Port (default {HTTP_PORT})")
    parser.add_argument("--https-port", type=int, default=HTTPS_PORT,
                        help=f"Encrypted port for paired devices (default {HTTPS_PORT})")
    parser.add_argument("--no-upnp", action="store_true",
                        help="Do not ask the router to forward the HTTPS port")
    args = parser.parse_args()

    ensure_directories()
    setup_logging()

    from listingtracker.db import init_db
    from listingtracker.savedpages import refresh_in_background
    init_db()
    refresh_in_background()
    from listingtracker.siteaccounts import renew_in_background
    renew_in_background()  # site sign-ins kept from running out
    PhoneServer(args.host, args.port, args.https_port, use_upnp=not args.no_upnp).run()


if __name__ == "__main__":
    main()
