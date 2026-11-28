from types import SimpleNamespace

import pytest

from listingtracker import lastcheck
from listingtracker.models import Status


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(lastcheck, "DATA_DIR", tmp_path)
    monkeypatch.setattr(lastcheck, "PATH", tmp_path / "last_changes.json")
    return tmp_path


def change(lid, severity, text):
    return SimpleNamespace(listing_id=lid, severity=severity, description=text)


def test_a_check_keeps_each_listings_changes_and_the_worst_of_them(store):
    lastcheck.save([change(1, "info", "Parking: 1 → 2"), change(1, "warning", "Price: down"),
                    change(2, "critical", "Status: FOR_SALE → SOLD")])
    at, found = lastcheck.load()
    assert at
    assert found[1] == {"severity": "warning", "changes": ["Parking: 1 → 2", "Price: down"]}
    assert lastcheck.rank(found[2]) < lastcheck.rank(found[1])
    assert lastcheck.label(found[1]) == "CHANGED"


def test_a_search_marks_the_listings_it_added(store):
    lastcheck.save([], new_ids=[7], job="search")
    _, found = lastcheck.load()
    assert found[7]["new"] and lastcheck.label(found[7]) == "NEW"


def test_each_check_replaces_the_last_but_one_stopped_early_with_nothing_does_not(store):
    lastcheck.save([change(1, "warning", "Price: down")])
    lastcheck.save([], stopped_early=True)
    assert 1 in lastcheck.load()[1]
    lastcheck.save([])
    assert lastcheck.load()[1] == {}


def test_nothing_saved_yet(store):
    assert lastcheck.load() == (None, {})


def test_sold_means_sold_or_sold_conditional():
    assert lastcheck.is_sold(Status.SOLD) and lastcheck.is_sold("SOLD_CONDITIONAL")
    assert not lastcheck.is_sold(Status.FOR_SALE) and not lastcheck.is_sold(Status.TERMINATED)
