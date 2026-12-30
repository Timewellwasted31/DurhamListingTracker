"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def no_online_rates(tmp_path, monkeypatch):
    """Tests never read the mortgage rates found online on this computer: none are found."""
    from listingtracker import mortgagerates
    monkeypatch.setattr(mortgagerates, "CACHE_PATH", tmp_path / "mortgage_rates.json")
    from listingtracker import markettrends  # nor the market trends read online
    monkeypatch.setattr(markettrends, "CACHE_PATH", tmp_path / "market_trends.json")


@pytest.fixture(autouse=True)
def no_rentals_wanted(monkeypatch):
    """Tests don't read this computer's buyer profile to decide whether rentals are kept."""
    monkeypatch.setattr("listingtracker.fetcher.rentals_wanted", lambda: False)
