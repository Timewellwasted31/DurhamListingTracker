"""Each listing's number of suggested offers: the box in the corner of its card, and the Offers
sort."""

from listingtracker import api, discussion

from tests.test_profile_access import home  # noqa: F401  (fixture)


def test_every_offer_counts_and_the_latest_is_kept(home):  # noqa: F811
    lid = home[0]
    assert discussion.offer_counts() == {}
    stamp = discussion.suggestions_stamp()
    discussion.set_offer(lid, discussion.OFFICIAL, "Alex", 430_000)
    assert discussion.suggestions_stamp() != stamp  # the Admin's own offer changes the list too
    discussion.set_offer(lid, "d4d", "Dad", 425_000)
    count, latest = discussion.offer_counts()[lid]
    official, others = discussion.offers(lid)
    assert count == 2 and latest == max(o["updated"] for o in [official, *others])


def test_the_card_carries_the_count(home):  # noqa: F811
    lid = home[0]
    card = api.list_listings(role="viewer")["listings"][0]
    assert "offers" not in card
    discussion.set_offer(lid, discussion.OFFICIAL, "Alex", 430_000)
    card = api.list_listings(role="viewer")["listings"][0]
    assert card["offers"] == 1 and card["offer_at"]
