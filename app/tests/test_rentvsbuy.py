"""Buying against renting over the years: the same money to start and to spend each month, with
the home's growth and selling costs, the savings' return, and rent, condo fee and cost increases."""

from dataclasses import replace

import pytest

from listingtracker.finance import FinanceConfig
from listingtracker.rentvsbuy import Assumptions, compare

CFG = FinanceConfig(down_payment_available=150_000, contract_rate=0.0444, amortization_years=30,
                    utilities_monthly=150)
BASE = Assumptions()


def run(a=BASE, rent=1_950, extras=180, price=400_000):
    return compare(price, 550, 3_000, "", CFG, rent, extras, a)


def test_with_nothing_growing_it_is_plain_bookkeeping():
    flat = Assumptions(years=5, home_growth=0, invest_return=0, rent_growth=0, fee_growth=0, cost_growth=0,
                       selling_costs=0)
    r = run(flat)
    b = r["buy"]
    # What comes back from the home, less what went in up front, less how much more buying cost to run
    expected = (400_000 - b["mortgage_left"]) - b["upfront"] - (b["paid"] - r["rent"]["paid"])
    assert r["advantage"] == pytest.approx(expected, abs=2)
    assert b["sale"] == 400_000 and b["selling_costs"] == 0 and r["per_month"] == round(r["advantage"] / 60)


def test_each_assumption_moves_the_answer_the_right_way():
    base = run()["advantage"]
    assert run(replace(BASE, home_growth=0.05))["advantage"] > base  # the home worth more when sold
    assert run(replace(BASE, invest_return=0.07))["advantage"] < base  # the renter's savings earn more
    assert run(replace(BASE, rent_growth=0.06))["advantage"] > base  # rent climbing faster
    assert run(replace(BASE, fee_growth=0.08))["advantage"] < base  # condo fees climbing faster
    assert run(replace(BASE, selling_costs=0.08))["advantage"] < base
    assert run(rent=2_600)["advantage"] > base  # a dearer rental


def test_the_mortgage_owed_falls_over_the_years():
    five, ten = run(replace(BASE, years=5)), run(replace(BASE, years=10))
    assert ten["buy"]["mortgage_left"] < five["buy"]["mortgage_left"] < 400_000
    assert ten["buy"]["sale"] > five["buy"]["sale"]  # 3% a year


def test_the_assumptions_come_from_the_profile_and_read_plainly():
    from listingtracker.profiles import BuyerProfile
    a = Assumptions.from_profile(BuyerProfile(compare_years=7, fee_growth_pct=5, home_growth_pct=-1))
    assert (a.years, a.fee_growth, a.home_growth) == (7, 0.05, -0.01)
    text = a.describe()
    assert "over 7 years" in text and "condo fees 5%" in text and "-1% a year" in text
