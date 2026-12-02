"""What the maintenance fee covers, as Strata and condos.ca list it."""

from listingtracker import detailtabs
from listingtracker.adapters.condos import CondosAdapter
from listingtracker.adapters.strata import StrataAdapter
from listingtracker.models import Snapshot, Status


def strata_row(label, value):
    return (f'<div><dt><span class="mx-0"><svg></svg></span><span class="font-bold">{label}</span></dt>'
            f'<dd class="m-0 flex"><svg><use href="#check"></use></svg>{value}</dd></div>')


def test_strata_reads_the_inclusions_rows():
    page = "".join(strata_row(k, v) for k, v in [
        ("Maintenance Fees", "$769/mth"), ("Hydro", "Included"), ("Heat", "Included"),
        ("Air Conditioning", "Not Included"), ("Water", "Included"), ("Parking", "Included"),
        ("Building Insurance", "Included"), ("Heat Source", "Electric")])
    assert StrataAdapter._fee_includes(page) == "Hydro, Heat, Water, Parking, Building Insurance"


def test_strata_says_none_when_the_fee_covers_nothing_and_nothing_when_the_page_is_silent():
    page = "".join(strata_row(k, "Not Included") for k in StrataAdapter.INCLUSION_ROWS)
    assert StrataAdapter._fee_includes(page) == "None"
    assert StrataAdapter._fee_includes("<p>The maintenance fee includes utilities, cable and internet.</p>") is None


def test_condos_ca_reads_the_included_list_and_nothing_else():
    item = '<div class="sc-x styles___Amenity-sc-1"><div class="styles___CopyContDiv-sc-1fkg2jz-2 j">{}</div></div>'
    page = ('<p>Parking Included! Heat in Maintenance Fees.</p>'
            '<h3 class="styles___SubSectionTitle">Included in Maintenance Fees</h3><div>'
            + "".join(item.format(x) for x in ["Cable TV", "Heat", "Hydro", "Water"])
            + '</div><h2>Similar Listings</h2><div class="styles___CopyContDiv-sc-1 j">Pool</div>')
    assert CondosAdapter._fee_includes(page) == "Cable TV, Heat, Hydro, Water"
    assert CondosAdapter._fee_includes("<p>Utilities Included in Maintenance Fees!</p>") is None


def test_unknown_inclusions_show_as_unknown_not_as_not_included():
    snap = Snapshot(listing_id=1, status=Status.FOR_SALE, fee_includes=None)
    assert {v for k, v in detailtabs.utilities(snap) if k != "Ensuite Laundry"} == {"—"}
    snap.fee_includes = "Water, Parking"
    u = dict(detailtabs.utilities(snap))
    assert u["Water"] == "Included" and u["Heat"] == "Not Included" and u["Parking"] == "Included"
