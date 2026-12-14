"""Opening a suggested offer: its down payment, mortgage, monthly cost and closing figures, with
the down payment it was suggested with (or the least allowed), the same on the phone and the PC."""

import asyncio

import pytest
from fastapi import HTTPException

from listingtracker import api, detailtabs, discussion
from listingtracker.profiles import BuyerProfile, rate_options

from tests.test_discussion import DAD, OWNER, listing, req  # noqa: F401  (fixture)
from tests.test_mortgage_rates import CFG, FIXED, SNAP, VARIABLE
from tests.test_profile_access import home  # noqa: F401  (fixture)


def rows(d):
    return {label: value for label, value, _ in d["rows"]}


def test_the_details_use_the_suggestions_down_payment():
    d = detailtabs.suggestion_details(SNAP, 480_000, 60_000, CFG)
    f = detailtabs.offer_figures(SNAP, 480_000, 60_000, CFG)
    got = rows(d)
    assert got["Offer"] == "$480,000 (96.0% of asking)" and got["Under asking"] == "$20,000"
    assert got["Down payment"] == "$60,000 (12.5%)"
    assert got["Monthly all-in"] == f"${f['monthly_total']:,.0f}/mo"
    assert got["Mortgage payment"] == f"${f['monthly_pi']:,.0f}/mo"
    assert ("Monthly all-in", got["Monthly all-in"], "total") in d["rows"]
    assert d["down_note"] is None and "rates" not in d


def test_without_one_it_takes_the_least_allowed_and_says_so():
    d = detailtabs.suggestion_details(SNAP, 480_000, None, CFG)
    least = detailtabs.down_payment_range(480_000, CFG)[0]
    assert rows(d)["Down payment"].startswith(f"${least:,.0f}")
    assert "least down payment" in d["down_note"]


def test_each_mortgage_rate_gets_a_line():
    rates = rate_options(BuyerProfile(mortgage_rates=[FIXED, VARIABLE]), 0.0429, 25)
    d = detailtabs.suggestion_details(SNAP, 480_000, 60_000, CFG, rates)
    assert len(d["rates"]) == 2 and d["rates"][0].startswith("5-yr fixed 4.29%") and "(main)" in d["rates"][0]
    assert rows(d)["Rate"].startswith("5-yr fixed, 4.29%")


def test_a_suggestion_keeps_its_down_payment_until_its_price_changes(listing):
    asyncio.run(api.set_official_offer(listing, req(OWNER, {"price": 440_000, "down": 50_000})))
    assert discussion.offers(listing)[0]["down"] == 50_000
    asyncio.run(api.set_official_offer(listing, req(OWNER, {"price": 430_000})))  # typed in: price only
    assert discussion.offers(listing)[0]["down"] is None
    for bad in ({"price": 440_000, "down": 500_000}, {"price": 440_000, "down": "lots"},
                {"price": 440_000, "down": -5}):
        with pytest.raises(HTTPException) as e:
            asyncio.run(api.set_my_offer(listing, req(DAD, bad)))
        assert e.value.status_code == 400


def test_the_phone_asks_the_computer_for_them(home):  # noqa: F811
    lid, profile, _ = home
    d = api.offer_suggestion_details(lid, price=440_000, down=60_000)
    assert rows(d)["Down payment"].startswith("$60,000")
    with pytest.raises(HTTPException) as e:
        api.offer_suggestion_details(lid, price=5)
    assert e.value.status_code == 400
