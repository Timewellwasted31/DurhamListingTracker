"""The profile's needs (size, bedrooms, bathrooms) held against each listing: a home short of one
is left out of the listings unless asked for; what a listing doesn't say never counts against it."""
from listingtracker.models import Snapshot, Status
from listingtracker.needs import meets, shortfalls, summary
from listingtracker.profiles import BuyerProfile


def home(**kw):
    return Snapshot(listing_id=1, fetched_at="2026-12-05T00:00:00", status=Status.FOR_SALE, **kw)


def profile(**kw):
    p = BuyerProfile(name="Alex")
    p.min_sqft, p.min_beds, p.min_baths = kw.get("sqft", 500), kw.get("beds", 1), kw.get("baths", 1)
    return p


def test_a_home_under_the_minimum_size_falls_short():
    assert shortfalls(home(sqft_min=300, sqft_max=300, beds=1, baths=1), profile()) == ["300 sqft, under your 500 sqft"]
    assert shortfalls(home(sqft_min=0, sqft_max=499, beds=1, baths=1), profile()) == ["499 sqft, under your 500 sqft"]
    assert shortfalls(home(sqft_min=400, sqft_max=499), profile()) == ["400-499 sqft, under your 500 sqft"]
    assert meets(home(sqft_min=400, sqft_max=599, beds=1, baths=1), profile())  # its top end may be enough


def test_bedrooms_and_bathrooms():
    assert shortfalls(home(sqft_max=600, beds=0, baths=1), profile()) == ["A studio, under your 1 bed"]
    assert shortfalls(home(sqft_max=900, beds=1, baths=1), profile(beds=2, baths=2)) == [
        "1 bed, under your 2 beds", "1 bath, under your 2"]


def test_what_a_listing_doesnt_say_never_counts_against_it():
    assert meets(home(), profile())
    assert meets(home(sqft_max=300), profile(sqft=0))  # no minimum set
    assert shortfalls(None, profile()) == [] and shortfalls(home(sqft_max=300), None) == []


def test_the_needs_in_a_few_words():
    assert summary(profile(sqft=500, beds=1, baths=1)) == "500+ sqft, 1+ bed, 1+ bath"
    assert summary(profile(sqft=0, beds=2, baths=0)) == "2+ beds"
    assert summary(None) is None


def test_a_room_in_a_shared_home_falls_short_whatever_its_beds_and_baths():
    # its listing gives the whole home's bedrooms and bathrooms, which the tenant shares
    room = home(sqft_max=1199, beds=1, baths=1, portion="Room in a shared home")
    assert shortfalls(room, profile()) == ["A room in a shared home, not a place of your own"]
    assert meets(home(sqft_max=1199, beds=1, baths=1, portion="Entire Property"), profile())


def test_condos_ca_reads_a_room_for_rent_from_its_ad_or_its_name():
    from listingtracker.adapters.condos import CondosAdapter
    terms = CondosAdapter._rental_terms
    ads = ["Each Room Is Rented Separately. One (1) Room Available.", "Rental For 1Bedroom Only W/Ensuite",
           "* Shared Accommodation * Discover this townhome", "This Lease Is For Bedroom 'A'",
           "Share Open-Concept Kitchen & Living Rm"]
    for ad in ads:
        assert terms({"ad_text": ad}, None)["portion"] == "Room in a shared home", ad
    assert terms({"ad_text": "", "title": "93 (Rm 1) - 1760 Simcoe Street N"}, None)["portion"] == "Room in a shared home"
    whole = ["Both bedrooms are generous, and two full baths work well for roommates or a family.",
             "Large rooms are available for your furniture.", "2 bedroom condo, shared laundry in building"]
    for ad in whole:
        assert "portion" not in terms({"ad_text": ad, "title": "1800 Simcoe Street N"}, None), ad
