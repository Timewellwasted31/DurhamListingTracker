"""The main mortgage rate follows the best rate found online for its type (a 5-year fixed when
none is set), read from wowa.ca's rate table."""

import json

from listingtracker import mortgagerates
from listingtracker.profiles import BuyerProfile, main_rate


def offer(rate, source, posted=False):
    return {"rate": rate, "source": source, "posted": posted, "updated": "2026-12-24T15:20:19-05:00"}


def page(full, lowest=None):
    queries = [{"queryKey": ["/api/backend/mortgage/v2/rates", "ON"], "state": {"data": full}}]
    if lowest is not None:
        queries.append({"queryKey": ["/api/backend/mortgage/v2/rates/lowest_rates_table"],
                        "state": {"data": {"ON": lowest}}})
    data = {"props": {"pageProps": {"dehydratedState": {"queries": queries}}}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


FULL = {
    "5.0": {"fixed": {"insured": [offer(4.49, "B"), offer(4.39, "A"), offer(3.1, "Bank", posted=True)],
                      "insurable": [offer(4.39, "A")], "uninsurable": [offer(4.39, "A"), offer(4.44, "C")]},
            "variable": {"insured": [offer(3.85, "D")]}},
    "7.0": {"fixed": {"uninsurable": [offer(4.69, "E")]}},
    "0.5": {"fixed": {"insured": [offer(6.0, "F")]}},
}


def test_the_lowest_advertised_rate_of_each_type_is_kept():
    rates = mortgagerates.parse(page(FULL))
    assert rates["updated"] == "2026-12-24"
    five = rates["rates"]["5"]
    assert five["fixed"]["insured"] == {"rate": 4.39, "lender": "A"}  # the posted bank rate isn't an offer
    assert five["variable"]["insured"]["rate"] == 3.85 and rates["rates"]["7"]["fixed"]["uninsurable"]["rate"] == 4.69
    assert "0" not in rates["rates"] and mortgagerates.parse("<html></html>") == {}


def test_the_sites_own_pick_wins_where_it_makes_one():
    lowest = {"5": {"fixed": {"uninsurable": {"rate": 4.44, "source": "C"}}}}
    rates = mortgagerates.parse(page(FULL, lowest))
    assert rates["rates"]["5"]["fixed"]["uninsurable"] == {"rate": 4.44, "lender": "C"}


def test_the_buyers_down_payment_and_amortization_pick_the_kind():
    assert mortgagerates.category_for(60_000, 450_000, 25) == "insured"  # under 20% down
    assert mortgagerates.category_for(150_000, 450_000, 25) == "insurable"
    assert mortgagerates.category_for(150_000, 450_000, 30) == "uninsurable"


def test_the_main_rate_follows_the_best_found_for_its_type(tmp_path, monkeypatch):
    monkeypatch.setattr(mortgagerates, "CACHE_PATH", tmp_path / "rates.json")
    profile = BuyerProfile(down_payment_available=150_000, price_ceiling=450_000, amortization_years=30,
                           contract_rate=0.05)
    assert main_rate(profile) == (0.05, None)  # nothing found yet: the typed rate
    (tmp_path / "rates.json").write_text(json.dumps(mortgagerates.parse(page(FULL))), encoding="utf-8")
    rate, found = main_rate(profile)  # no saved rates: a 5-year fixed
    assert rate == 0.0439 and found["lender"] == "A" and found["category"] == "uninsurable"
    assert profile.to_finance_dict()["contract_rate"] == 0.0439
    assert "A, via wowa.ca, Dec 24" in mortgagerates.describe(found)
    profile.mortgage_rates = [{"kind": "variable", "term": 5, "rate": 0.05, "amortization": 30, "main": True}]
    assert main_rate(profile)[0] == 0.0385  # only an insured variable found: better than none
    profile.main_rate_online = False
    assert main_rate(profile) == (0.05, None)


def test_a_failed_read_keeps_the_last_rates(tmp_path, monkeypatch):
    path = tmp_path / "rates.json"
    path.write_text(json.dumps({"rates": {"5": {}}, "fetched": "2000-01-01T00:00:00"}), encoding="utf-8")

    def fail(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(mortgagerates.urllib.request, "urlopen", fail)
    assert mortgagerates.refresh(path=path) is False
    assert json.loads(path.read_text(encoding="utf-8"))["rates"] == {"5": {}}
