"""A listing's value score, monthly cost and whether the buyer qualifies, for a home to buy or
one to rent (rentals), as the lists, the phone's cards and the Offers tab show them."""

from __future__ import annotations

from typing import Optional

from listingtracker.finance import FinanceConfig


def figures(snap, cfg: FinanceConfig, city: str = "", rental: bool = False,
            price: Optional[float] = None) -> dict:
    """{"value": score 0-100 or None, "monthly": all-in a month, "qualifies": True/False/None}.
    price: figures at another price than the listing's (a suggested offer). A sold or rented
    home neither qualifies nor fails to."""
    from listingtracker import rentals
    from listingtracker.finance import monthly_carrying_cost, qualifies
    from listingtracker.lastcheck import can_buy
    from listingtracker.utilitycosts import cfg_for
    from listingtracker.valuescore import compute_value_metrics

    price = price or (snap.list_price if snap else None)
    if not snap or not price:
        return {}
    cfg = cfg_for(cfg, snap, city)
    open_now = can_buy(getattr(snap, "status", None))
    if rental:
        v = rentals.value_metrics(price, snap.sqft_min, snap.sqft_max, snap.beds, cfg)
        return {"value": round(v.score) if v.score is not None else None,
                "monthly": round(rentals.monthly_cost(price, cfg)),
                "qualifies": rentals.qualifies(price, cfg) if open_now else None}
    args = (price, snap.maintenance_fee or 0, snap.taxes_annual or 0, snap.fee_includes or "", cfg)
    score = compute_value_metrics(price, snap.maintenance_fee, snap.taxes_annual, snap.fee_includes or "",
                                  snap.sqft_min, snap.sqft_max, snap.beds, cfg).score
    return {"value": round(score) if score is not None else None,
            "monthly": round(monthly_carrying_cost(*args)),
            "qualifies": qualifies(*args) if cfg.annual_income > 0 and open_now else None}
