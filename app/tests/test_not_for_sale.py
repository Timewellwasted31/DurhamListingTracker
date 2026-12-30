"""Pages that aren't homes for sale (a rented-out unit, a lot) stay out of the listings, and a
listing with a fee but no size still opens."""

import json
from datetime import datetime, timedelta

import pytest

from listingtracker import detailtabs, fetcher
from listingtracker.adapters.strata import StrataAdapter
from listingtracker.models import Listing, Snapshot, Status
from tests.test_site_readers import FakeReader

URL = "https://strata.ca/whitby/340-watson-st-west-the-yacht-club-condos/unit-906"

INCOMES = ('"householdIncomes":[{"name":"$$125,000+","value":28},'
           '{"name":"$$90,000 - $125,000","value":17}]')


def strata_page(ownership: str, price: int, state: str) -> str:
    """A unit's page as strata.ca sends it: the data in a Next.js push, the area's incomes too."""
    rsc = ('51:["$","$L52",null,{"staticProps":{"listing":{"__typename":"Listing","propertyListing":{'
           f'"address":"340 Watson St W","bedroomCount":1,"leaseTerms":null,"listPrice":{price},'
           f'"maintenanceFees":null,"mlsNumber":"E13847390","ownershipPreference":"{ownership}",'
           f'"propertyListingState":"{state}","propertySubType":"Condo Apartment","unit":"906",'
           f'"urlContext":"/whitby/340-watson-st-west-the-yacht-club-condos/unit-906"}}}}}}}}]\n' + INCOMES)
    pushed = json.dumps(rsc)[1:-1]  # as a JavaScript string
    return (f'<html><head><title>340 Watson St W, Whitby | Strata</title></head><body>'
            f'<script>self.__next_f.push([1,"{pushed}"])</script></body></html>')


def test_a_rented_out_unit_is_a_rental_not_a_home_for_125000():
    # Rented for $2,550/mo, so marked SOLD; the incomes chart's "$125,000+" isn't its price
    parsed = StrataAdapter().parse(strata_page("RENT", 2550, "SOLD"), url=URL)
    assert parsed["is_rental"]
    assert parsed["list_price"] == 2550  # the rent it went for
    assert parsed["status"] == Status.SOLD.value


def rental_page(own: dict, others: str = "") -> str:
    """A rental's page: its own listing, then other units' sales (which carry sale prices)."""
    rsc = ('51:["$","$L52",null,{"staticProps":{"listing":' + json.dumps({"__typename": "Listing", **own})
           + '}}]\n' + others)
    pushed = json.dumps(rsc)[1:-1]
    return (f'<html><head><title>46 Donald Fleming Way, Whitby | Strata</title></head><body>'
            f'<script>self.__next_f.push([1,"{pushed}"])</script></body></html>')


def test_a_rental_takes_its_own_rent_not_a_sale_on_its_page():
    # The page also shows the unit's sale ($741,000): the rent is $3,000 a month
    own = {"propertyListing": {
        "address": "46 Donald Fleming Way", "unit": "141", "mlsNumber": "E14273074", "listPrice": 3000,
        "ownershipPreference": "RENT", "propertyListingState": "ACTIVE", "propertySubType": "Condo Townhouse",
        "bedroomCount": 3, "bathroomCount": 3, "sqftSizeLow": 1800, "sqftSizeHigh": 1999, "parkingSpaces": 2,
        "parkingIncluded": True, "includesHeat": False, "includesHydro": False, "includesWater": True,
        "ensuiteLaundry": True, "furnishedString": "No", "leaseTerms": "1 Year",
        "portionOfPropertyForLease": "Entire Property", "possession": "December 22, 2026",
        "rentControlStatus": "NOT_RENT_CONTROLLED", "listDate": "2026-12-22",
        "listPrices": [{"price": 3000, "priceDate": "2026-12-22"}]}}
    sale = ('"listPrice":741000,"bedroomCount":3,"unit":"141","propertyListingState":"SOLD",'
            '"mlsNumber":"E14157746","urlContext":"/whitby/92-100-donald-fleming-way-north/unit-141"')
    url = "https://strata.ca/whitby/92-100-donald-fleming-way-north/mls/e14273074"
    parsed = StrataAdapter().parse(rental_page(own, sale), url=url)
    assert parsed["is_rental"] and parsed["list_price"] == 3000
    assert parsed["status"] == Status.FOR_SALE.value  # for rent
    assert (parsed["furnished"], parsed["lease_term"], parsed["portion"]) == ("No", "1 Year", "Entire Property")
    assert parsed["possession_date"] == "December 22, 2026"
    assert parsed["fee_includes"] == "Water, Parking"
    assert parsed["rent_controlled"] == "No"
    assert parsed["price_history"] == [("2026-12-22", 3000.0)]
    assert parsed["past_sales"] == []


def test_a_house_part_for_rent_is_read_from_its_freehold_listing():
    own = {"propertyListing": None, "freeholdListing": {
        "address": "338 Malaga Ave", "unit": "4", "listPrice": 1950, "ownershipPreference": "RENT",
        "freeholdListingState": "ACTIVE", "type": "Multiplex", "bedroomCount": 2, "sqftSizeLow": 5000,
        "sqftSizeHigh": None, "includesHeat": True, "includesHydro": True, "includesWater": True,
        "portionOfPropertyForLease": "Main Floor,Second Floor", "furnishedString": "No"}}
    parsed = StrataAdapter().parse(rental_page(own), url="https://strata.ca/oshawa/338-malaga-road-l1j1n7/unit-4")
    assert parsed["list_price"] == 1950 and parsed["property_type"] == "Multiplex"
    assert parsed["sqft_min"] is None  # a lone "5000" is no size
    assert parsed["portion"] == "Main Floor, Second Floor"
    assert parsed["fee_includes"] == "Heat, Hydro, Water"


def test_a_rental_shows_what_a_tenant_needs():
    snap = Snapshot(possession_date="Immediately", lease_term="1 Year", furnished="No", portion="Basement",
                    parking="1 space", ensuite_laundry="Yes", fee_includes="None", pets="Restrictions")
    assert detailtabs.rental_facts(snap) == [
        ("Available", "Immediately"), ("Lease", "1 Year"), ("Furnished", "No"), ("Part rented", "Basement"),
        ("Parking", "1 space"), ("Laundry", "In suite"), ("Rent includes", "No utilities"),
        ("Pets", "Restrictions")]
    labels = [label for label, _ in detailtabs.highlights(snap, 3, rental=True)]
    assert labels[:5] == ["Available", "Lease", "Furnished", "Part Rented", "Pets"]
    assert "Building Insurance" not in [label for label, _ in detailtabs.utilities(snap, rental=True)]


def test_a_unit_for_sale_is_not_a_rental():
    parsed = StrataAdapter().parse(strata_page("BUY", 449000, "ACTIVE"), url=URL)
    assert not parsed.get("is_rental")
    assert parsed["list_price"] == 449000
    assert parsed["status"] == Status.FOR_SALE.value


def test_household_incomes_are_never_a_price():
    assert StrataAdapter()._price_from_dom("<p>Incomes: $125,000+ and $90,000 - $125,000</p>") is None
    assert StrataAdapter()._price_from_dom("<p>Asking $449,000</p>") == 449000


@pytest.mark.parametrize("kind, skipped", [
    ("Land/Lot", True), ("Vacant Land", True), ("Parking Space", True), ("Locker", True),
    ("Condo Apartment", False), ("Detached", False), ("Common Element Condo", False),
    ("Att/Row/Twnhouse", False), (None, False),
])
def test_what_is_not_a_home(kind, skipped):
    assert fetcher.not_a_home(kind) is skipped


@pytest.fixture
def quiet_fetch(monkeypatch):
    """fetch_listing with storage and pauses stubbed out; returns what it deleted and passed over."""
    deleted, passed, stored = [], [], []
    rentals = []  # a rental passed over is marked as one
    monkeypatch.setattr(fetcher, "_check_robots", lambda *a: True)
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: None)
    monkeypatch.setattr(fetcher, "delete_listing", deleted.append)
    monkeypatch.setattr(fetcher, "pass_over",
                        lambda url, rental=False: passed.append(url) or (rental and rentals.append(url)))
    monkeypatch.setattr(fetcher, "set_listing_deal", lambda lid, deal: stored.append((lid, deal)))
    monkeypatch.setattr(fetcher, "_passed_rentals", rentals, raising=False)
    monkeypatch.setattr(fetcher, "add_snapshot", lambda snap: stored.append(snap) or 1)
    return deleted, passed, stored


def _fetch(parsed: dict):
    class Site:
        site_name = "rew.ca"
        def matches(self, url): return True
        def detect_blocked(self, html): return False
        def parse(self, html, url=""): return parsed
    listing = Listing(id=40, url="https://www.rew.ca/properties/157-harrisview-street-w-ajax-on", site="rew.ca")
    return listing, fetcher.fetch_listing(listing, FakeReader({listing.url: "x" * 3000}), Site())


def test_a_lot_is_dropped_and_passed_over(quiet_fetch):
    deleted, passed, stored = quiet_fetch
    listing, result = _fetch({"status": "FOR_SALE", "list_price": 399000.0, "address": "157 Harrisview St W",
                              "property_type": "Land/Lot", "beds": 0})
    assert result == (None, [])
    assert deleted == [40] and passed == [listing.url] and stored == []


def test_a_rental_is_dropped_and_passed_over(quiet_fetch):
    deleted, passed, stored = quiet_fetch
    listing, result = _fetch({"is_rental": True, "status": "SOLD", "address": "340 Watson St W"})
    assert result == (None, [])
    assert deleted == [40] and passed == [listing.url] and stored == []
    assert fetcher._passed_rentals == [listing.url]


def test_a_rental_is_kept_as_one_when_the_buyer_rents(quiet_fetch, monkeypatch):
    deleted, passed, stored = quiet_fetch
    monkeypatch.setattr(fetcher, "rentals_wanted", lambda: True)
    listing, (snap, _) = _fetch({"is_rental": True, "status": "FOR_SALE", "list_price": 1900.0,
                                 "taxes_annual": 1900.0, "address": "340 Watson St W"})
    assert deleted == [] and passed == [] and listing.deal == "rent" and (40, "rent") in stored
    assert snap.list_price == 1900 and snap.taxes_annual is None  # a site's "tax" on a rental is the rent


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    from listingtracker import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "SEED_URLS", [])
    db.init_db()
    return db


def test_passed_over_pages_are_remembered_for_a_while(temp_db):
    db = temp_db
    db.pass_over(URL + "/")
    assert db.passed_over() == {db.normalize_url(URL)}
    # A month on, the unit may be for sale again: searches may add it once more
    old = (datetime.utcnow() - timedelta(days=db.PASS_OVER_DAYS + 1)).isoformat()
    db.set_state("passed_over", json.dumps({db.normalize_url(URL): old}))
    assert db.passed_over() == set()
    db.pass_over("https://www.rew.ca/properties/157-harrisview-street-w-ajax-on")
    assert set(json.loads(db.get_state("passed_over"))) == {
        "https://www.rew.ca/properties/157-harrisview-street-w-ajax-on"}  # the stale one is gone


def test_rentals_passed_over_come_back_when_the_buyer_rents(temp_db):
    db = temp_db
    db.pass_over(URL, rental=True)
    db.pass_over("https://www.rew.ca/properties/157-harrisview-street-w-ajax-on")  # a lot
    assert len(db.passed_over()) == 2
    assert db.passed_over(rentals_wanted=True) == {"https://www.rew.ca/properties/157-harrisview-street-w-ajax-on"}


def test_a_fee_without_a_size_still_opens():
    snap = Snapshot(listing_id=1, fetched_at="2026-12-03", maintenance_fee=231.0, list_price=400000.0)
    rows = dict(detailtabs.budget(snap))
    assert rows["Fee Per Sqft"] == "—" and rows["Maintenance Fees"] == "$231/mo"
    snap.sqft_min = snap.sqft_max = 700
    assert dict(detailtabs.budget(snap))["Fee Per Sqft"] == "$0.33"


CONDOS_PAGE = (
    '<script type="application/ld+json">{"@type":"Organization","name":"Condos.ca","address":'
    '{"@type":"PostalAddress","streetAddress":"36 Distillery Lane, Unit 500","addressLocality":"Toronto"}}'
    '</script><script type="application/ld+json">{"@type":"RealEstateListing","about":{"address":'
    '{"@type":"PostalAddress","streetAddress":"209 - 290 Liberty Street N","addressLocality":"Bowmanville"}},'
    '"offers":{"@type":"Offer","price":"539999"}}</script>')


def test_condos_ca_reads_the_home_not_its_own_office():
    from listingtracker.adapters.condos import CondosAdapter
    url = "https://condos.ca/clarington/madison-lane-condos-290-liberty-st-n/unit-209-E12820398"
    parsed = CondosAdapter().parse(CONDOS_PAGE, url=url)
    assert (parsed["unit"], parsed["address"], parsed["city"]) == ("209", "290 Liberty Street N", "Clarington")
    assert parsed["list_price"] == 539999


@pytest.mark.parametrize("status, buyable", [
    ("FOR_SALE", True), ("UNKNOWN", True), ("SOLD", False), ("SOLD_CONDITIONAL", False),
    ("TERMINATED", False), ("EXPIRED", False), ("DELISTED", False), (Status.SOLD, False),
])
def test_only_a_home_on_the_market_can_be_bought(status, buyable):
    from listingtracker.lastcheck import can_buy
    assert can_buy(status) is buyable


def test_a_sold_home_never_qualifies():
    from listingtracker.api import _money
    from listingtracker.finance import FinanceConfig
    cfg = FinanceConfig(annual_income=250000)
    snap = Snapshot(listing_id=1, fetched_at="2026-12-04", list_price=300000.0, status=Status.FOR_SALE.value)
    assert _money(snap, cfg)["qualifies"] is True
    snap.status = Status.SOLD.value
    money = _money(snap, cfg)
    assert money["qualifies"] is None and money["monthly"] > 0  # neither "Qualifies" nor "Doesn't"


PEERS = {"this_ppsf": 334, "avg_ppsf": 393, "peer_count": 53, "city": "Oshawa"}


@pytest.mark.parametrize("disc, text, where", [
    # Cheaper than the others is a minus, and good for the buyer
    (15.0, "\u221215.0% vs similar homes: $334/sqft here, $393/sqft typical (53 in Oshawa)", "below"),
    (-8.8, "+8.8% vs similar homes: $334/sqft here, $393/sqft typical (53 in Oshawa)", "above"),
    (-0.5, "+0.5% vs similar homes: $334/sqft here, $393/sqft typical (53 in Oshawa)", "at"),
])
def test_the_price_against_similar_homes_is_signed_and_says_which_figure_is_which(disc, text, where):
    assert detailtabs.peer_comparison({**PEERS, "discount_pct": disc}) == (text, where)


def test_the_offer_weighs_comparables_the_building_and_the_seller():
    from types import SimpleNamespace
    snap = Snapshot(listing_id=1, fetched_at="2026-12-04", list_price=399888.0, status="FOR_SALE")
    cheaper = SimpleNamespace(list_price=324900.0)
    building = {"vs_building_pct": -16.6, "listing_ppsf": 334, "median_ppsf": 400, "basis": "last 12 months",
                "sold_to_ask": 107.0}
    prices = SimpleNamespace(points=[], forecast=None, bought=("2024-03-04", 602000.0))
    suggested, factors = detailtabs.offer_factors(
        399888.0, 1, {**PEERS, "discount_pct": 15.0}, snap, building=building,
        comps=[{"snap": cheaper}], prices=prices)
    texts = " | ".join(f["text"] for f in factors)
    assert "1 home at least as big for sale for less (the cheapest $324,900, \u221218.8%)" in texts
    assert "+7.0% vs asking" in texts and "\u221216.6% vs what units in this building sold for" in texts
    assert "The seller paid $602,000 (2024), asking \u2212$202,112 (\u221233.6%)" in texts
    # Each says what it means for the buyer, and how far it moved the suggestion
    by_start = {f["text"][:12]: f for f in factors}
    assert by_start["1 home at le"]["tone"] == "good" and by_start["1 home at le"]["effect"] == -5.0
    assert suggested <= 399000  # never over asking, though everything points to full price


def test_without_cheaper_homes_or_a_building_the_offer_still_explains_itself():
    snap = Snapshot(listing_id=1, fetched_at="2026-12-04", list_price=500000.0, status="FOR_SALE",
                    parking="None")
    suggested, factors = detailtabs.offer_factors(500000.0, 60, None, snap)
    assert [f["tone"] for f in factors] == ["good", "bad"]  # stale listing; no parking
    assert factors[1] == {"text": "No parking", "tone": "bad", "effect": -1.5}
    assert suggested == 448000  # 91% for 60 days, less 1.5% for no parking
