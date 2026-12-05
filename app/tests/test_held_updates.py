"""While a check runs, listings already tracked keep showing what they were; what the check found is
written all at once when it ends, without undoing what was done in the meantime."""
import sqlite3

import pytest

from listingtracker import fetcher
from listingtracker.models import Snapshot, Status


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    from listingtracker import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "SEED_URLS", [])
    monkeypatch.setattr(fetcher, "HTML_CACHE_DIR", tmp_path / "html")
    monkeypatch.setattr(fetcher, "_check_robots", lambda *a: True)
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: None)
    db.init_db()
    return db


class Reader:
    def get(self, url):
        from listingtracker.reader import Page
        return Page(url=url, status=200, html="<html>a home</html>")


class Site:
    site_name = "strata.ca"

    def matches(self, url): return True
    def detect_blocked(self, html): return False
    def extract_images(self, html, url=""): return []

    def parse(self, html, url=""):
        return {"status": "FOR_SALE", "list_price": 380_000.0, "address": "1 A St", "city": "Oshawa"}


def listing_with_price(db, url, price):
    lst = db.add_listing(url, "strata.ca")
    db.add_snapshot(Snapshot(listing_id=lst.id, fetched_at="2026-12-01T00:00:00", status=Status.FOR_SALE,
                             list_price=price))
    return lst


def price_seen_elsewhere(db, listing_id):
    """What another reader (the phone, the window) sees right now."""
    con = sqlite3.connect(str(db.DB_PATH))
    try:
        return con.execute("SELECT list_price FROM snapshots WHERE listing_id = ? ORDER BY id DESC LIMIT 1",
                           (listing_id,)).fetchone()[0]
    finally:
        con.close()


def test_a_tracked_listings_update_waits_for_the_end_of_the_check(temp_db):
    db = temp_db
    lst = listing_with_price(db, "https://strata.ca/oshawa/a/unit-1", 400_000.0)
    held = fetcher.Held()
    snap, changes = fetcher.fetch_listing(lst, Reader(), Site(), held=held)
    assert snap.list_price == 380_000 and len(held) == 1
    assert price_seen_elsewhere(db, lst.id) == 400_000  # still as it was
    db.toggle_favorite(lst.id)  # liked while the check runs
    assert held.apply() == 1
    assert price_seen_elsewhere(db, lst.id) == 380_000
    after = db.get_listing_by_url(lst.url)
    assert after.favorited and after.address == "1 A St"  # the like isn't undone
    pages = list((fetcher.HTML_CACHE_DIR).rglob("*.html.gz"))
    assert [p.name for p in pages] == [f"{snap.id}.html.gz"]  # the page is kept under its snapshot


def test_a_new_listings_details_are_saved_straight_away(temp_db):
    db = temp_db
    lst = db.add_listing("https://strata.ca/oshawa/b/unit-2", "strata.ca")
    held = fetcher.Held()
    fetcher.fetch_listing(lst, Reader(), Site(), held=held)
    assert len(held) == 0 and price_seen_elsewhere(db, lst.id) == 380_000


def test_held_updates_land_together(temp_db):
    db = temp_db
    a = listing_with_price(db, "https://strata.ca/oshawa/c/unit-3", 400_000.0)
    b = listing_with_price(db, "https://strata.ca/oshawa/d/unit-4", 410_000.0)
    held = fetcher.Held()
    for lst in (a, b):
        fetcher.fetch_listing(lst, Reader(), Site(), held=held)
    seen_midway = []
    original = db.update_listing_details

    def watching(listing):  # look from outside partway through saving
        seen_midway.append((price_seen_elsewhere(db, a.id), price_seen_elsewhere(db, b.id)))
        original(listing)
    import listingtracker.fetcher as f
    f.update_listing_details = watching
    try:
        held.apply()
    finally:
        f.update_listing_details = original
    assert seen_midway == [(400_000, 410_000)] * 2  # none of it showed until all of it was saved
    assert (price_seen_elsewhere(db, a.id), price_seen_elsewhere(db, b.id)) == (380_000, 380_000)


def test_fetch_all_saves_what_it_held_even_when_stopped(temp_db, monkeypatch):
    db = temp_db
    lst = listing_with_price(db, "https://strata.ca/oshawa/e/unit-5", 400_000.0)
    monkeypatch.setattr(fetcher, "get_adapter_for_url", lambda url: Site())
    monkeypatch.setattr(fetcher, "Reader", lambda urls: _Ctx())
    monkeypatch.setattr(fetcher, "_signed_in_domain", lambda url: False)
    stop = {"now": False}

    def progress(i, total, what):
        stop["now"] = True  # stopped once the first page is under way
    snaps, _ = fetcher.fetch_all([lst], progress_callback=progress, cancel_check=lambda: stop["now"], hold=True)
    assert len(snaps) == 1 and price_seen_elsewhere(db, lst.id) == 380_000


class _Ctx(Reader):
    def __enter__(self): return self
    def __exit__(self, *a): return False
