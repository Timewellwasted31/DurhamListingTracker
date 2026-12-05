"""condos.ca: a sold listing's page still says Active in its data, so the status comes from the
listing's header; and a listing's photos leave out those of the similar homes on its page."""
from listingtracker.adapters.condos import CondosAdapter
from listingtracker.images import own_pictures


def page(header: str, similar: str = "") -> str:
    data = '{"mls_number":"E13835306","offer":"Sale","status":"Active","asking_price":324900}'
    return (f'<div class="styles___FloatingPanel-sc-i3zaqn-0 Fykgu"><div class="styles___AgentContainer-sc-i3zaqn-8">'
            f'</div><div class="styles___Listing-sc-i3zaqn-1 hfdouG">{header}<div class="styles___BlurCont-sc-qq1hs5-0">'
            f'<h2 class="styles___Title-sc-i3zaqn-2 hHKYfb">42 - 1740 Simcoe Street N</h2></div></div></div>'
            f'{similar}<script>{data}</script>')


SOLD = ('<h2 class="styles___ClosedPrice-sc-i3zaqn-5 iAvciN">Sold<!-- --> for $<div class="styles___BlurCont-sc-qq1hs5-0">'
        '275,000</div></h2>')
CONDITIONAL = '<div class="styles___BlurCont-sc-qq1hs5-0 styles___Price-sc-i3zaqn-4 dOmpPY">Sold Conditional</div>'
FOR_SALE = '<div class="styles___BlurCont-sc-qq1hs5-0 styles___Price-sc-i3zaqn-4 dOmpPY">$324,900</div>'
SIMILAR = '<div class="styles___Price-sc-ka5njm-23 DcnBg"><div>Sold conditional</div></div>'


def status(html):
    return CondosAdapter()._extract_status(html, [])


def test_the_listings_header_decides_its_status():
    assert status(page(SOLD)) == "SOLD"
    assert status(page(CONDITIONAL)) == "SOLD_CONDITIONAL"
    assert status(page(FOR_SALE, similar=SIMILAR)) == "FOR_SALE"  # a similar home's sale isn't this one's
    assert status("<script>{\"listing_status\":\"Sold\"}</script>") == "SOLD"  # no header: as before


def test_photos_of_other_homes_are_left_out():
    own = [f"https://cdn.repliers.io/IMG-E13835306_{i}-l.jpg" for i in range(3)]
    building = "https://shared-s3.property.ca/public/images/buildings/6187/university-towns-1.jpg"
    other = "https://cdn.repliers.io/IMG-E13481982_1.jpg?class=medium"
    assert own_pictures(own + [building, other], "E13835306") == own + [building]
    # a home listed again under a new number keeps its earlier listing's photos
    earlier = [f"https://cdn.strata.ca/IMG-E14119520_{i}.jpg" for i in range(4)]
    assert own_pictures(earlier + [other], "E14205708") == earlier
    assert own_pictures([building], None) == [building]


def test_saving_photos_leaves_out_other_homes(tmp_path, monkeypatch):
    from listingtracker import db
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db, "SEED_URLS", [])
    db.init_db()
    lst = db.add_listing("https://condos.ca/oshawa/x/unit-42-E13835306", "condos.ca")
    lst.mls_number = "E13835306"
    db.update_listing(lst)
    mine = "https://cdn.repliers.io/IMG-E13835306_a-l.jpg"
    theirs = "https://cdn.repliers.io/IMG-E13481982_1.jpg"
    db.save_listing_images(lst.id, [mine, theirs], source="condos.ca")
    assert [r["url"] for r in db.get_listing_images(lst.id)] == [mine]
    with db._connect() as conn:  # one stored before the fix
        conn.execute("INSERT INTO listing_images (listing_id, url, source, position) VALUES (?,?,?,?)",
                     (lst.id, theirs, "condos.ca", 1))
        conn.commit()
    assert db.drop_other_homes_pictures() == 1
    assert [r["url"] for r in db.get_listing_images(lst.id)] == [mine]
