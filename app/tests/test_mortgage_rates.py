"""Several mortgage rates in the buyer profile, compared on every listing's Offer tab."""

import asyncio
from datetime import datetime

import pytest
from fastapi import HTTPException

from listingtracker import api, detailtabs
from listingtracker.finance import FinanceConfig, balance_after, monthly_payment
from listingtracker.models import Snapshot, Status
from listingtracker.profiles import BuyerProfile, _dict_to_profile, rate_options

from tests.test_profile_access import home, post  # noqa: F401  (fixture)

FIXED = {"kind": "fixed", "term": 5, "rate": 0.0429, "amortization": 25, "main": True}
VARIABLE = {"kind": "variable", "term": 3, "rate": 0.0395, "amortization": 30, "main": False}


def update(body):
    return asyncio.run(api.update_buyer_profile(post(body), role="admin"))


def test_balance_after_a_term():
    owed = balance_after(400_000, 0.05, 25, 60)
    assert 340_000 < owed < 360_000
    assert balance_after(400_000, 0.05, 25, 300) < 1
    assert balance_after(400_000, 0, 25, 60) == pytest.approx(400_000 - 400_000 / 300 * 60)


def test_with_no_rates_saved_the_rate_in_use_is_the_only_one():
    rates = rate_options(BuyerProfile(), 0.041, 25)
    assert rates == [{"kind": "fixed", "term": 5, "rate": 0.041, "amortization": 25, "main": True}]


def test_the_main_rate_follows_a_change_made_on_the_computer():
    p = BuyerProfile(mortgage_rates=[dict(FIXED), dict(VARIABLE)])
    rates = rate_options(p, 0.05, 20)  # the desktop changed the rate and amortization
    assert rates[0]["rate"] == 0.05 and rates[0]["amortization"] == 20 and rates[0]["main"]
    assert rates[1]["rate"] == 0.0395 and not rates[1]["main"]
    # and a damaged entry is left out rather than breaking the profile
    p = _dict_to_profile({"mortgage_rates": [{"kind": "fixed"}, "junk", dict(VARIABLE)]})
    assert [r["kind"] for r in rate_options(p, 0.05, 25)] == ["variable"]


def test_an_admin_saves_rates_and_the_main_one_sets_the_profiles_rate(home):
    _, profile, saved = home
    out = update({"rates": [dict(FIXED, main=False), dict(VARIABLE, main=True)]})
    assert profile.contract_rate == 0.0395 and profile.amortization_years == 30
    assert [r["kind"] for r in out["rates"]] == ["fixed", "variable"] and out["rates"][1]["main"]
    assert profile in saved


@pytest.mark.parametrize("rates", [
    [], [dict(FIXED, main=False)], [FIXED, dict(VARIABLE, main=True)],
    [dict(FIXED, kind="balloon")], [dict(FIXED, term=0)], [dict(FIXED, term=11)],
    [dict(FIXED, amortization=20)], [dict(FIXED, rate=0.5)], [dict(FIXED, rate="4")],
    [dict(FIXED, term=True)], [FIXED] + [dict(VARIABLE)] * 10, "fixed",
])
def test_rates_out_of_range_are_refused(home, rates):
    _, profile, _ = home
    before = profile.contract_rate
    with pytest.raises(HTTPException) as e:
        update({"rates": rates})
    assert e.value.status_code == 400 and profile.contract_rate == before


SNAP = Snapshot(listing_id=1, fetched_at=datetime.now(), status=Status.FOR_SALE, list_price=500_000,
                maintenance_fee=400, taxes_annual=3_000)
CFG = FinanceConfig(down_payment_available=100_000, contract_rate=0.0429, amortization_years=25)


def test_the_offer_tab_compares_every_rate_and_shows_the_picked_one_in_full():
    rates = rate_options(BuyerProfile(mortgage_rates=[FIXED, VARIABLE]), 0.0429, 25)
    f = detailtabs.offer_figures(SNAP, 480_000, 50_000, CFG, rates)
    assert f["picked"] == 0 and f["rate_pct"] == pytest.approx(4.29)
    fixed, variable = f["rates"]
    assert fixed["monthly_pi"] == pytest.approx(f["monthly_pi"])
    assert variable["monthly_pi"] == pytest.approx(monthly_payment(f["mortgage"], 0.0395, 30))
    assert variable["monthly_pi"] < fixed["monthly_pi"]
    assert variable["monthly_total"] - variable["monthly_pi"] == pytest.approx(
        fixed["monthly_total"] - fixed["monthly_pi"])  # taxes, fees and utilities don't change
    paid = fixed["monthly_pi"] * 60
    assert fixed["term_interest"] == pytest.approx(paid - (f["mortgage"] - fixed["owed_after_term"]))
    # picking the variable rate shows the figures at it; a pick that's gone falls back to main
    g = detailtabs.offer_figures(SNAP, 480_000, 50_000, CFG, rates, pick=1)
    assert g["picked"] == 1 and g["amortization"] == 30 and g["monthly_pi"] == pytest.approx(variable["monthly_pi"])
    assert detailtabs.offer_figures(SNAP, 480_000, 50_000, CFG, rates, pick=7)["picked"] == 0
    # and without rates, the figures are as before
    assert "rates" not in detailtabs.offer_figures(SNAP, 480_000, 50_000, CFG)


def test_every_listing_gets_the_rates_and_the_offer_endpoint_takes_a_pick(home):
    lid, profile, _ = home
    profile.mortgage_rates = [FIXED, VARIABLE]
    tab = api.get_listing(lid, role="peer")["tabs"]["offer"]["figures"]
    assert len(tab["rates"]) == 2
    f = api.offer_figures(lid, offer=440_000, down=60_000, rate=1)
    assert f["picked"] == 1 and f["rates"][1]["kind"] == "variable"
