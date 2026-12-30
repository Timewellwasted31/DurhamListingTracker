"""Buying a home against renting one, over a number of years: where the buyer would stand at the
end each way, with the same money to start and the same to spend each month.

Buying: the down payment and closing costs up front, then the mortgage payment (its interest share
falling as it's paid down), the condo fee (rising at its own rate) and the taxes, insurance and
utilities (rising with costs). At the end the home is sold: its value after growth, less selling
costs and what's still owed on the mortgage.
Renting: the money the down payment and closing costs would have taken stays invested; the rent
rises at its own rate, the utilities and insurance with costs.
Each month, whichever costs less invests the difference, so both spend the same. Savings are taken
to grow tax-free (a TFSA or FHSA), as a home lived in sells tax-free.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from listingtracker.finance import (
    FinanceConfig, balance_after, buyer_down_payment, cmhc_insurance_premium, estimated_closing_costs,
    monthly_carrying_cost, monthly_payment,
)


@dataclass
class Assumptions:
    years: int = 5
    home_growth: float = 0.03  # the home's value, a year
    invest_return: float = 0.04  # savings, a year
    rent_growth: float = 0.025  # rent, a year (Ontario's guideline for most older units)
    fee_growth: float = 0.04  # the condo fee, a year
    cost_growth: float = 0.025  # taxes, insurance and utilities, a year
    selling_costs: float = 0.05  # of the sale price: agents, legal, the move
    from_trends: bool = False  # home growth and rent growth are the trends found online

    @classmethod
    def from_profile(cls, profile, found: Optional[dict] = None) -> "Assumptions":
        """The profile's assumptions; with trends_online, home growth and rent growth from the
        trends found (markettrends.typical), when there are any."""
        if not profile:
            return cls()
        a = cls(years=max(1, int(profile.compare_years or 5)), home_growth=profile.home_growth_pct / 100,
                invest_return=profile.invest_return_pct / 100, rent_growth=profile.rent_growth_pct / 100,
                fee_growth=profile.fee_growth_pct / 100, cost_growth=profile.cost_growth_pct / 100,
                selling_costs=profile.selling_cost_pct / 100)
        if getattr(profile, "trends_online", False):
            from listingtracker import markettrends
            typical = markettrends.typical(found)
            if typical:
                a.home_growth, a.rent_growth = round(typical[0], 4), round(typical[1], 4)
                a.from_trends = True
        return a

    def describe(self) -> str:
        pct = lambda f: f"{f * 100:g}%"  # noqa: E731
        trend = " (the trends found, on average)" if self.from_trends else ""
        return (f"over {self.years} years: the home {'gaining' if self.home_growth >= 0 else 'changing'} "
                f"{pct(self.home_growth)} a year{trend} and sold with "
                f"{pct(self.selling_costs)} selling costs; savings earning {pct(self.invest_return)} a year; rent "
                f"rising {pct(self.rent_growth)}, condo fees {pct(self.fee_growth)} and taxes, insurance and "
                f"utilities {pct(self.cost_growth)} a year")


def compare(price: float, maintenance_fee: float, taxes_annual: float, fee_includes: str,
            cfg: FinanceConfig, rent: float, rent_extras: float, a: Assumptions) -> dict:
    """Buying at this price against renting at `rent` a month plus `rent_extras` (the tenant's
    utilities and insurance), starting with cfg.down_payment_available. {"years", "advantage":
    the buyer's net worth less the renter's at the end (above 0: buying comes out ahead),
    "per_month": it spread over the months, "buy": {"upfront", "paid", "sale", "selling_costs",
    "mortgage_left", "equity", "savings"}, "rent": {"paid", "savings"}}."""
    months = a.years * 12
    down = buyer_down_payment(price, cfg)
    upfront = down + estimated_closing_costs(price, down, cfg.first_time_buyer)
    mortgage = price - down + cmhc_insurance_premium(price, down)
    payment = monthly_payment(mortgage, cfg.contract_rate, cfg.amortization_years)
    fee = maintenance_fee or 0
    # Taxes, insurance and utilities: the rest of the monthly cost
    others = monthly_carrying_cost(price, fee, taxes_annual, fee_includes, cfg) - payment - fee
    grow = (1 + a.invest_return) ** (1 / 12)
    start = cfg.down_payment_available
    buyer_savings, renter_savings = max(0.0, start - upfront), start
    buy_paid = rent_paid = 0.0
    for m in range(months):
        y = m // 12
        buy_cost = payment + fee * (1 + a.fee_growth) ** y + others * (1 + a.cost_growth) ** y
        rent_cost = rent * (1 + a.rent_growth) ** y + rent_extras * (1 + a.cost_growth) ** y
        budget = max(buy_cost, rent_cost)
        buyer_savings = buyer_savings * grow + (budget - buy_cost)
        renter_savings = renter_savings * grow + (budget - rent_cost)
        buy_paid += buy_cost
        rent_paid += rent_cost
    sale = price * (1 + a.home_growth) ** a.years
    selling = sale * a.selling_costs
    left = balance_after(mortgage, cfg.contract_rate, cfg.amortization_years, months)
    equity = sale - selling - left
    advantage = equity + buyer_savings - renter_savings
    return {
        "years": a.years, "advantage": round(advantage), "per_month": round(advantage / months),
        "buy": {"upfront": round(upfront), "paid": round(buy_paid), "sale": round(sale),
                "selling_costs": round(selling), "mortgage_left": round(left), "equity": round(equity),
                "savings": round(buyer_savings)},
        "rent": {"paid": round(rent_paid), "savings": round(renter_savings)},
    }
