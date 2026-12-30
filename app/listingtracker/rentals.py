"""Homes for rent: what one costs a month, whether a landlord would likely take the buyer, and a
value score like the one for homes to buy (higher = better value, 0 to 100).

A rental's list_price is its monthly rent. The tenant pays no condo fee or property tax, so only
the rent, the utilities and tenant insurance count.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from listingtracker.finance import FinanceConfig
from listingtracker.valuescore import _inverse_score, _linear_score, _sqft_mid

TENANT_INSURANCE = 30  # a month
# Landlords usually take a household whose rent is at most this share of its income
RENT_SHARE_OF_INCOME = 0.40

# (best, worst) for the Durham Region rental market
ANCHORS = {
    "rent_psf": (2.00, 3.60),  # monthly rent per sqft
    "monthly": (1_700, 3_200),  # rent, utilities and insurance
    "sqft": (400, 1_200),
    "beds": (0, 3),
}
# (label, attribute, weight); the weights add to 1
COMPONENTS = (
    ("Rent/sqft", "rent_psf_score", 0.35),
    ("Monthly Cost", "monthly_score", 0.30),
    ("Size", "size_score", 0.20),
    ("Bedrooms", "bedroom_score", 0.15),
)


def is_rental(listing) -> bool:
    return getattr(listing, "deal", "sale") == "rent"


def utilities(cfg: FinanceConfig) -> float:
    """The utilities a tenant pays a month: the home's own estimate (utilitycosts.cfg_for) when
    there is one, else the settings' heat and hydro figures."""
    if cfg.utilities_monthly is not None:
        return cfg.utilities_monthly
    return cfg.lender_heat_estimate + cfg.hydro_estimate


def monthly_cost(rent: float, cfg: FinanceConfig) -> float:
    """Rent, utilities and tenant insurance a month."""
    return rent + utilities(cfg) + TENANT_INSURANCE


def qualifies(rent: float, cfg: FinanceConfig) -> Optional[bool]:
    """Whether the rent is at most RENT_SHARE_OF_INCOME of the household's income; None without an
    income."""
    if cfg.annual_income <= 0 or not rent:
        return None
    return rent <= cfg.annual_income / 12 * RENT_SHARE_OF_INCOME


@dataclass
class RentValue:
    rent_psf: Optional[float] = None
    monthly_cost: Optional[float] = None
    score: Optional[float] = None
    rent_psf_score: float = 0
    monthly_score: float = 0
    size_score: float = 0
    bedroom_score: float = 0
    components: list = field(default_factory=list)


def value_metrics(rent: Optional[float], sqft_min: Optional[int], sqft_max: Optional[int],
                  beds: Optional[int], cfg: FinanceConfig) -> RentValue:
    v = RentValue()
    if not rent:
        return v
    sqft = _sqft_mid(sqft_min, sqft_max)
    v.monthly_cost = monthly_cost(rent, cfg)
    v.monthly_score = _linear_score(v.monthly_cost, *ANCHORS["monthly"])
    if sqft:
        v.rent_psf = rent / sqft
        v.rent_psf_score = _linear_score(v.rent_psf, *ANCHORS["rent_psf"])
        v.size_score = _inverse_score(sqft, *ANCHORS["sqft"])
    if beds is not None:
        v.bedroom_score = _inverse_score(beds, *ANCHORS["beds"])
    known = [(attr, weight) for _, attr, weight in COMPONENTS
             if sqft or attr not in ("rent_psf_score", "size_score")]
    weighted = sum(getattr(v, attr) * weight for attr, weight in known) / sum(w for _, w in known)
    # Without the size, scored on what's known, with less confidence
    v.score = round(weighted * (1.0 if sqft else 0.8), 1)
    v.components = [(label, getattr(v, attr), weight) for label, attr, weight in COMPONENTS]
    return v


def value_tab(snap, cfg: FinanceConfig) -> dict:
    """The Value tab for a rental, in the same shape as detailtabs.value."""
    v = value_metrics(snap.list_price, snap.sqft_min, snap.sqft_max, snap.beds, cfg)
    return {
        "score": v.score,
        "metrics": [
            ("Rent / sqft", f"${v.rent_psf:.2f}" if v.rent_psf else "—"),
            ("Monthly all-in", f"${v.monthly_cost:,.0f}" if v.monthly_cost else "—"),
        ],
        "components": v.components,
    }
