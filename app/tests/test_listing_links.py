"""The same home on other sites: its pages there are remembered as the tracked copy's links, so
"View on" can offer each site."""
from listingtracker import db, savedpages


def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "SEED_URLS", [])
    db.init_db()


def tracked(url, site, mls):
    lst = db.add_listing(url, site)
    lst.mls_number = mls
    db.update_listing(lst)
    return lst


def test_links_list_the_tracked_page_first_then_one_per_site(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    home = tracked("https://condos.ca/oshawa/x/unit-42-E13835306", "condos.ca", "E13835306")
    assert db.listing_links(home.id) == [{"site": "condos.ca", "url": home.url}]
    db.add_listing_link(home.id, "rew.ca", "https://www.rew.ca/properties/42-1740-simcoe")
    db.add_listing_link(home.id, "zolo.ca", "https://www.zolo.ca/oshawa-real-estate/1740-simcoe/42")
    db.add_listing_link(home.id, "zolo.ca", "https://www.zolo.ca/oshawa-real-estate/1740-simcoe/42")  # once
    db.add_listing_link(home.id, "condos.ca", home.url)  # never its own page
    assert [l["site"] for l in db.listing_links(home.id)] == ["condos.ca", "zolo.ca", "rew.ca"]
    assert db.linked_urls() == {"https://www.rew.ca/properties/42-1740-simcoe",
                                "https://www.zolo.ca/oshawa-real-estate/1740-simcoe/42"}
    db.delete_listing(home.id)  # its links go with it
    assert db.linked_urls() == set()


def test_a_copy_giving_way_leaves_its_pages_to_the_kept_one(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    old = tracked("https://www.zolo.ca/oshawa-real-estate/1740-simcoe/42", "zolo.ca", "E13835306")
    db.add_listing_link(old.id, "rew.ca", "https://www.rew.ca/properties/42-1740-simcoe")
    new = tracked("https://condos.ca/oshawa/x/unit-42-E13835306", "condos.ca", "E13835306")
    db.move_listing_links(old.id, new.id)
    db.delete_listing(old.id)
    assert [l["site"] for l in db.listing_links(new.id)] == ["condos.ca", "zolo.ca", "rew.ca"]


def test_copies_turned_away_before_are_read_from_the_logs_once(tmp_path, monkeypatch):
    setup(tmp_path, monkeypatch)
    home = tracked("https://condos.ca/whitby/x/unit-505-E14234908", "condos.ca", "E14234908")
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "tracker-2026-12-05.log").write_text(
        "2026-12-05 10:40:27,651 [INFO] listingtracker.fetcher: https://www.zolo.ca/whitby-real-estate/"
        "711-rossland-road-east/505 is MLS E14234908, already tracked from condos.ca; not added twice\n"
        "2026-12-05 10:40:28,000 [INFO] listingtracker.fetcher: https://www.rew.ca/properties/x is MLS "
        "E99999999, already tracked from condos.ca; not added twice\n", encoding="utf-8")
    assert savedpages.links_from_logs(logs) == 1
    assert [l["site"] for l in db.listing_links(home.id)] == ["condos.ca", "zolo.ca"]
    assert savedpages.links_from_logs(logs) == 0  # only once


def test_a_duplicate_found_by_a_search_becomes_a_link(tmp_path, monkeypatch):
    """fetch_listing turns away a worse site's copy of a tracked home and keeps its page."""
    from listingtracker import fetcher
    from listingtracker.reader import Page
    setup(tmp_path, monkeypatch)
    monkeypatch.setattr(fetcher, "HTML_CACHE_DIR", tmp_path / "html")
    monkeypatch.setattr(fetcher, "_check_robots", lambda *a: True)
    monkeypatch.setattr(fetcher.time, "sleep", lambda s: None)
    home = tracked("https://condos.ca/whitby/x/unit-505-E14234908", "condos.ca", "E14234908")
    copy = db.add_listing("https://www.zolo.ca/whitby-real-estate/711-rossland-road-east/505", "zolo.ca")

    class Reader:
        def get(self, url):
            return Page(url=url, status=200, html="<html>a home</html>")

    class Zolo:
        site_name = "zolo.ca"
        def matches(self, url): return True
        def detect_blocked(self, html): return False
        def extract_images(self, html, url=""): return []
        def parse(self, html, url=""):
            return {"status": "FOR_SALE", "mls_number": "E14234908", "address": "711 Rossland Rd E", "city": "Whitby"}

    assert fetcher.fetch_listing(copy, Reader(), Zolo()) == (None, [])
    assert db.get_listing_by_id(copy.id) is None
    assert db.listing_links(home.id)[1] == {"site": "zolo.ca", "url": copy.url}
