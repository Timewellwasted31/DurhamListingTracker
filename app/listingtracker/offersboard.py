"""The Offers tab: the top suggested offers to buy, ranked by the value score at the offered price,
and the buyer's top favourite rentals, ranked by the value score at their rent (a rent isn't
haggled over, so rentals take no offers); homes that fit the profile first. When the buyer looks at
both, each top offer to buy is set against each top rental that fits: how much more or less it
costs a month, how much of that pays down the mortgage, and where each leaves the buyer after the
years compared."""

from __future__ import annotations

from typing import Optional

from listingtracker.finance import FinanceConfig

CATEGORIES = (("sale", "Buying"), ("rent", "Renting"))
TOP = 3  # the offers to buy and the rentals shown, and compared with each other
_NONE = {"none", "no", "0", "n/a", "—", "-", "no parking", "not included"}


def _lacks(*values) -> bool:
    """A listing that says it has none (what it doesn't say never counts against it)."""
    said = [v for v in values if v]
    return bool(said) and all(str(v).strip().lower() in _NONE for v in said)


def fit_issues(snap, profile, deal: str, price: float, monthly: Optional[float]) -> list[str]:
    """How a home at this price (an offer's, or its own) falls short of the buyer's profile: its
    needs (size, bedrooms, bathrooms), must-haves (parking, outdoor space, in-suite laundry), the
    price or rent ceiling, the most a month all-in, and the fee per sqft. [] when it fits."""
    return [text for text, _field, _to in fit_items(snap, profile, deal, price, monthly)]


def fit_items(snap, profile, deal: str, price: float, monthly: Optional[float]) -> list[tuple]:
    """fit_issues, each as (phrase, the profile setting it falls short of, the value that setting
    would need for the home to meet it); the setting is None when no setting changes it."""
    if not profile:
        return []
    import math
    from listingtracker.finance import fee_per_sqft
    from listingtracker.needs import short_items
    out = list(short_items(snap, profile))
    if profile.parking_required and _lacks(snap.parking):
        out.append(("No parking", "parking_required", False))
    if profile.outdoor_space_required and _lacks(snap.balcony, snap.outdoor_space):
        out.append(("No balcony or patio", "outdoor_space_required", False))
    if profile.laundry_insuite and _lacks(snap.ensuite_laundry):
        out.append(("No in-suite laundry", "laundry_insuite", False))
    if deal != "rent":  # a rental is held to the most a month all-in, below
        if profile.price_ceiling and price > profile.price_ceiling:
            out.append((f"Over your ${profile.price_ceiling:,.0f} price ceiling", "price_ceiling",
                        float(math.ceil(price))))
        fpsf = fee_per_sqft(snap.maintenance_fee or 0, snap.sqft_min, snap.sqft_max)
        if fpsf is not None and profile.fee_per_sqft_reject and fpsf > profile.fee_per_sqft_reject:
            out.append((f"Fee ${fpsf:.2f}/sqft, over your ${profile.fee_per_sqft_reject:.2f}",
                        "fee_per_sqft_reject", math.ceil(fpsf * 100) / 100))
    if monthly and profile.monthly_allin_ceiling and monthly > profile.monthly_allin_ceiling:
        out.append((f"${monthly:,.0f}/mo all-in, over your ${profile.monthly_allin_ceiling:,.0f} most a month",
                    "monthly_allin_ceiling", float(math.ceil(monthly))))
    return out


def misses(snap, profile, deal: str, price: float, monthly: Optional[float]) -> list[str]:
    """fit_issues without the needs (size, bedrooms, bathrooms), which show as below the needs:
    the must-haves and the ceilings a home that qualifies still has to meet."""
    from listingtracker.needs import shortfalls
    short = set(shortfalls(snap, profile))
    return [issue for issue in fit_issues(snap, profile, deal, price, monthly) if issue not in short]


def requirements(profile, deal: str = "sale") -> Optional[str]:
    """The profile's requirements in a line, for checking what the Offers tab holds homes to (a
    rental has no price ceiling: the most a month all-in limits it)."""
    if not profile:
        return None
    from listingtracker.needs import summary
    parts = [summary(profile) or ""]
    parts += [label for label, wanted in (("parking", profile.parking_required),
                                          ("balcony or patio", profile.outdoor_space_required),
                                          ("in-suite laundry", profile.laundry_insuite)) if wanted]
    if profile.monthly_allin_ceiling:
        parts.append(f"at most ${profile.monthly_allin_ceiling:,.0f}/mo all-in")
    if deal == "sale" and profile.price_ceiling:
        parts.append(f"price up to ${profile.price_ceiling:,.0f}")
    return ", ".join(p for p in parts if p)


def _issues(home: dict, snap, profile, deal: str, price: float) -> Optional[list[str]]:
    """fit_issues, and whether the buyer would likely qualify: for the mortgage, or with the
    landlord (rent within RENT_SHARE_OF_INCOME of income). None when it all fits."""
    out = fit_issues(snap, profile, deal, price, home.get("monthly"))
    if home.get("qualifies") is False:
        out.append("A landlord would likely want more income" if deal == "rent"
                   else "You likely wouldn't qualify for the mortgage")
    return out or None


def _home(lst, snap, image: Optional[str], figs: dict) -> dict:
    return {"id": lst.id, "address": lst.address or "Unknown", "unit": lst.unit, "city": lst.city,
            "deal": lst.deal, "status": snap.status.value, "price": snap.list_price, "beds": snap.beds,
            "baths": snap.baths, "sqft": snap.sqft_max or snap.sqft_min, "image_url": image,
            "favorited": lst.favorited, **figs}


def principal_a_month(price: float, cfg: FinanceConfig) -> float:
    """What the first year's mortgage payments pay down, a month, at this price: the part of
    buying's monthly cost that stays the buyer's (equity), with the down payment the monthly cost
    assumes."""
    from listingtracker.finance import balance_after, buyer_down_payment, cmhc_insurance_premium
    down = buyer_down_payment(price, cfg)
    mortgage = price - down + cmhc_insurance_premium(price, down)
    owed = balance_after(mortgage, cfg.contract_rate, cfg.amortization_years, 12)
    return (mortgage - owed) / 12


def versus_rent(home: dict, snap, rental: dict, cfg: FinanceConfig, assumptions, cases=None) -> dict:
    """An offer to buy set against a rental at its rent: {"rental": {...}, "diff": buying's first monthly cost
    less renting's (more when above 0), "principal": what of it pays down the mortgage, "net":
    diff less principal, "over": where buying leaves the buyer against renting after the years
    compared (rentvsbuy.compare)}."""
    from listingtracker.rentvsbuy import compare
    price = home["offer"]["price"]
    rent = rental["price"]
    diff = home["monthly"] - rental["monthly"]
    principal = principal_a_month(price, cfg)
    args = (price, snap.maintenance_fee or 0, snap.taxes_annual or 0, snap.fee_includes or "", cfg,
            rent, rental["monthly"] - rent)
    over = compare(*args, assumptions)
    # The best and worst cases: home prices and rents at the highest and lowest trends (markettrends)
    for name, case in (cases or {}).items():
        result = compare(*args, case)
        over[name] = {"advantage": result["advantage"], "per_month": result["per_month"]}
    return {"rental": {k: rental.get(k) for k in ("id", "address", "unit", "city", "beds", "monthly")}
            | {"rent": rent},
            "diff": round(diff), "principal": round(principal), "net": round(diff - principal), "over": over}


def board(cfg: FinanceConfig, profile, images: Optional[dict] = None) -> list[dict]:
    """[{"deal", "title", "pursued", "total", "offers": [home + {"offer": {...}, "issues",
    "vs_rentals": [{...}]}]}]: buying (when pursued, or any home for sale has a suggested offer)
    with its top TOP suggested offers, and renting (when pursued) with the top TOP favourite
    rentals in "offers", at their rent and without "offer"; "total": how many there are in all.
    Homes that fit the profile come first, then by value. A home: {"id", "address", "unit",
    "city", "deal", "status", "price", "beds", "baths", "sqft", "image_url", "favorited", "value",
    "monthly", "qualifies"}, its figures at the offered price. "vs_rentals" (on offers to buy,
    when the buyer also rents): set against each top rental that fits the profile and is still
    for rent (versus_rent), best value first."""
    from listingtracker import discussion
    from listingtracker.db import get_all_latest_snapshots, get_all_listings
    from listingtracker.homefigures import figures
    from listingtracker.lastcheck import can_buy
    from listingtracker.utilitycosts import cfg_for

    listings = get_all_listings(active_only=True)
    snapshots = get_all_latest_snapshots()
    offers = discussion.all_offers()
    images = images or {}
    pursued = {"sale": getattr(profile, "pursue_buying", True) if profile else True,
               "rent": bool(getattr(profile, "pursue_renting", False))}
    # Homes that fit first, then the better value, then the lower price (the offer's, or the rent)
    rank = lambda h: (bool(h.get("issues")), h.get("value") is None, -(h.get("value") or 0),  # noqa: E731
                      (h.get("offer") or h)["price"])
    offered = {"sale": [], "rent": []}  # offers to buy; favourite rentals (no offers: the rent is set)
    for lst in listings:
        snap = snapshots.get(lst.id)
        if lst.deal not in offered or not snap or not snap.list_price:
            continue
        if lst.deal == "rent":
            if pursued["rent"] and lst.favorited:
                home = _home(lst, snap, images.get(lst.id), figures(snap, cfg, lst.city, True))
                home["issues"] = _issues(home, snap, profile, "rent", snap.list_price)
                offered["rent"].append(home)
            continue
        for o in offers.get(lst.id, []):
            home = _home(lst, snap, images.get(lst.id), figures(snap, cfg, lst.city, False, price=o["price"]))
            home["offer"] = {**o, "vs_asking": round((o["price"] - snap.list_price) / snap.list_price * 100, 1)}
            home["issues"] = _issues(home, snap, profile, "sale", o["price"])
            offered["sale"].append(home)
    total = {deal: len(homes) for deal, homes in offered.items()}
    for deal, homes in offered.items():
        homes.sort(key=rank)
        del homes[TOP:]

    # Buying against renting, when the buyer looks at both
    compared = market = no_rental = None
    if pursued["sale"] and pursued["rent"]:
        from listingtracker import markettrends
        from listingtracker.rentvsbuy import Assumptions
        found = markettrends.trends()
        assumptions = Assumptions.from_profile(profile, found)
        # The top favourite rentals that fit the profile and are still for rent
        fitting = [h for h in offered["rent"] if not h.get("issues") and can_buy(h["status"])
                   and h.get("monthly")]
        if not fitting:  # nothing to set the offers against
            no_rental = (
                ("None of your favourite rentals fits your profile and is still for rent, so the offers aren't "
                 "set against renting. " if offered["rent"] else
                 "Favourite a rental to set the offers against renting. ")
                + "The rental has to meet the same needs and must-haves, and its rent, utilities and insurance "
                  "together have to stay within your most a month.")
        else:
            compared = assumptions.describe()
            cases = markettrends.scenarios(assumptions, found)
            market = _market(found, cases)
            for home in offered["sale"]:
                if home.get("monthly"):
                    snap = snapshots[home["id"]]
                    home_cfg = cfg_for(cfg, snap, home["city"] or "")
                    home["vs_rentals"] = [versus_rent(home, snap, rental, home_cfg, assumptions, cases)
                                          for rental in fitting]

    return [{"deal": deal, "title": title, "pursued": pursued[deal], "offers": offered[deal], "total": total[deal],
             "compared": compared if deal == "sale" else None, "market": market if deal == "sale" else None,
             "requirements": requirements(profile, deal), "no_rental": no_rental if deal == "sale" else None}
            for deal, title in CATEGORIES if pursued[deal] or (deal == "sale" and offered[deal])]


def _market(found: dict, cases: Optional[dict]) -> dict:
    """The trends and the cases built from them, for showing: rates as percentages a year."""
    pct = lambda f: None if f is None else round(f * 100, 1)  # noqa: E731
    measures = [{"kind": kind, "label": m["label"], "source": m["source"], "since": m.get("since"),
                 "until": (m.get("until") or "")[:4], "last_year": pct(m.get("last_year")),
                 "three_years": pct(m.get("three_years")), "long": pct(m.get("long"))}
                for kind in ("home", "rent") for m in found[kind]]
    return {"trends": measures,
            "cases": {name: {"home_growth": pct(a.home_growth), "rent_growth": pct(a.rent_growth)}
                      for name, a in (cases or {}).items()} or None}
