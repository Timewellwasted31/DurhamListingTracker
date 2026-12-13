"""condos.ca: a listing's details come from its own data on the page (list date, balcony,
exposure, locker, parking, possession, laundry, building age), not from text that may belong to
a similar home further down."""
import json
from datetime import date

from listingtracker.adapters.condos import CondosAdapter

URL = "https://condos.ca/whitby/sailwinds-360-watson-st-west/unit-308-E14246928"
RECORD = {
    "id": 2418284, "mls_number": "E14246928", "status": "Active", "title": "308 - 360 Watson Street W",
    "asking_price": 499900, "brokerage": "Keller Williams Energy Real Estate", "date_available": "Flexible",
    "tax": 4037, "maintenance_fee": "868.00", "exposure": "N", "outdoor_space": "Balcony, Patio",
    "bed_type": "1+1", "bathrooms": 2, "parking_spots": 1, "parking_type": "Underground",
    "locker_type": "Owned", "has_locker": 1, "has_balcony": 1, "sqft_min": 900, "sqft_max": 999,
    "ensuite_laundry": 1, "building_age": "34", "entry_date": "2026-12-01",
}
SIMILAR = '{"exposure":"W","outdoor_space":"None","locker_type":"None","date_available":"60-89 days"}'


def page(record):
    return (f"<html><title>308 - 360 Watson Street W</title><script>{SIMILAR}</script>"
            f'<script>window.__STATE__={{"listing":{{"status":1,"message":"success","data":{json.dumps(record)}}}}}</script></html>')


def test_details_come_from_the_listings_own_data():
    got = CondosAdapter().parse(page(RECORD), url=URL)
    assert got["list_date"] == "2026-12-01"
    assert got["days_on_market"] == (date.today() - date(2026, 12, 1)).days
    assert (got["exposure"], got["outdoor_space"], got["locker"]) == ("N", "Balcony or patio", "Owned")
    assert (got["parking"], got["possession_date"], got["ensuite_laundry"]) == ("1 space, Underground", "Flexible", "Yes")
    assert (got["beds"], got["baths"], got["sqft_min"], got["sqft_max"]) == (1, 2, 900, 999)
    assert (got["list_price"], got["maintenance_fee"], got["taxes_annual"]) == (499900, 868.0, 4037)
    assert got["year_built"] == 1992


def test_no_balcony_locker_or_parking_reads_as_none():
    rec = dict(RECORD, has_balcony=0, outdoor_space=None, has_locker=0, locker_type="None",
               parking_spots=0, bed_type="Studio", building_age="0-5")
    got = CondosAdapter().parse(page(rec), url=URL)
    assert (got["outdoor_space"], got["locker"], got["parking"], got["beds"]) == ("None", "None", "None", 0)
    assert got.get("year_built") is None  # a range gives no year


def test_another_homes_data_is_not_used():
    other = dict(RECORD, mls_number="E99999999", exposure="S", entry_date="2025-01-01")
    got = CondosAdapter().parse(page(other), url=URL)
    assert got.get("list_date") is None and got.get("exposure") != "S"
