from listingtracker import detailtabs
from listingtracker.finance import FinanceConfig
from listingtracker.models import Snapshot, Status


def snap(**kw):
    base = dict(listing_id=1, status=Status.FOR_SALE, list_price=449000, maintenance_fee=507,
                taxes_annual=3000, sqft_min=1375, sqft_max=1375, beds=3,
                fee_includes="Heat, Water, Building Insurance", parking="1 space")
    base.update(kw)
    return Snapshot(**base)


def test_utilities_say_what_the_fee_covers():
    u = dict(detailtabs.utilities(snap()))
    assert u["Heat"] == u["Water"] == u["Building Insurance"] == "Included"
    assert u["Hydro"] == "Not Included" and u["Parking"] == "1 space"


def test_the_offer_range_follows_days_on_market_and_peers():
    assert detailtabs.offer_bracket(3, None)[0] == (97, 99)
    assert detailtabs.offer_bracket(200, None)[0] == (75, 85)
    assert detailtabs.offer_bracket(None, None)[0] == (92, 98)
    # priced well above similar listings: the range comes down
    assert detailtabs.offer_bracket(30, {"discount_pct": -15})[0] == (87, 91)


def test_suggested_offer_is_a_round_thousand_and_drops_for_missing_parking():
    with_parking = detailtabs.suggested_offer(449000, 30, None, snap())
    without = detailtabs.suggested_offer(449000, 30, None, snap(parking="None"))
    assert with_parking % 1000 == 0 and without < with_parking


def test_offer_figures_keep_the_down_payment_within_bounds():
    cfg = FinanceConfig()
    s = snap()
    low = detailtabs.offer_figures(s, 430000, 0, cfg)
    assert low["down"] == low["down_min"] > 0
    high = detailtabs.offer_figures(s, 430000, 10**9, cfg)
    assert high["down"] == high["down_max"]
    assert low["savings"] == 19000 and low["monthly_total"] > low["monthly_pi"] > 0


def test_offer_setup_starts_in_the_middle_of_the_range():
    o = detailtabs.offer_setup(snap(), 30, None, FinanceConfig())
    assert o["pct_range"] == (92, 96) and o["default_pct"] == 94
    assert o["default_offer"] == int(449000 * 0.94)


def test_value_lists_every_weighted_part():
    v = detailtabs.value(snap(), FinanceConfig())
    assert abs(sum(w for _, _, w in v["components"]) - 1.0) < 1e-9


def test_clean_field_reads_structured_values():
    assert detailtabs.clean_field('[{"name": "Maintenance fee includes Heat"}]') == "Heat"
    assert detailtabs.sanitize_exposure("West") == "West"
    assert detailtabs.sanitize_exposure("nw") == "NW"  # condos.ca writes "NW"; not "Nw"
