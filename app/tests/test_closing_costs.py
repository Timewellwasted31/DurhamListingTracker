"""Closing costs come out of the money for the purchase first: what's left is the most the buyer
can put down, so the money left after closing is never short at that down payment."""

import pytest

from listingtracker import detailtabs
from listingtracker.finance import (
    FinanceConfig, cash_left_after_close, closing_costs, down_payment_required, max_down_payment,
    ontario_land_transfer_tax, qualifies,
)

from tests.test_mortgage_rates import SNAP


@pytest.mark.parametrize("price", [250_000, 450_000, 600_000, 900_000])
@pytest.mark.parametrize("first_time", [False, True])
def test_the_most_down_plus_closing_is_all_the_money(price, first_time):
    cfg = FinanceConfig(down_payment_available=150_000, first_time_buyer=first_time)
    down = max_down_payment(price, cfg)
    assert down + closing_costs(price, down, first_time)["total"] == pytest.approx(150_000)
    assert cash_left_after_close(price, cfg) == pytest.approx(0, abs=0.01)


def test_the_premium_joins_the_mortgage_and_only_its_tax_is_paid_at_closing():
    c = closing_costs(500_000, 50_000)  # 10% down: a 3.1% premium on $450,000
    assert c["cmhc_tax"] == pytest.approx(450_000 * 0.031 * 0.08)
    assert c["total"] == pytest.approx(ontario_land_transfer_tax(500_000) + c["cmhc_tax"] + 2_500)
    assert closing_costs(500_000, 100_000)["cmhc_tax"] == 0  # 20% down: no insurance


def test_a_first_time_buyer_gets_up_to_4000_off_the_land_transfer_tax():
    assert closing_costs(300_000, 60_000, True)["ftb_rebate"] == ontario_land_transfer_tax(300_000)  # all of it
    big = closing_costs(600_000, 120_000, True)
    assert big["ftb_rebate"] == 4_000 and big["total"] == pytest.approx(big["land_transfer_tax"] - 4_000 + 2_500)


def test_short_of_the_least_down_payment_after_closing_doesnt_qualify():
    cfg = FinanceConfig(down_payment_available=30_000, annual_income=500_000)
    assert max_down_payment(600_000, cfg) < down_payment_required(600_000)
    assert not qualifies(600_000, 400, 3_000, "", cfg)
    assert qualifies(400_000, 400, 3_000, "", cfg)


def test_the_offer_tab_shows_closing_costs_and_whats_left():
    cfg = FinanceConfig(down_payment_available=150_000, annual_income=90_000)
    low, high = detailtabs.down_payment_range(480_000, cfg)
    assert high == int(max_down_payment(480_000, cfg))
    f = detailtabs.offer_figures(SNAP, 480_000, 100_000, cfg)
    assert f["cash_after_close"] == pytest.approx(150_000 - 100_000 - f["closing"]["total"])
    details = {label: value for label, value, _ in detailtabs.suggestion_details(SNAP, 480_000, 100_000, cfg)["rows"]}
    assert details["Closing costs"].startswith(f"${f['closing']['total']:,.0f} (land transfer tax")
    assert details["Savings left after closing"] == f"${f['cash_after_close']:,.0f}"
    at_most = {label for label, _, _ in detailtabs.suggestion_details(SNAP, 480_000, high, cfg)["rows"]}
    assert "Savings left after closing" not in at_most and "Short of the money needed" not in at_most
