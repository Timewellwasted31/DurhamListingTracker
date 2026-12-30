"""What a home's utilities cost a month when its fee doesn't cover them: hydro (electricity), heat
(natural gas) and water, from 2026 averages for the city, the type of home and its size.

The averages (no outside service is asked; the figures are kept here):
  - water and sewer: Durham Region's average household bill, about $110/month in 2026 (the
    Region's 2026 rates added about $5.24/month, 5%), for a house; less for smaller homes
  - heat: Enbridge's typical residential customer, 2,400 m³ of gas a year, about $80/month
    averaged over the year, for a house
  - hydro: an Ontario home with gas heat, about 750 kWh/month (some $130/month) for a house,
    350-500 kWh for an apartment; a little less in Oshawa (Oshawa Power), a little more where
    Hydro One delivers (the rural townships)
Bigger homes use more: each figure is scaled from the typical size of its type of home.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Optional

UTILITIES = ("hydro", "heat", "water")

# (typical size in sqft, {utility: monthly $}) for each type of home
TYPICAL = {
    "apartment": (850, {"hydro": 80, "heat": 55, "water": 45}),
    "townhouse": (1300, {"hydro": 110, "heat": 70, "water": 85}),
    "semi": (1500, {"hydro": 120, "heat": 80, "water": 100}),
    "detached": (1900, {"hydro": 130, "heat": 85, "water": 110}),
}
# How each city's bills differ from the Durham average (its electricity distributor)
CITY_FACTORS = {
    "oshawa": {"hydro": 0.96},
    "clarington": {"hydro": 1.04},
    "uxbridge": {"hydro": 1.2},
    "scugog": {"hydro": 1.2},
    "brock": {"hydro": 1.2},
}
SIZE_POWER = {"hydro": 0.6, "heat": 0.7, "water": 0.3}  # water follows the household more than the floor


def covered(fee_includes: Optional[str]) -> Optional[set[str]]:
    """Which of hydro, heat and water the fee covers; None when the listing doesn't say."""
    text = (fee_includes or "").strip().lower()
    if not text:
        return None
    out = set()
    if "hydro" in text or "electric" in text:
        out.add("hydro")
    if "heat" in text:
        out.add("heat")
    if "water" in text:
        out.add("water")
    return out


def home_type(property_type: Optional[str], fee: Optional[float], sqft: Optional[int]) -> str:
    """The type of home the averages are for; without a stated type, a condo (it has a fee) of
    apartment size is taken for an apartment, a bigger one for a townhouse, and anything else
    for a house."""
    from listingtracker.purchaseprice import type_group
    group = type_group(property_type)
    if group in TYPICAL:
        return group
    if fee and fee > 0:
        return "apartment" if (sqft or 0) < 1100 else "townhouse"
    return "detached"


def estimate(snap, city: Optional[str] = "") -> dict:
    """The utilities the buyer would pay themselves each month: {"lines": [(utility, $)], "total",
    "type", "city", "known"} (known: whether the listing says what the fee covers; when it
    doesn't, every utility is counted)."""
    field = lambda name: getattr(snap, name, None)  # noqa: E731 (a partial snapshot leaves some out)
    sqft = field("sqft_max") or field("sqft_min")
    kind = home_type(field("property_type"), field("maintenance_fee"), sqft)
    typical_sqft, base = TYPICAL[kind]
    factors = CITY_FACTORS.get((city or "").strip().lower(), {})
    inc = covered(field("fee_includes"))
    lines = []
    for u in UTILITIES:
        if inc and u in inc:
            continue
        scale = (max(400, min(sqft, 5000)) / typical_sqft) ** SIZE_POWER[u] if sqft else 1.0
        scale = max(0.7, min(scale, 1.6))
        lines.append((u, round(base[u] * scale * factors.get(u, 1.0))))
    return {"lines": lines, "total": sum(v for _, v in lines), "type": kind,
            "city": (city or "").strip() or "Durham", "known": inc is not None}


def describe(est: dict, rental: bool = False) -> str:
    """What the owner pays for utilities, for "Utilities you'd pay: ...": 'about $190/mo: hydro
    $85, heat $60 and water $45 (Oshawa averages for an apartment this size)'."""
    if not est["lines"]:
        return f"none, the {'rent' if rental else 'fee'} covers hydro, heat and water"
    parts = [f"{u} ${v:,}" for u, v in est["lines"]]
    listed = parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " and " + parts[-1]
    kind = {"apartment": "an apartment", "townhouse": "a townhouse", "semi": "a semi",
            "detached": "a house"}[est["type"]]
    note = "" if est["known"] else (f"; the listing doesn't say what the {'rent' if rental else 'fee'} "
                                    "covers, so all are counted")
    return f"about ${est['total']:,}/mo: {listed} ({est['city']} averages for {kind} this size{note})"


def cfg_for(cfg, snap, city: Optional[str] = ""):
    """The finance settings with this home's utilities in its monthly cost."""
    if snap is None:
        return cfg
    return replace(cfg, utilities_monthly=float(estimate(snap, city)["total"]))
