"""What the listing tabs show, worked out once for the desktop's detail pane and the phone.

Each function returns plain data (labels and values, numbers): the desktop lays it out in Qt
widgets, the API sends it to the phone page.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from datetime import date
from typing import Optional

from listingtracker.finance import (
    FinanceConfig, _calc_dp_scenario, balance_after, closing_costs, down_payment_for_budget,
    down_payment_required, fee_per_sqft, max_qualifying_price,
    max_down_payment, monthly_carrying_cost, price_per_sqft, price_target_for_budget,
)
from listingtracker.models import Snapshot
from listingtracker.valuescore import compute_value_metrics

INCLUDED, NOT_INCLUDED = "Included", "Not Included"


# --- Cleaning scraped fields ---

def clean_field(raw: str) -> str:
    """Strip JSON/structured junk from scraped fields into human-readable text."""
    if not raw or raw == "—":
        return raw

    unescaped = raw.replace('\\"', '"').replace("\\'", "'")

    for attempt in (raw, unescaped, f"[{unescaped}]"):
        try:
            data = json.loads(attempt)
            names = []
            items = data if isinstance(data, list) else [data]
            for item in items:
                if isinstance(item, dict):
                    n = item.get("name", "")
                    if n and isinstance(n, str):
                        n = re.sub(r'^Maintenance fee includes\s+', '', n, flags=re.IGNORECASE)
                        names.append(n)
                elif isinstance(item, str):
                    names.append(item)
            if names:
                return ", ".join(names)
        except (json.JSONDecodeError, TypeError):
            continue

    names = re.findall(r'"name"\s*:\s*"([^"]+)"', unescaped)
    if names:
        cleaned = []
        for n in names:
            n = re.sub(r'^Maintenance fee includes\s+', '', n, flags=re.IGNORECASE)
            cleaned.append(n)
        leading = re.match(r'^([A-Za-z][A-Za-z /&]+?)(?=[",{}\[\]\\])', unescaped)
        if leading:
            cleaned.insert(0, leading.group(1).strip())
        return ", ".join(cleaned)

    spaces_match = re.search(r'[Ss]paces["\s:]+(\d+)', unescaped)
    if spaces_match:
        n = spaces_match.group(1)
        kind_match = re.search(r'(?:UNDERGROUND|SURFACE|INDOOR|OUTDOOR|GARAGE)', unescaped, re.IGNORECASE)
        kind = kind_match.group(0).title() if kind_match else ""
        return f"{n} {kind}".strip() if kind else f"{n} space{'s' if int(n) != 1 else ''}"

    enums = re.findall(r'\b([A-Z]+(?:_[A-Z]+)+)\b', unescaped)
    if enums:
        readable = [e.replace('_', ' ').title() for e in enums]
        return ", ".join(readable)

    if re.match(r'^[\s",{}\[\]]+', unescaped) and re.search(r'"(?:url|logo|@type)"', unescaped):
        return "—"

    if any(c in raw for c in ('{', '":', '\\', '@type')):
        clean = re.sub(r'[{}\[\]"\\]', ' ', unescaped)
        clean = re.sub(r'@type\s*:\s*\S+', '', clean)
        clean = re.sub(r'https?://\S+', '', clean)
        clean = re.sub(r'\b(value|name|type|propertyListingState|soldDate|possession|url|logo)\s*:', '', clean)
        clean = re.sub(r'\b(true|false|null)\b', '', clean)
        clean = re.sub(r'[,;]+', ', ', clean)
        clean = re.sub(r'\s+', ' ', clean).strip(' ,')
        if clean and len(clean) > 2:
            return clean
        return "—"

    return raw


def sanitize_exposure(raw: Optional[str]) -> str:
    if not raw or raw == "—":
        return "—"
    cleaned = re.sub(r'(?:normal|flex-direction|style|display|none|inherit|column|row)[;:\s]*', '', raw,
                     flags=re.IGNORECASE)
    cleaned = re.sub(r'[{};]', '', cleaned).strip()
    if not cleaned:
        return "—"
    valid = re.findall(r'\b(North|South|East|West|N|S|E|W|NE|NW|SE|SW)\b', cleaned, re.IGNORECASE)
    if valid:
        return ", ".join(v.upper() if len(v) <= 2 else v.title() for v in valid)  # "NW", "West"
    return cleaned[:30]


# --- Highlights, Utilities, Budget, Value ---

def highlights(snap: Snapshot, days_on_market: Optional[int], rental: bool = False) -> list[tuple[str, str]]:
    if rental:
        return rental_highlights(snap, days_on_market)
    return [
        ("Balcony", clean_field(snap.outdoor_space) if snap.outdoor_space else "—"),
        ("Exposure", sanitize_exposure(snap.exposure)),
        ("Locker", clean_field(snap.locker) if snap.locker else "—"),
        ("Rent Controlled", snap.rent_controlled or "—"),
        ("Possession Date", snap.possession_date or "—"),
        ("Days on Market", f"{days_on_market} days" if days_on_market else "—"),
        ("Year Built", str(snap.year_built) if snap.year_built else "—"),
        ("Building Age", f"{date.today().year - snap.year_built} years" if snap.year_built else "—"),
    ]


def rental_highlights(snap: Snapshot, days_on_market: Optional[int]) -> list[tuple[str, str]]:
    """What a tenant needs to know: when it's free, the lease, what comes with it."""
    return [
        ("Available", snap.possession_date or "—"),
        ("Lease", snap.lease_term or "—"),
        ("Furnished", snap.furnished or "—"),
        ("Part Rented", snap.portion or "—"),
        ("Pets", snap.pets or "—"),
        ("Rent Controlled", snap.rent_controlled or "—"),
        ("Balcony", clean_field(snap.outdoor_space) if snap.outdoor_space else "—"),
        ("Exposure", sanitize_exposure(snap.exposure)),
        ("Locker", clean_field(snap.locker) if snap.locker else "—"),
        ("Days on Market", f"{days_on_market} days" if days_on_market else "—"),
    ]


def rental_facts(snap: Snapshot) -> list[tuple[str, str]]:
    """A rental's terms in a line each, for the top of its page: only what the listing says."""
    included = included_in_rent(snap)
    return [(label, value) for label, value in (
        ("Available", snap.possession_date), ("Lease", snap.lease_term), ("Furnished", snap.furnished),
        ("Part rented", snap.portion if snap.portion and snap.portion != "Entire Property" else None),
        ("Parking", clean_field(snap.parking) if snap.parking else None),
        ("Laundry", {"Yes": "In suite", "No": "Not in suite"}.get(snap.ensuite_laundry or "")),
        ("Rent includes", included), ("Pets", snap.pets)) if value]


def included_in_rent(snap: Snapshot) -> Optional[str]:
    """What the rent covers, as the listing says ("Heat, Water, Parking"); "No utilities" when it
    says none; None when it doesn't say."""
    text = clean_field(snap.fee_includes) if snap.fee_includes else ""
    if not text:
        return None
    return "No utilities" if text.strip().lower() == "none" else text


def utilities(snap: Snapshot, rental: bool = False) -> list[tuple[str, str]]:
    """What the maintenance fee (a rental: the rent) covers; "Included" / "Not Included" for each
    utility, or "—" when the listing doesn't say what the fee covers."""
    inc = (snap.fee_includes or "").lower()

    def covered(word: str) -> str:
        if not inc:
            return "—"
        return INCLUDED if word in inc else NOT_INCLUDED

    return [
        ("Hydro", covered("hydro")),
        ("Heat", covered("heat")),
        ("Water", covered("water")),
        ("Air Conditioning", covered("air")),
        ("Parking", clean_field(snap.parking) if snap.parking else covered("parking")),
        *([] if rental else [("Building Insurance", covered("insurance"))]),
        ("Ensuite Laundry", snap.ensuite_laundry or "—"),
    ]


def budget(snap: Snapshot) -> list[tuple[str, str]]:
    ppsf = price_per_sqft(snap.list_price, snap.sqft_min, snap.sqft_max) if snap.list_price else None
    # Without a size there is no per-sqft figure, even when the fee is known
    fpsf = fee_per_sqft(snap.maintenance_fee, snap.sqft_min, snap.sqft_max) if snap.maintenance_fee else None
    return [
        ("Maintenance Fees", f"${snap.maintenance_fee:,.0f}/mo" if snap.maintenance_fee else "—"),
        ("Taxes", f"${snap.taxes_annual:,.0f}/yr" if snap.taxes_annual else "—"),
        ("Cost Per Sqft", f"${ppsf:,.0f}" if ppsf else "—"),
        ("Fee Per Sqft", f"${fpsf:,.2f}" if fpsf is not None else "—"),
    ]


def budget_target(snap: Snapshot, cfg: FinanceConfig, target: float) -> Optional[dict]:
    """The monthly all-in cost against the profile's target; when over it, the down payment or
    the price that would bring it to the target."""
    if not target or target <= 0 or not snap.list_price:
        return None
    fee_includes = snap.fee_includes or ""
    mcc = monthly_carrying_cost(snap.list_price, snap.maintenance_fee or 0, snap.taxes_annual or 0,
                                fee_includes, cfg)
    out: dict = {"target": target, "monthly": mcc}
    if mcc is None or mcc <= target:
        return out
    dp = down_payment_for_budget(snap.list_price, snap.maintenance_fee or 0, snap.taxes_annual or 0,
                                 fee_includes, target, cfg)
    if dp is not None:
        out["down_payment"] = dp
        out["down_payment_pct"] = dp / snap.list_price * 100
        out["down_payment_enough"] = dp <= max_down_payment(snap.list_price, cfg)
    price = price_target_for_budget(snap.maintenance_fee or 0, snap.taxes_annual or 0, fee_includes,
                                    target, cfg)
    if price > 0:
        out["price_target"] = price
    return out


VALUE_COMPONENTS = (  # (label, metric attribute, weight)
    ("Price/sqft", "price_psf_score", 0.25),
    ("Monthly Cost", "monthly_score", 0.20),
    ("Fee/sqft", "fee_psf_score", 0.15),
    ("Tax/sqft", "tax_psf_score", 0.10),
    ("Amenity Cost", "amenity_score", 0.10),
    ("Size", "size_score", 0.10),
    ("Bedrooms", "bedroom_score", 0.10),
)


def value(snap: Snapshot, cfg: FinanceConfig) -> dict:
    vm = compute_value_metrics(snap.list_price, snap.maintenance_fee, snap.taxes_annual,
                               snap.fee_includes or "", snap.sqft_min, snap.sqft_max, snap.beds, cfg)
    return {
        "score": vm.score,
        "metrics": [
            ("Price / sqft", f"${vm.price_psf:,.0f}" if vm.price_psf else "—"),
            ("Fee / sqft", f"${vm.fee_psf:.2f}" if vm.fee_psf else "—"),
            ("Tax / sqft", f"${vm.tax_psf:.2f}" if vm.tax_psf else "—"),
            ("Amenity Cost / sqft", f"${vm.amenity_cost:.2f}" if vm.amenity_cost else "—"),
        ],
        "components": [(label, getattr(vm, attr), weight) for label, attr, weight in VALUE_COMPONENTS],
    }


# --- Offer ---

def offer_bracket(dom: Optional[int], peer_stats: Optional[dict]) -> tuple[tuple[int, int], str]:
    """The usual offer range, as percentages of asking, for how long it has been listed; and advice."""
    if dom is not None and dom > 0:
        if dom <= 7:
            pct_range, advice = (97, 99), "Just listed -- seller expects full price. Offer close to asking."
        elif dom <= 21:
            pct_range, advice = (95, 98), "Fresh listing. Minor room to negotiate."
        elif dom <= 45:
            pct_range, advice = (92, 96), "Sitting a while. Moderate negotiating room."
        elif dom <= 90:
            pct_range, advice = (88, 94), "Stale listing. Seller likely motivated."
        elif dom <= 180:
            pct_range, advice = (82, 90), "Very stale. Strong negotiating position."
        else:
            pct_range, advice = (75, 85), "Extremely stale. Aggressive lowball may work."
    else:
        pct_range, advice = (92, 98), "Days on market unknown. Use peer data and your judgment."

    if peer_stats and peer_stats.get("discount_pct", 0) < -5:
        adj = min(int(abs(peer_stats["discount_pct"]) / 3), 5)
        pct_range = (max(70, pct_range[0] - adj), max(70, pct_range[1] - adj))
    return pct_range, advice


def peer_comparison(peer_stats: Optional[dict]) -> Optional[tuple[str, str]]:
    """(text, "below" | "above" | "at") for the price against similar listings."""
    if not peer_stats:
        return None
    disc = peer_stats["discount_pct"]  # how far below the others this one is priced
    # Signed as the buyer sees it: below the others is a minus, and good
    sign = "−" if disc > 0 else "+" if disc < 0 else "±"
    text = (f"{sign}{abs(disc):.1f}% vs similar homes: ${peer_stats['this_ppsf']:,.0f}/sqft here, "
            f"${peer_stats['avg_ppsf']:,.0f}/sqft typical ({peer_stats['peer_count']} in {peer_stats['city']})")
    if disc > 0:
        return text, "below"
    if disc < -1:
        return text, "above"
    return text, "at"


MINUS = "\u2212"


def signed(value: float, digits: int = 1, suffix: str = "%") -> str:
    """+4.2% / −15.0%: every comparison carries its sign."""
    sign = MINUS if value < 0 else "+" if value > 0 else "\u00b1"
    return f"{sign}{abs(value):.{digits}f}{suffix}"


def signed_money(value: float) -> str:
    sign = MINUS if value < 0 else "+"
    return f"{sign}${abs(value):,.0f}"


def _factor(text: str, tone: str, effect: Optional[float] = None) -> dict:
    """One thing that bears on the offer. tone is what it means for the buyer ("good", "bad" or
    "neutral"); effect, the points of the asking price it moves the suggested offer, if any."""
    return {"text": text, "tone": tone, "effect": round(effect, 1) if effect else None}


def _dom_start(dom: Optional[int]) -> float:
    """The share of asking (%) that homes usually go for after this long on the market."""
    if dom is None or dom <= 0:
        return 95.0
    for days, pct in ((7, 98.0), (21, 96.5), (45, 94.0), (90, 91.0), (180, 86.0)):
        if dom <= days:
            return pct
    return 80.0


def offer_factors(price: float, dom: Optional[int], peer_stats: Optional[dict], snap: Snapshot,
                  building: Optional[dict] = None, comps: Optional[list[dict]] = None,
                  prices=None, estimate=None) -> tuple[Optional[int], list[dict]]:
    """A suggested offer (to the nearest $1000) and everything that bears on it, each with what it
    means for the buyer and how far it moves the suggestion:

    - days on market (the starting point), and the price's history: cuts so far, a forecast cut
    - the price per sqft against similar homes for sale (peer_stats)
    - homes for sale that are at least as big for less, or only pricier ones (comps, from
      comparables.comparables_for)
    - what units in the building sold for, and how close to asking (building, from
      buildingsales.summary_for)
    - what the seller paid (prices.bought, or an estimate), power of sale, a conditional sale
    - missing parking, locker or balcony
    """
    if not price or price <= 0:
        return None, []
    factors = []
    base = _dom_start(dom)
    pct = base

    # How long it has been listed: the starting point
    if dom is not None and dom > 0:
        tone = "bad" if dom <= 21 else "good" if dom > 45 else "neutral"
        factors.append(_factor(f"{dom} day{'s' if dom != 1 else ''} on the market: homes usually go for "
                               f"about {base:g}% of asking by now (the starting point)", tone))
    else:
        factors.append(_factor(f"Days on market unknown: starting from {base:g}% of asking", "neutral"))

    # Price per sqft against similar homes for sale
    if peer_stats and peer_stats.get("avg_ppsf"):
        disc = peer_stats.get("discount_pct", 0)  # positive: cheaper than the others
        effect = -min(abs(disc) / 2, 5) if disc < -3 else min(disc / 4, 3) if disc > 5 else 0
        tone = "good" if disc > 1 else "bad" if disc < -1 else "neutral"
        text, _ = peer_comparison(peer_stats)
        note = (": already a good price, less room to push it down" if effect > 0
                else ": room to offer less" if effect < 0 else "")
        factors.append(_factor(text + note, tone, effect))
        pct += effect

    # Homes for sale that are at least as big, for less (or only pricier ones)
    if comps:
        cheaper = [c for c in comps if c["snap"].list_price <= price]
        if cheaper:
            cheapest = min(c["snap"].list_price for c in cheaper)
            gap = (cheapest - price) / price * 100
            effect = -min(abs(gap) / 2, 5)
            factors.append(_factor(
                f"{len(cheaper)} home{'s' if len(cheaper) != 1 else ''} at least as big for sale for less "
                f"(the cheapest ${cheapest:,.0f}, {signed(gap)}): an alternative that supports a lower offer "
                f"(Comparables tab)", "good", effect))
            pct += effect
        else:
            factors.append(_factor(
                f"No home at least as big is for sale for less; {len(comps)} similar one"
                f"{'s' if len(comps) != 1 else ''} ask{'' if len(comps) != 1 else 's'} more "
                f"(Comparables tab)", "bad", 1.0))
            pct += 1.0

    # What units in the building sold for
    if building:
        v = building.get("vs_building_pct")
        if v is not None:
            effect = -min(v / 2, 5) if v > 5 else min(abs(v) / 4, 3) if v < -5 else 0
            tone = "bad" if v > 3 else "good" if v < -3 else "neutral"
            factors.append(_factor(
                f"{signed(v)} vs what units in this building sold for: ${building['listing_ppsf']:,}/sqft here, "
                f"${building['median_ppsf']:,}/sqft sold ({building.get('basis', 'recently')})", tone, effect))
            pct += effect
        if building.get("alike_median") and building.get("vs_alike_pct") is not None:
            va = building["vs_alike_pct"]
            factors.append(_factor(
                f"{signed(va)} vs units like this one that sold (median ${building['alike_median']:,.0f}, "
                f"{building['alike_count']} sale{'s' if building['alike_count'] != 1 else ''})",
                "bad" if va > 3 else "good" if va < -3 else "neutral"))
        ask = building.get("sold_to_ask")
        if ask:
            # Sellers here have taken this share of asking: lean the suggestion toward it
            effect = max(-3.0, min(3.0, (ask - base) / 2))
            tone = "good" if ask < 97 else "bad" if ask >= 100 else "neutral"
            factors.append(_factor(f"{signed(ask - 100)} vs asking: what units in this building sold for "
                                   f"on average ({building.get('basis', 'recently')})", tone, effect))
            pct += effect

    # The asking price's history, and the next cut expected
    if prices is not None and len(getattr(prices, "points", []) or []) >= 2:
        first, now = prices.points[0][1], prices.points[-1][1]
        cuts = sum(1 for i in range(1, len(prices.points)) if prices.points[i][1] < prices.points[i - 1][1])
        if now < first:
            factors.append(_factor(f"Cut {cuts} time{'s' if cuts != 1 else ''} since listed, "
                                   f"{signed_money(now - first)} ({signed((now - first) / first * 100)}): "
                                   f"the seller is already coming down", "good"))
        elif now > first:
            factors.append(_factor(f"Raised {signed_money(now - first)} ({signed((now - first) / first * 100)}) "
                                   f"since listed", "bad"))
    forecast = getattr(prices, "forecast", None) if prices is not None else None
    if forecast:
        factors.append(_factor(
            f"A cut to about ${forecast.price:,.0f} ({signed(-forecast.pct * 100)}) is likely around "
            f"{forecast.expected:%b} {forecast.expected.day} ({forecast.confidence} confidence): "
            f"waiting could pay", "good"))

    # What the seller paid
    bought = getattr(prices, "bought", None) if prices is not None else None
    paid, when, guessed = (bought[1], bought[0][:4], False) if bought else (None, None, False)
    if not paid and estimate:
        paid, when, guessed = estimate[1], estimate[0], True
    if paid:
        diff = price - paid
        what = f"The seller {'likely ' if guessed else ''}paid ${paid:,.0f} ({when}), asking {signed_money(diff)} " \
               f"({signed(diff / paid * 100)})"
        if diff < 0:
            factors.append(_factor(what + ": already taking a loss, they may resist going much lower", "bad"))
        elif diff / paid > 0.15:
            factors.append(_factor(what + ": room to come down and still do well", "good"))
        else:
            factors.append(_factor(what, "neutral"))

    if snap.power_of_sale:
        factors.append(_factor("Power of sale: the lender wants a quick, sure sale; a firm offer "
                               "without conditions carries weight", "good"))
    if snap.status == "SOLD_CONDITIONAL":
        factors.append(_factor("Sold conditionally: another buyer's offer was accepted, so yours "
                               "would be a backup", "bad"))

    # What it lacks
    for field, label, cost in (("parking", "No parking", 1.5), ("locker", "No locker", 0.5),
                               ("balcony", "No balcony", 1.0)):
        value = getattr(snap, field)
        if value and value.lower() in ("none", "no", "0", "n/a"):
            factors.append(_factor(label, "bad", -cost))
            pct -= cost

    # An alike home nearby for far less: offer what it asks, plus what's better here
    anchor = comparable_anchor(price, snap, comps or [])
    if anchor:
        anchor_pct = anchor["value"] / price * 100
        effect = min(0.0, anchor_pct - pct)
        text = anchor["text"] + (": the suggestion comes down to that" if effect
                                 else "; the suggestion is already below that")
        factors.append(_factor(text, "good", effect))
        pct = min(pct, anchor_pct)

    pct = max(70.0, min(pct, 100.0))
    # To the nearest $1000, but never over the asking price ($399,888 stays $399,000)
    return min(round(int(price * pct / 100) / 1000) * 1000, int(price // 1000 * 1000)), factors


ALIKE_SQFT = 0.15    # an alike home is within this share of the floor area
FAR_LESS = 0.05      # and asks at least this much less
RUNNING_YEARS = 10   # a difference in monthly running costs counts for this long
FEATURES = (("parking", "parking", 20_000), ("locker", "a locker", 5_000), ("balcony", "a balcony", 7_500))
NEARBY = {"building": "in this building", "street": "on this street"}


def _has(value: Optional[str]) -> Optional[bool]:
    """Whether a listing has parking, a locker or a balcony; None when it doesn't say."""
    if not value or not str(value).strip():
        return None
    return str(value).strip().lower() not in ("none", "no", "0", "n/a", "nil")


def _running(snap: Snapshot, city: str) -> tuple[Optional[float], Optional[float], float]:
    """(fee, taxes a month, utilities the owner pays a month)."""
    from listingtracker import utilitycosts
    return (snap.maintenance_fee, snap.taxes_annual / 12 if snap.taxes_annual else None,
            utilitycosts.estimate(snap, city)["total"])


def _alike(snap: Snapshot, comp: dict) -> bool:
    """The same number of bedrooms, within a bathroom, nearly the same size, and the same type
    of home (a home in the same building is taken to be)."""
    cs = comp["snap"]
    if not snap.beds or cs.beds != snap.beds:
        return False
    if snap.baths and cs.baths and abs(cs.baths - snap.baths) > 1:
        return False
    here, there = snap.sqft_max or snap.sqft_min, cs.sqft_max or cs.sqft_min
    if not here or not there or abs(there - here) > here * ALIKE_SQFT:
        return False
    if comp.get("nearby") != "building":
        if not comp.get("group") or comp.get("group") != comp.get("this_group"):
            return False
    return True


def home_differences(snap: Snapshot, other: Snapshot, city: str = "") -> list[tuple[str, int]]:
    """What this home is worth over (+) or under (−) another alike one, item by item, as the
    buyer would weigh it: floor area at half the other's price per sqft, bathrooms, parking, a
    locker and a balcony, age, and monthly running costs (fee, taxes and utilities) over 10 years."""
    out = []
    base = other.list_price or 0
    here, there = snap.sqft_max or snap.sqft_min, other.sqft_max or other.sqft_min
    if here and there and abs(here - there) >= 25:
        diff = here - there
        out.append((f"{'bigger' if diff > 0 else 'smaller'} by {abs(diff):,} sqft",
                    round(diff * base / there * 0.5)))
    if snap.baths and other.baths and snap.baths != other.baths:
        diff = snap.baths - other.baths
        out.append((f"{abs(diff)} {'more' if diff > 0 else 'fewer'} bathroom{'s' if abs(diff) != 1 else ''}",
                    round(diff * base * 0.025)))
    for field, label, worth in FEATURES:
        a, b = _has(getattr(snap, field)), _has(getattr(other, field))
        if a is None or b is None or a == b:
            continue
        out.append((f"has {label} it lacks" if a else f"lacks the {label.replace('a ', '')} it has",
                    worth if a else -worth))
    if snap.year_built and other.year_built and abs(snap.year_built - other.year_built) >= 10:
        decades = max(-3, min(3, int((snap.year_built - other.year_built) / 10)))
        out.append((f"{abs(snap.year_built - other.year_built)} years {'newer' if decades > 0 else 'older'}",
                    round(decades * base * 0.01)))
    mine, theirs = _running(snap, city), _running(other, city)
    monthly = sum(t - m for m, t in zip(mine, theirs) if m is not None and t is not None)
    if abs(monthly) >= 20:
        worth = max(-base * 0.10, min(base * 0.10, monthly * 12 * RUNNING_YEARS))
        out.append((f"costs ${abs(monthly):,.0f}/mo {'less' if monthly > 0 else 'more'} to run "
                    f"(fee, taxes and utilities, over {RUNNING_YEARS} years)", round(worth)))
    return out


def comparable_anchor(price: float, snap: Snapshot, comps: list[dict]) -> Optional[dict]:
    """The alike home nearby (in the building, on the street or in the neighbourhood) asking far
    less, and what this one is worth beside it: its asking price, plus what's better here and
    less what's worse (home_differences). The lowest such value, as {"value", "text", "comp"}."""
    best = None
    for c in comps:
        cs = c["snap"]
        if not c.get("nearby") or not cs.list_price:
            continue
        if not price * 0.6 <= cs.list_price <= price * (1 - FAR_LESS) or not _alike(snap, c):
            continue
        diffs = home_differences(snap, cs, c.get("city") or "")
        value = cs.list_price + sum(v for _, v in diffs)
        if best is None or value < best["value"]:
            best = {"value": value, "comp": c, "diffs": diffs}
    if not best:
        return None
    c, cs = best["comp"], best["comp"]["snap"]
    name = f"#{c['unit']}" if c.get("nearby") == "building" and c.get("unit") else c.get("address", "")
    if c["nearby"] == "near" and c.get("distance_km") is not None:
        where = f"{c['distance_km']:.1f} km away"
    else:
        where = NEARBY.get(c["nearby"], f"in {c.get('neighbourhood') or 'this neighbourhood'}")
    diffs = "; ".join(f"{t} {signed_money(v)}" for t, v in best["diffs"])
    best["text"] = (f"An alike home {where}, {name}, asks ${cs.list_price:,.0f} "
                    f"({signed((cs.list_price - price) / price * 100)})"
                    + (f". Against it, this one: {diffs}" if diffs else ", and this one is no better")
                    + f". Worth about ${best['value']:,.0f} here")
    return best


def suggested_offer(price: float, dom: Optional[int], peer_stats: Optional[dict],
                    snap: Snapshot, **context) -> Optional[int]:
    """A suggested offer from days on market, similar homes, comparables, the building's sales
    and what the home lacks, to the nearest $1000 (see offer_factors)."""
    return offer_factors(price, dom, peer_stats, snap, **context)[0]


def down_payment_range(offer: float, cfg: FinanceConfig) -> tuple[int, int]:
    """The least down payment allowed at this price, and the most the buyer has for it once the
    closing costs are paid."""
    min_dp = math.ceil(down_payment_required(offer))
    max_dp = int(min(max_down_payment(offer, cfg), offer * 0.99))
    return min_dp, max(max_dp, min_dp)


def offer_setup(snap: Snapshot, dom: Optional[int], peer_stats: Optional[dict],
                cfg: FinanceConfig, **context) -> dict:
    """Everything the Offer tab starts from. context: what offer_factors weighs besides days on
    market and similar homes (building, comps, prices, estimate)."""
    price = snap.list_price
    pct_range, advice = offer_bracket(dom, peer_stats)
    suggested, factors = offer_factors(price, dom, peer_stats, snap, **context)
    default_pct = (pct_range[0] + pct_range[1]) // 2
    default_offer = int(price * default_pct / 100)
    return {
        "price": price,
        "dom": dom,
        "peers": peer_comparison(peer_stats),
        "advice": advice,
        "pct_range": pct_range,
        "range": (int(price * pct_range[0] / 100), int(price * pct_range[1] / 100)),
        "offer_min": int(price * 0.70),
        "offer_max": int(price * 1.05),
        "default_pct": default_pct,
        "default_offer": default_offer,
        "suggested": suggested,
        "factors": factors,
    }


def offer_figures(snap: Snapshot, offer: float, down: float, cfg: FinanceConfig,
                  rates: Optional[list[dict]] = None, pick: Optional[int] = None) -> dict:
    """The mortgage and closing figures for an offer and down payment (the down payment is kept
    within what the price allows and the buyer has). With the buyer's mortgage rates (see
    profiles.rate_options), each one's payments too, and the figures use the picked rate (the
    main one when none is picked, or the pick is gone)."""
    if rates:
        if pick is None or not 0 <= pick < len(rates):
            pick = next((i for i, r in enumerate(rates) if r.get("main")), 0)
        cfg = replace(cfg, contract_rate=rates[pick]["rate"],
                      amortization_years=rates[pick]["amortization"])
    out = _offer_figures(snap, offer, down, cfg)
    if rates:
        out["picked"] = pick
        out["rates"] = [_rate_figures(snap, out, cfg, r) for r in rates]
    return out


def suggestion_details(snap: Snapshot, price: float, down: Optional[float], cfg: FinanceConfig,
                       rates: Optional[list[dict]] = None) -> dict:
    """What a suggested offer comes to, for opening it: {"rows": [(label, value, tone)],
    "rates": [one line per mortgage rate] when there's more than one, "down_note"}. The down
    payment is the one it was suggested with, or the least allowed (where the Offer tab starts).
    tone: "" or "total" (the monthly all-in), "good" or "bad"."""
    from listingtracker.profiles import rate_label
    f = offer_figures(snap, price, down or 0, cfg, rates)
    money = lambda n: f"${n:,.0f}"  # noqa: E731
    ask = snap.list_price or 0
    rows = [("Offer", money(f["offer"]) + (f" ({f['offer'] / ask * 100:.1f}% of asking)" if ask else ""), "")]
    if ask:
        rows.append(("Under asking" if f["savings"] >= 0 else "Over asking",
                     money(abs(f["savings"])), "good" if f["savings"] > 0 else "bad" if f["savings"] < 0 else ""))
    rows.append(("Down payment", f"{money(f['down'])} ({f['down'] / f['offer'] * 100:.1f}%)", ""))
    rows.append(("Mortgage", money(f["mortgage"]), ""))
    if f["cmhc"] > 0:
        rows.append(("CMHC insurance (in the mortgage)", money(f["cmhc"]), ""))
    picked = f["rates"][f["picked"]] if f.get("rates") else None
    rows.append(("Rate", (f"{rate_label(picked)}, " if picked else "")
                 + f"{f['rate_pct']:.2f}%, {f['amortization']}-yr amortization", ""))
    rows.append(("Mortgage payment", money(f["monthly_pi"]) + "/mo", ""))
    other = f["monthly_total"] - f["monthly_pi"] - (f["monthly_utilities"] or 0)
    if other > 0.5:
        rows.append(("Fees, taxes and insurance", money(other) + "/mo", ""))
    if f.get("monthly_utilities"):
        rows.append(("Utilities (est.)", money(f["monthly_utilities"]) + "/mo", ""))
    rows.append(("Monthly all-in", money(f["monthly_total"]) + "/mo", "total"))
    rows.append(("Closing costs", money(f["closing"]["total"]) + f" ({closing_parts(f['closing'])})", ""))
    cash = f["cash_after_close"]
    if cash >= 1:  # a smaller down payment than the most the buyer has
        rows.append(("Savings left after closing", money(cash), ""))
    elif cash <= -1:  # even the least down payment and the closing costs are more than they have
        rows.append(("Short of the money needed", money(-cash), "bad"))
    rows.append(("Total interest", money(f["total_interest"]), ""))
    out = {"rows": rows,
           "down_note": None if down else "At the least down payment allowed: this offer was suggested without one."}
    if f.get("rates") and len(f["rates"]) > 1:
        out["rates"] = [f"{rate_label(r)} {r['rate_pct']:.2f}%: {money(r['monthly_total'])}/mo all-in"
                        + (" (main)" if r["main"] else "") for r in f["rates"]]
    return out


def closing_parts(c: dict) -> str:
    """"land transfer tax $4,475 less the $4,000 first-time buyer rebate, legal and other $2,500"."""
    parts = [f"land transfer tax ${c['land_transfer_tax']:,.0f}"
             + (f" less the ${c['ftb_rebate']:,.0f} first-time buyer rebate" if c.get("ftb_rebate") else "")]
    if c.get("cmhc_tax"):
        parts.append(f"tax on the CMHC premium ${c['cmhc_tax']:,.0f}")
    parts.append(f"legal and other ${c['legal_and_other']:,.0f}")
    return ", ".join(parts)


def _rate_figures(snap: Snapshot, figures: dict, cfg: FinanceConfig, r: dict) -> dict:
    """One mortgage rate's payments for the offer: monthly, and what the term comes to."""
    rcfg = replace(cfg, contract_rate=r["rate"], amortization_years=r["amortization"])
    s = _calc_dp_scenario(figures["offer"], figures["down"], snap.maintenance_fee or 0,
                          snap.taxes_annual or 0, snap.fee_includes or "", rcfg)
    months = r["term"] * 12
    owed = balance_after(s["total_mortgage"], r["rate"], r["amortization"], months)
    paid = s["monthly_pi"] * min(months, r["amortization"] * 12)
    return {
        "kind": r["kind"], "term": r["term"], "rate_pct": r["rate"] * 100,
        "amortization": r["amortization"], "main": r["main"],
        "monthly_pi": s["monthly_pi"], "monthly_total": s["monthly_total"],
        "term_interest": paid - (s["total_mortgage"] - owed), "owed_after_term": owed,
        "total_interest": s["total_interest"],
    }


def _offer_figures(snap: Snapshot, offer: float, down: float, cfg: FinanceConfig) -> dict:
    min_dp, max_dp = down_payment_range(offer, cfg)
    down = max(min_dp, min(down, max_dp))
    fee_includes = snap.fee_includes or ""
    scenario = _calc_dp_scenario(offer, down, snap.maintenance_fee or 0, snap.taxes_annual or 0,
                                 fee_includes, cfg)
    closing = closing_costs(offer, down, cfg.first_time_buyer)
    out = {
        "offer": offer,
        "down": down,
        "down_min": min_dp,
        "down_max": max_dp,
        "savings": (snap.list_price or 0) - offer,
        "rate_pct": cfg.contract_rate * 100,
        "amortization": cfg.amortization_years,
        "mortgage": scenario["total_mortgage"],
        "cmhc": scenario["cmhc_insurance"],
        "monthly_pi": scenario["monthly_pi"],
        "monthly_total": scenario["monthly_total"],
        "monthly_utilities": scenario["monthly_utilities"],
        "total_interest": scenario["total_interest"],
        "max_qualifying": max_qualifying_price(snap.maintenance_fee or 0, snap.taxes_annual or 0,
                                               fee_includes, cfg),
        # Closing costs come out of the money for the purchase, before the down payment
        "closing": closing,
        "cash_after_close": cfg.down_payment_available - down - closing["total"],
        "land_transfer_tax": closing["land_transfer_tax"],
        "first_time_buyer": cfg.first_time_buyer,
    }
    if cfg.first_time_buyer:
        out["ftb_rebate"] = closing["ftb_rebate"]
    return out
