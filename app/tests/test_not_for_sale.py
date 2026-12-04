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
    assert parsed["list_price"] is None
    assert parsed["status"] == Status.SOLD.value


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
    monkeypatch.setattr(fetcher, "_check_robots", lambda *a: True)
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: None)
    monkeypatch.setattr(fetcher, "delete_listing", deleted.append)
    monkeypatch.setattr(fetcher, "pass_over", passed.append)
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
