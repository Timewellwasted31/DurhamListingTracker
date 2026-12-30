"""Which way home prices and rents have been going (Statistics Canada, and the condo sales the app
recorded), and the best and worst cases for buying they give."""

import io
import json

import pytest

from listingtracker import markettrends as mt
from listingtracker.rentvsbuy import Assumptions

SERIES = {
    "rent_2bed": [["2023-01", 1600.0], ["2024-01", 1700.0], ["2025-01", 1750.0], ["2026-01", 1800.0]],
    "rent_1bed": [["2023-01", 1400.0], ["2024-01", 1500.0], ["2025-01", 1520.0], ["2026-01", 1500.0]],
    "new_homes": [[f"{2022 + m // 12}-{m % 12 + 1:02d}", 120.0 - m * 0.25] for m in range(49)],
}


def test_yearly_rates_from_yearly_and_monthly_points():
    r = mt._rates(SERIES["rent_2bed"], 1)
    assert r["last_year"] == pytest.approx(1800 / 1750 - 1)
    assert r["three_years"] == pytest.approx((1800 / 1600) ** (1 / 3) - 1) == r["long"]
    n = mt._rates(SERIES["new_homes"], 12)
    assert n["last_year"] == pytest.approx(108 / 111 - 1) and n["since"] == "2022"


def test_the_trends_and_the_cases_they_give(monkeypatch):
    monkeypatch.setattr(mt, "condo_resales", lambda: [("2024", 550.0), ("2025", 530.0), ("2026", 510.0)])
    found = mt.trends({"series": SERIES})
    assert [m["label"].split(" (")[0] for m in found["home"]] == ["Durham condo resales", "Oshawa new homes"]
    rent = found["rent"][0]
    assert rent["last_year"] == pytest.approx(((1800 / 1750 - 1) + (1500 / 1520 - 1)) / 2)  # 1 and 2 bedrooms
    cases = mt.scenarios(Assumptions(years=7), found)
    homes = [m[k] for m in found["home"] for k in ("last_year", "three_years", "long") if m.get(k) is not None]
    assert cases["best"].home_growth == round(max(homes), 4) and cases["worst"].home_growth == round(min(homes), 4)
    assert cases["best"].rent_growth > cases["worst"].rent_growth and cases["best"].years == 7  # the rest as set
    assert mt.scenarios(Assumptions(), {"home": found["home"], "rent": []}) is None


def test_answers_in_any_order_are_matched_and_a_failed_read_keeps_the_last(tmp_path, monkeypatch):
    answers = [{"object": {"productId": pid, "coordinate": coord,
                           "vectorDataPoint": [{"refPer": "2026-01-01", "value": i * 10.0}]}}
               for i, (pid, coord, _) in enumerate(reversed(list(mt.SERIES.values())), 1)]
    monkeypatch.setattr(mt.urllib.request, "urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps(answers).encode()))
    path = tmp_path / "t.json"
    assert mt.refresh(path=path) is True
    series = mt.load(path)["series"]
    assert series["new_homes"] == [["2026-01", 10.0]] and series["rent_1bed"] == [["2026-01", 30.0]]

    def fail(*a, **k):
        raise OSError("offline")
    monkeypatch.setattr(mt.urllib.request, "urlopen", fail)
    assert mt.refresh(force=True, path=path) is False and mt.load(path)["series"] == series


def test_the_profile_follows_the_typical_trend_unless_told_not_to(monkeypatch):
    from listingtracker.profiles import BuyerProfile
    found = {"home": [{"label": "H", "source": "t", "last_year": -0.04, "long": 0.02}],
             "rent": [{"label": "R", "source": "t", "last_year": 0.01, "three_years": 0.03, "long": 0.05}]}
    assert mt.typical(found) == pytest.approx((-0.01, 0.03))
    a = Assumptions.from_profile(BuyerProfile(), found)  # trends_online by default
    assert (a.home_growth, a.rent_growth, a.from_trends) == (-0.01, 0.03, True)
    assert "the trends found" in a.describe() and "changing -1% a year" in a.describe()
    own = Assumptions.from_profile(BuyerProfile(trends_online=False, home_growth_pct=3), found)
    assert (own.home_growth, own.from_trends) == (0.03, False)
    assert Assumptions.from_profile(BuyerProfile(), {"home": [], "rent": []}).home_growth == 0.03  # none found
