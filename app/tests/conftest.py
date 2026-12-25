"""Shared test setup."""

import pytest


@pytest.fixture(autouse=True)
def no_online_rates(tmp_path, monkeypatch):
    """Tests never read the mortgage rates found online on this computer: none are found."""
    from listingtracker import mortgagerates
    monkeypatch.setattr(mortgagerates, "CACHE_PATH", tmp_path / "mortgage_rates.json")
