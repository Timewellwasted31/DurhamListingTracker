"""What each level of shared access sees of the owner's finances, and who may change them."""

import asyncio
import json
from datetime import datetime

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from listingtracker import api
from listingtracker.finance import FinanceConfig
from listingtracker.models import Snapshot, Status
from listingtracker.profiles import BuyerProfile


@pytest.fixture
def home(tmp_path, monkeypatch):
    from listingtracker import db, lastcheck, operations
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "SEED_URLS", [])
    db.init_db()
    lid = db.add_listing("https://strata.ca/whitby/1-main-st-unit-5", "strata.ca").id
    db.add_snapshot(Snapshot(listing_id=lid, fetched_at=datetime.now(), status=Status.FOR_SALE,
                             list_price=450_000, maintenance_fee=500, taxes_annual=3_000, beds=2,
                             baths=1, sqft_min=900))
    monkeypatch.setattr(lastcheck, "load", lambda: (None, {}))
    profile = BuyerProfile(name="Ours", annual_income=95_000, down_payment_available=60_000,
                           price_ceiling=480_000, monthly_allin_ceiling=2_600)
    cfg = FinanceConfig(annual_income=95_000, down_payment_available=60_000)
    monkeypatch.setattr(api, "_buyer", lambda: (cfg, profile))
    saved = []
    monkeypatch.setattr("listingtracker.profiles.save_profile", lambda p: saved.append(p))
    monkeypatch.setattr(operations.operations, "_handler", None)
    monkeypatch.setattr("listingtracker.config.load_config", lambda: {})
    monkeypatch.setattr("listingtracker.config.save_config", lambda c: saved.append(c))
    return lid, profile, saved


FINANCE_WORDS = ("monthly", "qualifies", "max_price", "price_ceiling", "monthly_ceiling",
                 "budget_target", "\"value\"", "\"offer\"", "affordability", "95000", "60000")


def test_a_viewer_sees_listings_but_nothing_of_the_owners_finances(home):
    lid, _, _ = home
    listing = api.list_listings(role="viewer")
    detail = api.get_listing(lid, role="viewer")
    text = json.dumps(listing) + json.dumps(detail, default=str)
    assert listing["listings"][0]["price"] == 450_000
    assert listing["buyer"] == {}
    for word in FINANCE_WORDS:
        assert word not in text, word


def test_a_peer_sees_the_finances_figures(home):
    lid, _, _ = home
    card = api.list_listings(role="peer")["listings"][0]
    assert card["monthly"] > 0 and "qualifies" in card
    detail = api.get_listing(lid, role="peer")
    assert detail["affordability"]["monthly"] > 0
    assert api.get_buyer_profile(role="peer") == {
        "profile": "Ours", "editable": False,
        "fields": {name: getattr(home[1], name) for name, *_ in api.PROFILE_FIELDS},
        "rates": [{"kind": "fixed", "term": 5, "rate": home[1].contract_rate,
                   "amortization": home[1].amortization_years, "main": True}],
        "rate_found": None, "trends_found": None}  # nothing read online in tests (conftest)


def post(body):
    payload = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}
    return Request({"type": "http", "scheme": "https", "method": "POST", "path": "/api/profile",
                    "headers": [(b"content-type", b"application/json")], "query_string": b"",
                    "server": ("pc", 8443), "client": ("8.8.8.8", 5000)}, receive)


def test_an_admin_changes_the_profile_within_limits(home):
    _, profile, saved = home
    out = asyncio.run(api.update_buyer_profile(post({"annual_income": 120_000, "first_time_buyer": True,
                                                     "min_beds": 3}), role="admin"))
    assert out["editable"] and out["fields"]["annual_income"] == 120_000
    assert profile.min_beds == 3 and saved[0] is profile
    assert saved[1]["annual_income"] == 120_000  # the computer's figures follow
    for bad in ({"annual_income": "lots"}, {"contract_rate": 5}, {"min_beds": True},
                {"first_time_buyer": "yes"}):
        with pytest.raises(HTTPException) as e:
            asyncio.run(api.update_buyer_profile(post(bad), role="admin"))
        assert e.value.status_code == 400
    # Fields the phone doesn't edit are left alone, even if sent
    asyncio.run(api.update_buyer_profile(post({"name": "Hacked", "cities": []}), role="admin"))
    assert profile.name == "Ours"


def test_only_admins_change_and_viewers_cant_see_the_profile():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("access_routes", Path(__file__).with_name("test_accesskeys.py"))
    routes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(routes)
    table = routes.needs_by_route()
    assert table[(("GET",), "/api/profile")] == "peer"
    assert table[(("POST",), "/api/profile")] == "admin"
    assert table[(("GET",), "/api/listings/{listing_id}/offer")] == "peer"


def test_a_viewer_sees_nothing_personal(home):
    from listingtracker import db
    lid, _, _ = home
    with db._connect() as conn:
        conn.execute("UPDATE listings SET user_notes = 'Call Dr. Lee about our mortgage' WHERE id = ?", (lid,))
        conn.commit()
    viewer = api.get_listing(lid, role="viewer")
    peer = api.get_listing(lid, role="peer")
    assert "user_notes" not in viewer and "Dr. Lee" not in json.dumps(viewer, default=str)
    assert "commute" not in (viewer.get("tabs") or {})
    assert peer["user_notes"].startswith("Call Dr. Lee")


def test_where_the_owner_lives_and_works_is_not_for_viewers():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("access_routes", Path(__file__).with_name("test_accesskeys.py"))
    routes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(routes)
    t = routes.needs_by_route()
    assert t[(("GET",), "/api/listings/{listing_id}/commute")] == "peer"
    assert t[(("GET",), "/api/profiles")] == "peer"
