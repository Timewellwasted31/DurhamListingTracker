"""Utilities the fee doesn't cover in the monthly cost, and an alike home nearby for far less
setting the suggested offer."""
from listingtracker import detailtabs, utilitycosts
from listingtracker.comparables import nearby
from listingtracker.finance import FinanceConfig, monthly_carrying_cost
from listingtracker.models import Listing, Snapshot, Status


def home(price=400_000, **kw):
    base = dict(status=Status.FOR_SALE, list_price=price, maintenance_fee=500, taxes_annual=3_000,
                beds=2, baths=2, sqft_min=900, sqft_max=999, property_type="Condo Apartment",
                fee_includes="Water, Parking, Building Insurance")
    base.update(kw)
    return Snapshot(**base)


def test_what_the_fee_covers():
    assert utilitycosts.covered("Hydro, Heat, Water, Parking") == {"hydro", "heat", "water"}
    assert utilitycosts.covered("Parking, Building Insurance") == set()
    assert utilitycosts.covered("None") == set()
    assert utilitycosts.covered("") is None


def test_utilities_count_only_what_the_fee_leaves_out():
    est = utilitycosts.estimate(home(), "Whitby")
    assert [u for u, _ in est["lines"]] == ["hydro", "heat"] and est["known"]
    assert est["total"] == sum(v for _, v in est["lines"]) > 0
    everything = utilitycosts.estimate(home(fee_includes=None), "Whitby")
    assert [u for u, _ in everything["lines"]] == ["hydro", "heat", "water"] and not everything["known"]
    assert utilitycosts.estimate(home(fee_includes="Hydro, Heat, Water"), "Whitby")["total"] == 0


def test_bigger_homes_and_hydro_one_cost_more():
    small = utilitycosts.estimate(home(sqft_min=600, sqft_max=699), "Whitby")["total"]
    big = utilitycosts.estimate(home(sqft_min=1400, sqft_max=1499), "Whitby")["total"]
    assert big > small
    house = home(property_type="Detached", maintenance_fee=None, fee_includes=None,
                 sqft_min=1800, sqft_max=1999)
    assert utilitycosts.estimate(house, "Uxbridge")["total"] > utilitycosts.estimate(house, "Whitby")["total"]
    assert utilitycosts.estimate(house, "Oshawa")["total"] < utilitycosts.estimate(house, "Whitby")["total"]
    assert "a house this size" in utilitycosts.describe(utilitycosts.estimate(house, "Oshawa"))


def test_monthly_cost_uses_the_homes_own_utilities():
    cfg = FinanceConfig()
    snap = home(fee_includes=None)
    args = (snap.list_price, snap.maintenance_fee, snap.taxes_annual, "")
    plain = monthly_carrying_cost(*args, cfg)  # the settings' heat and hydro figures
    own = monthly_carrying_cost(*args, utilitycosts.cfg_for(cfg, snap, "Ajax"))
    extra = utilitycosts.estimate(snap, "Ajax")["total"] - (cfg.lender_heat_estimate + cfg.hydro_estimate)
    assert round(own - plain, 2) == round(extra, 2)


def test_how_near_two_listings_are():
    a = Listing(address="221 Ormond Dr", unit="37", city="Oshawa", neighbourhood="Samac")
    assert nearby(a, Listing(address="221 Ormond Drive", unit="12", city="Oshawa")) == "building"
    assert nearby(a, Listing(address="199 Ormond Dr", city="Oshawa")) == "street"
    assert nearby(a, Listing(address="5 Other Rd", city="Oshawa", neighbourhood="samac")) == "neighbourhood"
    assert nearby(a, Listing(address="5 Other Rd", city="Oshawa")) is None
    # a long street crossing into another neighbourhood isn't near
    assert nearby(a, Listing(address="9 Ormond Dr", city="Oshawa", neighbourhood="Downtown")) is None
    assert nearby(a, Listing(address="221 Ormond Dr", city="Whitby")) is None


def comp(snap, where="building", unit="12"):
    return {"snap": snap, "nearby": where, "unit": unit, "address": "221 Ormond Dr", "city": "Oshawa",
            "neighbourhood": None, "group": "apartment", "this_group": "apartment"}


def test_an_alike_home_nearby_for_far_less_sets_the_offer():
    here = home(400_000, parking="1 space")
    there = home(340_000, parking="None")
    anchor = detailtabs.comparable_anchor(400_000, here, [comp(there)])
    assert anchor["value"] == 340_000 + 20_000  # what it asks, plus the parking it lacks
    assert "#12" in anchor["text"] and "has parking it lacks +$20,000" in anchor["text"]
    suggested, factors = detailtabs.offer_factors(400_000, 5, None, here, comps=[comp(there)])
    assert suggested == 360_000
    assert factors[-1]["tone"] == "good" and factors[-1]["effect"] < 0


def test_worse_here_comes_off_and_running_costs_count():
    here = home(400_000, maintenance_fee=700)
    there = home(340_000, maintenance_fee=500)
    diffs = dict(detailtabs.home_differences(here, there, "Oshawa"))
    assert diffs["costs $200/mo more to run (fee, taxes and utilities, over 10 years)"] == -24_000
    assert detailtabs.comparable_anchor(400_000, here, [comp(there)])["value"] == 316_000


def test_only_alike_nearby_homes_asking_far_less_count():
    here = home(400_000)
    assert detailtabs.comparable_anchor(400_000, here, [comp(home(390_000))]) is None  # not far less
    assert detailtabs.comparable_anchor(400_000, here, [comp(home(340_000, beds=3))]) is None
    assert detailtabs.comparable_anchor(400_000, here, [comp(home(340_000), where=None)]) is None
    other_type = comp(home(340_000), where="street")
    other_type["group"] = "townhouse"
    assert detailtabs.comparable_anchor(400_000, here, [other_type]) is None
    assert detailtabs.comparable_anchor(400_000, here, [comp(home(340_000, sqft_min=1300, sqft_max=1399))]) is None


def feature(lat, lon, **props):
    return {"geometry": {"coordinates": [lon, lat]}, "properties": props}


def test_a_listing_spot_needs_its_house_or_a_short_street():
    from listingtracker.listingplaces import pick, pick_nominatim, same_street
    assert same_street(["ormond", "dr"], ["ormond", "dr"])
    assert same_street(["ormond"], ["ormond", "dr"])
    assert not same_street(["simcoe", "st", "n"], ["simcoe", "st", "s"])
    south = feature(43.87, -78.84, housenumber="1740", street="Simcoe Street South", city="Oshawa")
    north = feature(43.95, -78.90, housenumber="1740", street="Simcoe Street North", city="Oshawa")
    assert pick([south], "1740 Simcoe St N", "Oshawa") is None  # the other end of town
    assert pick([south, north], "1740 Simcoe St N", "Oshawa") == (43.95, -78.90)
    long_street = feature(43.9, -78.8, type="street", name="Nash Road", city="Clarington",
                          extent=[-78.85, 43.92, -78.70, 43.90])
    short_street = feature(43.88, -79.13, type="street", name="Gatestone Path", city="Pickering",
                           extent=[-79.134, 43.881, -79.131, 43.880])
    assert pick([long_street], "1661 Nash Rd", "Clarington") is None
    assert pick([short_street], "3009 Gatestone Path", "Pickering") == (43.88, -79.13)
    assert pick([short_street], "3009 Gatestone Path", "Pickering", houses_only=True) is None
    item = {"lat": "43.9143", "lon": "-78.7875", "address": {"house_number": "1661", "road": "Nash Road"}}
    assert pick_nominatim([item], "1661 Nash Rd") == (43.9143, -78.7875)
    assert pick_nominatim([item], "1663 Nash Rd") is None


def test_spots_on_the_map_decide_nearness():
    from listingtracker.listingplaces import key
    a = Listing(address="1 Main St", city="Oshawa", neighbourhood="Samac")
    close = Listing(address="9 Other Rd", city="Oshawa")
    far = Listing(address="5 Main St", city="Oshawa", neighbourhood="Samac")
    spots = {key(a.address, a.city): (43.900, -78.850), key(close.address, close.city): (43.905, -78.850),
             key(far.address, far.city): (43.950, -78.850)}
    assert nearby(a, close, spots) == "near"   # about half a kilometre
    assert nearby(a, far, spots) is None       # same street and neighbourhood, but 5.6 km apart
    assert nearby(a, far) == "street"          # without spots, the address decides
    assert nearby(a, Listing(address="1 Main Street", city="Oshawa"), spots) == "building"
