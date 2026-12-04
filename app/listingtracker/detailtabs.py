"""What the listing tabs show, worked out once for the desktop's detail pane and the phone.

Each function returns plain data (labels and values, numbers): the desktop lays it out in Qt
widgets, the API sends it to the phone page.
"""

from __future__ import annotations

import json
import re
from dataclasses import replace
from datetime import date
from typing import Optional

from listingtracker.finance import (
    FinanceConfig, _calc_dp_scenario, balance_after, cash_left_after_close, down_payment_for_budget,
    down_payment_required, fee_per_sqft, first_time_buyer_rebate, max_qualifying_price,
    monthly_carrying_cost, ontario_land_transfer_tax, price_per_sqft, price_target_for_budget,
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
        return ", ".join(v.title() for v in valid)
    return cleaned[:30]


# --- Highlights, Utilities, Budget, Value ---

def highlights(snap: Snapshot, days_on_market: Optional[int]) -> list[tuple[str, str]]:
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


def utilities(snap: Snapshot) -> list[tuple[str, str]]:
    """What the maintenance fee covers; "Included" / "Not Included" for each utility, or "—" when
    the listing doesn't say what the fee covers."""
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
        ("Building Insurance", covered("insurance")),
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
        out["down_payment_enough"] = dp <= cfg.down_payment_available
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
    disc = peer_stats["discount_pct"]
    basis = (f"(${peer_stats['this_ppsf']:,.0f} vs ${peer_stats['avg_ppsf']:,.0f}/sqft, "
             f"{peer_stats['peer_count']} similar in {peer_stats['city']})")
    if disc > 0:
        return f"Priced {disc:.1f}% below peers {basis}", "below"
    if disc < -1:
        return f"Priced {abs(disc):.1f}% above peers {basis}", "above"
    return f"Priced at market {basis}", "at"


def suggested_offer(price: float, dom: Optional[int], peer_stats: Optional[dict],
                    snap: Snapshot) -> Optional[int]:
    """A suggested offer from days on market, peers and missing amenities, to the nearest $1000."""
    if not price or price <= 0:
        return None

    base_pct = 95.0
    if dom is not None and dom > 0:
        if dom <= 7:
            base_pct = 98.0
        elif dom <= 21:
            base_pct = 96.5
        elif dom <= 45:
            base_pct = 94.0
        elif dom <= 90:
            base_pct = 91.0
        elif dom <= 180:
            base_pct = 86.0
        else:
            base_pct = 80.0

    if peer_stats and peer_stats.get("avg_ppsf"):
        disc = peer_stats.get("discount_pct", 0)
        if disc < -3:
            base_pct -= min(abs(disc) / 2, 5)  # priced above peers: reduce further
        elif disc > 5:
            base_pct += min(disc / 4, 3)  # priced below peers: not much room to negotiate

    penalties = 0.0
    if snap.parking and snap.parking.lower() in ("none", "no", "0", "n/a"):
        penalties += 1.5
    if snap.locker and snap.locker.lower() in ("none", "no", "n/a"):
        penalties += 0.5
    if snap.balcony and snap.balcony.lower() in ("none", "no", "n/a"):
        penalties += 1.0
    base_pct -= penalties

    base_pct = max(70.0, min(base_pct, 100.0))
    return round(int(price * base_pct / 100) / 1000) * 1000


def down_payment_range(offer: float, cfg: FinanceConfig) -> tuple[int, int]:
    """The least down payment allowed at this price, and the most the buyer has for it."""
    min_dp = int(down_payment_required(offer))
    max_dp = int(min(cfg.down_payment_available, offer * 0.99))
    return min_dp, max(max_dp, min_dp)


def offer_setup(snap: Snapshot, dom: Optional[int], peer_stats: Optional[dict],
                cfg: FinanceConfig) -> dict:
    """Everything the Offer tab starts from."""
    price = snap.list_price
    pct_range, advice = offer_bracket(dom, peer_stats)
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
        "suggested": suggested_offer(price, dom, peer_stats, snap),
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
    ltt = ontario_land_transfer_tax(offer)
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
        "total_interest": scenario["total_interest"],
        "max_qualifying": max_qualifying_price(snap.maintenance_fee or 0, snap.taxes_annual or 0,
                                               fee_includes, cfg),
        "cash_after_close": cash_left_after_close(offer, cfg),
        "land_transfer_tax": ltt,
    }
    if cfg.first_time_buyer:
        out["ftb_rebate"] = first_time_buyer_rebate(ltt)
    return out
