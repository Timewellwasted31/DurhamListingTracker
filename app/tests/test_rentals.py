"""Homes for rent beside homes to buy: the rent's own costs and value score, the searches that find
rentals, and the Offers tab's best homes and suggested offers for each, by value score."""

from datetime import datetime

import pytest
from dataclasses import replace

from listingtracker import api, discussion, rentals, search
from listingtracker.finance import FinanceConfig
from listingtracker.models import Snapshot, Status
from listingtracker.profiles import BuyerProfile

from tests.test_profile_access import home  # noqa: F401  (fixture)


def test_a_rental_costs_its_rent_utilities_and_insurance():
    cfg = FinanceConfig(annual_income=60_000, utilities_monthly=120)
    assert rentals.monthly_cost(1_900, cfg) == 1_900 + 120 + rentals.TENANT_INSURANCE
    assert rentals.qualifies(2_000, cfg) is True  # 40% of $5,000 a month
    assert rentals.qualifies(2_100, cfg) is False
    assert rentals.qualifies(2_000, FinanceConfig(annual_income=0)) is None


def test_a_cheaper_rent_for_the_space_scores_better():
    cfg = FinanceConfig()
    cheap = rentals.value_metrics(1_900, 850, 950, 2, cfg)
    dear = rentals.value_metrics(2_700, 850, 950, 2, cfg)
    assert 0 < dear.score < cheap.score <= 100
    assert [label for label, _, _ in cheap.components] == ["Rent/sqft", "Monthly Cost", "Size", "Bedrooms"]
    unsized = rentals.value_metrics(1_900, None, None, 2, cfg)
    assert 0 < unsized.score < cheap.score  # scored on what's known, with less confidence


def test_rentals_are_searched_only_for_a_profile_that_rents():
    buyer = BuyerProfile(cities=["oshawa"], property_types=["condo"])
    assert not [s for s in search.build_search_urls(buyer) if s.get("deal") == "rent"]
    renter = BuyerProfile(cities=["oshawa"], property_types=["condo"], pursue_renting=True,
                          monthly_allin_ceiling=2_101, show_buffer_listings=False)
    rent = [s for s in search.build_search_urls(renter) if s.get("deal") == "rent"]
    assert {s["url"].split("?")[0] for s in rent} == {"https://strata.ca/oshawa/condos-for-rent",
                                                      "https://condos.ca/oshawa/condos-for-rent"}
    # Rent up to the most a month all-in, less the utilities and insurance it has to cover too
    expected = 2_101 - renter.lender_heat_estimate - renter.hydro_estimate - rentals.TENANT_INSURANCE
    assert all(s["max_price"] == int(expected) for s in rent) and renter.rent_limit() == expected
    only_renting = BuyerProfile(cities=["oshawa"], pursue_buying=False, pursue_renting=True)
    assert all(s.get("deal") == "rent" for s in search.build_search_urls(only_renting))


def test_a_rental_results_page_link_isnt_taken_for_a_listing():
    html = ('<a href="/oshawa/condos-for-rent?page=2">2</a>'
            '<a href="/oshawa/u-c-tower-2-2545-simcoe-st-n/unit-2315-E14253118">unit</a>')
    assert search.extract_listing_urls_from_html(html, "condos.ca") == [
        "https://condos.ca/oshawa/u-c-tower-2-2545-simcoe-st-n/unit-2315-E14253118"]


@pytest.fixture
def with_rental(home):  # noqa: F811
    from listingtracker import db
    lid, profile, _ = home
    rid = db.add_listing("https://condos.ca/whitby/a-building/unit-7-E1", "condos.ca").id
    db.set_listing_deal(rid, "rent")
    db.add_snapshot(Snapshot(listing_id=rid, fetched_at=datetime.now(), status=Status.FOR_SALE,
                             list_price=2_100, beds=2, baths=1, sqft_min=900))
    db.toggle_favorite(rid)  # a favourite: the rentals the Offers tab sets buying against
    profile.pursue_renting = True
    return lid, rid, profile


def test_a_rental_survives_the_cleanup_and_reads_as_one(with_rental):
    from listingtracker import db
    lid, rid, profile = with_rental
    db.cleanup_bad_listings(after_fetch=True)  # a $2,100 "price" is a rent, not junk
    assert db.get_latest_snapshot(rid).list_price == 2_100
    cards = {c["id"]: c for c in api.list_listings(role="admin")["listings"]}
    assert cards[rid]["deal"] == "rent" and "deal" not in cards[lid]
    assert cards[rid]["monthly"] > 2_100 and cards[rid]["qualifies"] is True  # $95,000 a year
    buyer = api.list_listings(role="admin")["buyer"]
    assert buyer["renting"] is True and buyer["rent_limit"] == round(profile.rent_limit(), -1)
    detail = api.get_listing(rid, role="admin")
    assert "offer" not in detail["tabs"] and "budget" not in detail["tabs"]
    assert detail["tabs"]["rent"]["rent"] == 2_100 and detail["tabs"]["value"]["score"] > 0
    assert detail["affordability"]["max_rent"] == 3_170  # 40% of $95,000 / 12, to $10


def test_the_offers_board_shows_only_offers_ranked_by_value(with_rental):
    lid, rid, profile = with_rental
    profile.pursue_renting = False
    assert [c["offers"] for c in api.offers_board()["categories"]] == [[]]  # no offers: nothing listed
    discussion.set_offer(lid, discussion.OFFICIAL, "Alex", 430_000)
    discussion.set_offer(lid, "d4d", "Dad", 380_000)
    board = {c["deal"]: c for c in api.offers_board()["categories"]}
    assert set(board) == {"sale"} and "best" not in board["sale"]
    offers = board["sale"]["offers"]
    assert [o["offer"]["price"] for o in offers] == [380_000, 430_000]  # the lower price is the better value
    assert offers[0]["value"] > offers[1]["value"] and offers[0]["offer"]["vs_asking"] == -15.6
    assert not any("vs_rentals" in o for o in offers)  # renting isn't looked at


def test_with_both_each_offer_to_buy_is_set_against_a_favourite_rental(with_rental):
    from listingtracker.offersboard import principal_a_month
    lid, rid, profile = with_rental
    discussion.set_offer(lid, discussion.OFFICIAL, "Alex", 430_000)
    board = {c["deal"]: c for c in api.offers_board()["categories"]}
    buy, rent = board["sale"]["offers"][0], board["rent"]["offers"][0]
    assert rent["id"] == rid and "offer" not in rent  # the favourite rental, at its rent
    vs = buy["vs_rentals"][0]
    assert vs["rental"]["id"] == rid and vs["rental"]["rent"] == 2_100
    assert vs["diff"] == buy["monthly"] - rent["monthly"] and vs["principal"] > 0
    assert vs["net"] == vs["diff"] - vs["principal"]
    assert vs["over"]["years"] == 5 and "over 5 years" in board["sale"]["compared"]
    assert vs["over"]["buy"]["sale"] == round(430_000 * 1.03 ** 5)
    assert "best" not in vs["over"]  # no trends read yet: no cases
    cfg = api._buyer()[0]
    assert abs(vs["principal"] - principal_a_month(430_000, cfg)) < 1


def test_the_best_and_worst_cases_follow_the_trends(with_rental, monkeypatch):
    from listingtracker import markettrends
    lid, rid, profile = with_rental
    monkeypatch.setattr(markettrends, "trends", lambda data=None: {
        "home": [{"label": "Homes", "source": "test", "last_year": -0.04, "long": 0.012, "since": "2016"}],
        "rent": [{"label": "Rents", "source": "test", "last_year": 0.006, "long": 0.048, "since": "2017"}]})
    discussion.set_offer(lid, discussion.OFFICIAL, "Alex", 430_000)
    sale = {c["deal"]: c for c in api.offers_board()["categories"]}["sale"]
    over = sale["offers"][0]["vs_rentals"][0]["over"]
    # The profile follows the trends found (their average), so it falls between the two cases
    assert over["best"]["advantage"] > over["advantage"] > over["worst"]["advantage"]
    assert "the trends found" in sale["compared"]
    profile.trends_online = False  # the profile's own 3% a year: above even the best case's +1.2%
    over = {c["deal"]: c for c in api.offers_board()["categories"]}["sale"]["offers"][0]["vs_rentals"][0]["over"]
    assert over["advantage"] > over["best"]["advantage"]
    assert sale["market"]["cases"] == {"best": {"home_growth": 1.2, "rent_growth": 4.8},
                                       "worst": {"home_growth": -4.0, "rent_growth": 0.6}}


def test_the_top_three_buys_are_set_against_the_top_three_rentals(with_rental, monkeypatch):
    from listingtracker import db, offersboard
    from listingtracker.offersboard import TOP
    lid, rid, profile = with_rental
    for i, price in enumerate((430_000, 420_000, 410_000, 400_000)):
        discussion.set_offer(lid, f"p{i}", f"Peer {i}", price)
    discussion.set_offer(lid, "big", "Big", 700_000)  # over the price ceiling: fits worse, so not in the top
    for n, rent in enumerate((1_900, 2_000, 2_050, 3_500)):  # the last is more than a landlord would take
        other = db.add_listing(f"https://condos.ca/whitby/a-building/unit-{n}-X", "condos.ca").id
        db.set_listing_deal(other, "rent")
        db.add_snapshot(Snapshot(listing_id=other, fetched_at=datetime.now(), status=Status.FOR_SALE,
                                 list_price=rent, beds=2, baths=1, sqft_min=900))
        db.toggle_favorite(other)
    profile.monthly_allin_ceiling = 4_000
    board = {c["deal"]: c for c in api.offers_board()["categories"]}
    sale, rent = board["sale"], board["rent"]
    assert sale["total"] == 5 and [h["offer"]["price"] for h in sale["offers"]] == [400_000, 410_000, 420_000]
    assert rent["total"] == 5 and len(rent["offers"]) == TOP
    assert [h["price"] for h in rent["offers"]] == [1_900, 2_000, 2_050]  # by value; the $3,500 one doesn't fit
    for buy in sale["offers"]:  # each top offer against each top rental
        assert [v["rental"]["rent"] for v in buy["vs_rentals"]] == [1_900, 2_000, 2_050]
    monkeypatch.setattr(offersboard, "TOP", 10)  # all of them: the $3,500 rental comes last, and why
    last = {c["deal"]: c for c in api.offers_board()["categories"]}["rent"]["offers"][-1]
    assert last["price"] == 3_500 and last["issues"] == ["A landlord would likely want more income"]


def test_only_favourite_rentals_are_compared(with_rental):
    from listingtracker import db
    lid, rid, profile = with_rental
    discussion.set_offer(lid, discussion.OFFICIAL, "Alex", 430_000)
    db.toggle_favorite(rid)  # no longer a favourite
    board = {c["deal"]: c for c in api.offers_board()["categories"]}
    assert board["rent"]["offers"] == [] and "vs_rentals" not in board["sale"]["offers"][0]
    assert board["sale"]["no_rental"].startswith("Favourite a rental")


def test_a_rental_takes_no_offers(with_rental):
    import asyncio
    from fastapi import HTTPException
    from tests.test_profile_access import post
    lid, rid, profile = with_rental
    with pytest.raises(HTTPException) as e:
        asyncio.run(api.set_official_offer(rid, post({"price": 2_000}), None))
    assert e.value.status_code == 400 and "no offers" in e.value.detail
    discussion.set_offer(rid, "d4d", "Dad", 2_000)  # one made before rentals stopped taking them
    rent = {c["deal"]: c for c in api.offers_board()["categories"]}["rent"]
    assert [h["id"] for h in rent["offers"]] == [rid] and "offer" not in rent["offers"][0]  # not shown


def test_a_rental_over_budget_isnt_compared(with_rental):
    lid, rid, profile = with_rental
    profile.monthly_allin_ceiling = 2_000  # the $2,100 rental is more than that all-in
    discussion.set_offer(lid, discussion.OFFICIAL, "Alex", 430_000)
    board = {c["deal"]: c for c in api.offers_board()["categories"]}
    assert "vs_rentals" not in board["sale"]["offers"][0]


def test_both_kinds_off_is_refused(home):  # noqa: F811
    import asyncio
    from fastapi import HTTPException
    from tests.test_profile_access import post
    with pytest.raises(HTTPException) as e:
        asyncio.run(api.update_buyer_profile(post({"pursue_buying": False, "pursue_renting": False}), role="admin"))
    assert e.value.status_code == 400


def test_offers_are_held_to_every_requirement_in_the_profile():
    from listingtracker.offersboard import fit_issues, requirements
    profile = BuyerProfile(min_sqft=500, min_beds=1, min_baths=1, parking_required=True, laundry_insuite=True,
                           outdoor_space_required=False, monthly_allin_ceiling=2_101, price_ceiling=450_000,
                           fee_per_sqft_reject=1.5, pursue_renting=True)
    good = Snapshot(listing_id=1, list_price=400_000, beds=2, baths=1, sqft_min=800, sqft_max=899,
                    parking="1 space(s), Underground", ensuite_laundry="Yes", maintenance_fee=600)
    assert fit_issues(good, profile, "sale", 390_000, 2_050) == []
    bad = replace(good, beds=0, sqft_min=450, sqft_max=499, parking="None", ensuite_laundry="No",
                  balcony="None", maintenance_fee=900)
    issues = fit_issues(bad, profile, "sale", 470_000, 2_300)
    assert issues == ["450-499 sqft, under your 500 sqft", "A studio, under your 1 bed", "No parking",
                      "No in-suite laundry", "Over your $450,000 price ceiling", "Fee $1.90/sqft, over your $1.50",
                      "$2,300/mo all-in, over your $2,101 most a month"]  # no outdoor space needed
    unsaid = replace(good, parking=None, ensuite_laundry=None)  # a listing that doesn't say isn't marked down
    assert fit_issues(unsaid, profile, "sale", 390_000, 2_000) == []
    # A rental is held to the most a month all-in: its rent, utilities and insurance together
    assert fit_issues(good, profile, "rent", 1_850, 2_080) == []
    assert fit_issues(good, profile, "rent", 1_950, 2_180) == ["$2,180/mo all-in, over your $2,101 most a month"]
    assert requirements(profile) == ("500+ sqft, 1+ bed, 1+ bath, parking, in-suite laundry, at most $2,101/mo "
                                     "all-in, price up to $450,000")


def test_the_compared_rental_must_fit_the_profile(with_rental):
    from listingtracker import db
    lid, rid, profile = with_rental
    discussion.set_offer(lid, discussion.OFFICIAL, "Alex", 430_000)
    profile.parking_required = True
    snap = db.get_latest_snapshot(rid)
    db.add_snapshot(replace(snap, id=None, parking="None"))  # the rental has no parking
    sale = {c["deal"]: c for c in api.offers_board()["categories"]}["sale"]
    assert "vs_rentals" not in sale["offers"][0]  # no rental fits: nothing to compare with
    assert "None of your favourite rentals fits your profile" in sale["no_rental"]
    discussion.set_offer(lid, "d4d", "Dad", 600_000)  # over the price ceiling and the monthly most
    sale = {c["deal"]: c for c in api.offers_board()["categories"]}["sale"]
    over = next(o for o in sale["offers"] if o["offer"]["price"] == 600_000)
    assert any("price ceiling" in i for i in over["issues"]) and any("most a month" in i for i in over["issues"])


def test_a_home_that_qualifies_still_has_to_meet_the_must_haves_and_ceilings():
    # what keeps a home that qualifies out of the Offers tab, without the needs (shown as below them)
    from listingtracker.offersboard import misses
    profile = BuyerProfile(min_sqft=500, min_beds=1, min_baths=1, parking_required=True, laundry_insuite=True,
                           monthly_allin_ceiling=2_101, pursue_renting=True)
    rental = Snapshot(listing_id=1, list_price=1_475, beds=1, baths=1, sqft_min=500, sqft_max=599,
                      parking="1 space", ensuite_laundry="No")
    assert misses(rental, profile, "rent", 1_475, 1_505) == ["No in-suite laundry"]
    assert misses(replace(rental, ensuite_laundry="Yes"), profile, "rent", 1_475, 1_505) == []
    studio = replace(rental, beds=0, ensuite_laundry="Yes", parking="None")
    assert misses(studio, profile, "rent", 1_475, 2_200) == ["No parking", "$2,200/mo all-in, over your $2,101 most a month"]


def test_when_nothing_qualifies_it_suggests_the_least_changes_that_let_homes_in():
    # each home in view held to what it would take; the least change per setting first, with
    # how many homes each lets in; a room or the income can't be changed in the profile
    from listingtracker import qualifyhelp
    profile = BuyerProfile(min_sqft=500, min_beds=2, min_baths=1, parking_required=True, laundry_insuite=True,
                           monthly_allin_ceiling=2_100, pursue_renting=True)
    home = Snapshot(listing_id=1, list_price=1_500, beds=2, baths=1, sqft_min=700, parking="1 space",
                    ensuite_laundry="Yes", status=Status.FOR_SALE)
    one_bed = replace(home, beds=1)
    no_laundry = replace(home, ensuite_laundry="No")
    room = replace(home, portion="Room in a shared home")
    fits = lambda monthly=1_900, qualifies=True: {"monthly": monthly, "qualifies": qualifies}  # noqa: E731
    homes = [qualifyhelp.blocks(one_bed, profile, "rent", fits()),
             qualifyhelp.blocks(one_bed, profile, "rent", fits(2_153)),
             qualifyhelp.blocks(no_laundry, profile, "rent", fits()),
             qualifyhelp.blocks(room, profile, "rent", fits()),
             qualifyhelp.blocks(home, profile, "rent", fits(qualifies=False)),
             qualifyhelp.blocks(replace(home, status=Status.SOLD), profile, "rent", {"monthly": 1_900})]
    assert homes[0] == ({"min_beds": 1}, None) and homes[1] == ({"min_beds": 1, "monthly_allin_ceiling": 2_153}, None)
    assert homes[3][1] == "room" and homes[4] == ({}, "income") and homes[5] is None
    found = qualifyhelp.suggest(homes, profile, can_apply=True)
    shown = [([c["text"] for c in s["changes"]], s["count"], s["apply"]) for s in found["suggestions"]]
    assert shown == [
        (["In-suite laundry: not required"], 1, {"laundry_insuite": False}),
        (["Bedrooms (at least): 1 (now 2)"], 1, {"min_beds": 1}),
        (["Bedrooms (at least): 1 (now 2)", "Most per month, all-in: $2,160 (now $2,100)"], 2,
         {"min_beds": 1, "monthly_allin_ceiling": 2_160.0}),
    ]
    assert found["income"] == 1 and found["considered"] == 5
    # only an Admin's phone saves a change; the fee per sqft is set on the computer
    assert all(s["apply"] is None for s in qualifyhelp.suggest(homes, profile)["suggestions"])
