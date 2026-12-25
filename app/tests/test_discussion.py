"""Comments and suggested offers: who may read, write, change and remove what."""

import asyncio
import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from listingtracker import api, discussion

OWNER = ("admin", "owner", "Alex")
MOM = ("viewer", "m0m", "Mom")
DAD = ("peer", "d4d", "Dad")
SIS = ("peer", "s15", "Sis")
COUSIN = ("admin", "c0z", "Cousin")


@pytest.fixture
def listing(tmp_path, monkeypatch):
    from listingtracker import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "SEED_URLS", [])
    db.init_db()
    return db.add_listing("https://strata.ca/whitby/1-main-st-unit-5", "strata.ca").id


def req(person, body=None):
    payload = json.dumps(body).encode() if body is not None else b""

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}
    r = Request({"type": "http", "scheme": "https", "method": "POST", "path": "/x",
                 "headers": [(b"content-type", b"application/json")], "query_string": b"",
                 "server": ("pc", 8443), "client": ("8.8.8.8", 5000)}, receive)
    r.state.role, r.state.who, r.state.who_name = person
    return r


def run(coro):
    return asyncio.run(coro)


def test_peers_and_admins_comment_everyone_reads(listing):
    run(api.add_comment(listing, req(DAD, {"text": "  Nice view  "})))
    run(api.add_comment(listing, req(OWNER, {"text": "Fees are high"})))
    seen = api.get_comments(listing, req(MOM))
    assert [(c["author"], c["text"]) for c in seen["comments"]] == [("Dad", "Nice view"), ("Alex", "Fees are high")]
    assert not seen["can_write"] and not any(c["can_delete"] for c in seen["comments"])
    with pytest.raises(HTTPException):
        run(api.add_comment(listing, req(DAD, {"text": "   "})))


def test_people_delete_their_own_comments_and_admins_anyones(listing):
    run(api.add_comment(listing, req(DAD, {"text": "mine"})))
    run(api.add_comment(listing, req(SIS, {"text": "hers"})))
    ids = [c["id"] for c in discussion.comments(listing)]
    with pytest.raises(HTTPException) as e:
        api.delete_comment(ids[1], req(DAD))  # not Dad's
    assert e.value.status_code == 403
    api.delete_comment(ids[0], req(DAD))
    api.delete_comment(ids[1], req(OWNER))
    assert discussion.comments(listing) == []


def test_admins_set_the_offer_and_peers_suggest_their_own(listing):
    run(api.set_official_offer(listing, req(OWNER, {"price": 440_000, "note": "Start here"})))
    view = run(api.set_my_offer(listing, req(DAD, {"price": 451_000})))
    assert view["official"]["price"] == 440_000 and view["official"]["author"] == "Alex"
    dad = view["suggestions"][0]
    assert dad["author"] == "Dad" and dad["mine"] and dad["vs_official"] == {"diff": 11_000, "pct": 2.5}
    # another Admin changes it; the comparison follows
    view = run(api.set_official_offer(listing, req(COUSIN, {"price": 451_000})))
    assert view["official"]["author"] == "Cousin" and view["suggestions"][0]["vs_official"]["diff"] == 0
    seen = api.get_offers(listing, req(MOM))
    assert not seen["can_set_official"] and not seen["can_suggest"] and not seen["suggestions"][0]["mine"]
    api.remove_official_offer(listing, req(OWNER))
    view = api.remove_my_offer(listing, req(DAD))
    assert view["official"] is None and view["suggestions"] == []


def test_offers_are_checked(listing):
    for bad in ({"price": "lots"}, {"price": 5}, {"price": True}, {"price": 400_000, "note": 3}):
        with pytest.raises(HTTPException) as e:
            run(api.set_my_offer(listing, req(DAD, bad)))
        assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        run(api.set_my_offer(999_999, req(DAD, {"price": 400_000})))
    assert e.value.status_code == 404


def test_who_may_call_what():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("access_routes", Path(__file__).with_name("test_accesskeys.py"))
    routes = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(routes)
    t = routes.needs_by_route()
    assert t[(("GET",), "/api/listings/{listing_id}/comments")] == "viewer"
    assert t[(("POST",), "/api/listings/{listing_id}/comments")] == "peer"
    assert t[(("DELETE",), "/api/comments/{comment_id}")] == "peer"
    assert t[(("GET",), "/api/listings/{listing_id}/offers")] == "viewer"
    assert t[(("PUT",), "/api/listings/{listing_id}/offers/official")] == "admin"
    assert t[(("DELETE",), "/api/listings/{listing_id}/offers/official")] == "admin"
    assert t[(("PUT",), "/api/listings/{listing_id}/offers/mine")] == "peer"
    assert t[(("GET",), "/api/listings/{listing_id}/offers/details")] == "peer"  # finances


def test_deleting_a_listing_removes_its_comments_and_offers(listing):
    from listingtracker import db
    discussion.add_comment(listing, "d4d", "Dad", "hi")
    discussion.set_offer(listing, "official", "Alex", 400_000)
    db.delete_listing(listing)
    assert discussion.comments(listing) == [] and discussion.offers(listing) == (None, [])


def test_listings_are_marked_with_who_suggested_an_offer(listing):
    stamp = discussion.suggestions_stamp()
    run(api.set_official_offer(listing, req(OWNER, {"price": 440_000})))
    assert discussion.suggested_by() == {}  # the Admin's isn't marked with a name
    assert discussion.suggestions_stamp() != stamp  # but the list's offer count follows it
    stamp = discussion.suggestions_stamp()
    run(api.set_my_offer(listing, req(DAD, {"price": 451_000})))
    run(api.set_my_offer(listing, req(SIS, {"price": 430_000})))
    assert discussion.suggested_by() == {listing: [{"by": "Dad", "price": 451_000}, {"by": "Sis", "price": 430_000}]}
    changed = discussion.suggestions_stamp()
    assert changed != stamp
    run(api.set_my_offer(listing, req(DAD, {"price": 445_000})))
    assert discussion.suggestions_stamp() != changed  # a changed price shows too
