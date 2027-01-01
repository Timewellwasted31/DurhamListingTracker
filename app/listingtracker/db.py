"""SQLite database layer — append-only history."""

from __future__ import annotations

import json
import threading
import sqlite3
import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Optional

from listingtracker.paths import DB_PATH
from listingtracker.models import Listing, Snapshot, Status
from listingtracker.adapters.base import clean_text

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 9
RENTAL_TERMS = ("furnished", "lease_term", "pets", "portion")  # a rental's terms (snapshot columns)

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT NOT NULL UNIQUE,
    site TEXT NOT NULL,
    mls_number TEXT,
    address TEXT NOT NULL DEFAULT '',
    unit TEXT,
    building_name TEXT,
    city TEXT NOT NULL DEFAULT '',
    neighbourhood TEXT,
    date_added TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    favorited INTEGER NOT NULL DEFAULT 0,
    user_notes TEXT NOT NULL DEFAULT '',
    deal TEXT NOT NULL DEFAULT 'sale'
);

CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    fetched_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'UNKNOWN',
    list_price REAL,
    maintenance_fee REAL,
    taxes_annual REAL,
    beds INTEGER,
    baths INTEGER,
    sqft_min INTEGER,
    sqft_max INTEGER,
    parking TEXT,
    locker TEXT,
    balcony TEXT,
    exposure TEXT,
    days_on_market INTEGER,
    site_estimate REAL,
    broker TEXT,
    fee_includes TEXT,
    property_type TEXT,
    year_built INTEGER,
    ensuite_laundry TEXT,
    outdoor_space TEXT,
    possession_date TEXT,
    rent_controlled TEXT,
    furnished TEXT,
    lease_term TEXT,
    pets TEXT,
    portion TEXT,
    power_of_sale INTEGER,
    raw_html_path TEXT,
    parse_errors TEXT
);

CREATE INDEX IF NOT EXISTS idx_snapshots_listing ON snapshots(listing_id, fetched_at DESC);

CREATE TABLE IF NOT EXISTS listing_images (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    url TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT '',
    local_path TEXT,
    position INTEGER NOT NULL DEFAULT 0,
    UNIQUE(listing_id, url)
);

CREATE INDEX IF NOT EXISTS idx_listing_images_listing ON listing_images(listing_id, position);

CREATE TABLE IF NOT EXISTS comparables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    favorite_id INTEGER NOT NULL REFERENCES listings(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    similarity_score REAL NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_checked TEXT,
    predicted_target_date TEXT,
    price_trend_pct_per_month REAL,
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE(favorite_id, listing_id)
);

CREATE INDEX IF NOT EXISTS idx_comparables_favorite ON comparables(favorite_id);

-- The listing site's own record: kind 'listed' holds the date the current listing started,
-- kind 'price' each asking price and the date it took effect. Snapshots only show what we saw.
CREATE TABLE IF NOT EXISTS price_events (
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    kind TEXT NOT NULL,
    event_date TEXT NOT NULL,
    price REAL,
    PRIMARY KEY (listing_id, kind, event_date)
) WITHOUT ROWID;

-- Earlier sales of the same home, as the listing site records them
CREATE TABLE IF NOT EXISTS past_sales (
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    sold_date TEXT NOT NULL,
    sold_price REAL NOT NULL,
    PRIMARY KEY (listing_id, sold_date)
) WITHOUT ROWID;

-- Sales of homes in the area (comparables the listing pages show, and the sale records of their
-- buildings), used to estimate what a seller paid when their own purchase isn't on record
CREATE TABLE IF NOT EXISTS area_sales (
    sale_key TEXT PRIMARY KEY,
    sold_date TEXT NOT NULL,
    sold_price REAL NOT NULL,
    city TEXT,
    address TEXT,
    type TEXT,
    beds INTEGER,
    sqft INTEGER
) WITHOUT ROWID;

-- Sales of units in a building, from strata.ca's building history (read with the user's account).
-- `building` is Strata's page path for it, e.g. "whitby/712-rossland-rd-e-connoisseur-condos".
CREATE TABLE IF NOT EXISTS building_sales (
    building TEXT NOT NULL,
    unit TEXT NOT NULL,
    sold_date TEXT NOT NULL,
    sold_price REAL NOT NULL,
    address TEXT,
    list_price REAL,
    list_date TEXT,
    beds INTEGER,
    beds_plus INTEGER,
    baths INTEGER,
    sqft INTEGER,
    parking INTEGER,
    fee REAL,
    taxes REAL,
    mls TEXT,
    PRIMARY KEY (building, unit, sold_date)
) WITHOUT ROWID;

-- Small facts the app keeps about itself, e.g. which page-reading version filled the data
CREATE TABLE IF NOT EXISTS app_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- What the people the listings are shared with say about a listing (see discussion.py)
CREATE TABLE IF NOT EXISTS listing_comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    author_id TEXT NOT NULL,
    author TEXT NOT NULL,
    text TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_comments_listing ON listing_comments(listing_id);

-- Suggested offers: the one an Admin sets (author_id 'official') and each Peer's own
CREATE TABLE IF NOT EXISTS offer_suggestions (
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    author_id TEXT NOT NULL,
    author TEXT NOT NULL,
    price REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    updated TEXT NOT NULL,
    down REAL,  -- the down payment it was tried with in the Offer tab; NULL when only a price
    PRIMARY KEY (listing_id, author_id)
);

-- The same home on other sites. One copy is tracked (SITE_PREFERENCE); these are the others'
-- pages, so "View on ..." can offer each site
CREATE TABLE IF NOT EXISTS listing_links (
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    site TEXT NOT NULL,
    url TEXT NOT NULL,
    PRIMARY KEY (listing_id, url)
);
"""

# Every table whose rows belong to one listing, as (table, column), children before `listings`
_LISTING_CHILDREN = (
    ("snapshots", "listing_id"),
    ("listing_images", "listing_id"),
    ("price_events", "listing_id"),
    ("past_sales", "listing_id"),
    ("comparables", "listing_id"),
    ("comparables", "favorite_id"),
    ("listing_comments", "listing_id"),
    ("offer_suggestions", "listing_id"),
    ("listing_links", "listing_id"),
)

SEED_URLS = [
    "https://strata.ca/pickering/1210-radom-st-the-bayshore-condominiums",
    "https://strata.ca/whitby/711-rossland-rd-e-the-waldorf-condos",
]


def get_connection() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    return conn


class _HeldConnection(sqlite3.Connection):
    """A connection whose writes are committed together: each write's own commit() waits."""
    def commit(self):
        pass


_held = threading.local()


@contextmanager
def one_transaction():
    """Every write on this thread inside the block lands in one transaction, so other readers
    (the window, the phone) see all of it at once or none of it."""
    if getattr(_held, "conn", None) is not None:
        yield  # already inside one
        return
    conn = sqlite3.connect(str(DB_PATH), factory=_HeldConnection, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.row_factory = sqlite3.Row
    _held.conn = conn
    try:
        yield
        sqlite3.Connection.commit(conn)
    except BaseException:
        conn.rollback()
        raise
    finally:
        _held.conn = None
        conn.close()


@contextmanager
def _connect():
    held = getattr(_held, "conn", None)
    if held is not None:
        yield held
        return
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(SCHEMA_SQL)

        row = conn.execute(
            "SELECT version FROM schema_version LIMIT 1"
        ).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO schema_version (version) VALUES (?)",
                (SCHEMA_VERSION,),
            )
            conn.commit()
            logger.info("Database initialized at version %d", SCHEMA_VERSION)
            _seed_listings(conn)
        else:
            current = row["version"]
            logger.info("Database at version %d", current)
            if current < 2:
                _migrate_v1_to_v2(conn)
                conn.execute("UPDATE schema_version SET version = 2")
                conn.commit()
                logger.info("Migrated database to version 2")
                current = 2
            if current < 3:
                _migrate_v2_to_v3(conn)
                conn.execute("UPDATE schema_version SET version = 3")
                conn.commit()
                logger.info("Migrated database to version 3")
                current = 3
            if current < 4:
                _migrate_v3_to_v4(conn)
                conn.execute("UPDATE schema_version SET version = 4")
                conn.commit()
                logger.info("Migrated database to version 4")
                current = 4
            if current < 5:
                _migrate_v4_to_v5(conn)
                conn.execute("UPDATE schema_version SET version = 5")
                conn.commit()
                logger.info("Migrated database to version 5")
                current = 5
            if current < 6:
                _migrate_v5_to_v6(conn)
                conn.execute("UPDATE schema_version SET version = 6")
                conn.commit()
                logger.info("Migrated database to version 6")
                current = 6
            if current < 7:
                _migrate_v6_to_v7(conn)
                conn.execute("UPDATE schema_version SET version = 7")
                conn.commit()
                logger.info("Migrated database to version 7")
                current = 7
            if current < 8:
                _migrate_v7_to_v8(conn)
                conn.execute("UPDATE schema_version SET version = 8")
                conn.commit()
                logger.info("Migrated database to version 8")
                current = 8
            if current < 9:
                _migrate_v8_to_v9(conn)
                conn.execute("UPDATE schema_version SET version = 9")
                conn.commit()
                logger.info("Migrated database to version 9")


def _migrate_v1_to_v2(conn: sqlite3.Connection) -> None:
    existing = {r[1] for r in conn.execute("PRAGMA table_info(snapshots)").fetchall()}
    for col, coltype in [("property_type", "TEXT"), ("year_built", "INTEGER"),
                         ("ensuite_laundry", "TEXT"), ("outdoor_space", "TEXT"),
                         ("possession_date", "TEXT"), ("rent_controlled", "TEXT")]:
        if col not in existing:
            conn.execute(f"ALTER TABLE snapshots ADD COLUMN {col} {coltype}")
    conn.commit()


def _migrate_v2_to_v3(conn: sqlite3.Connection) -> None:
    existing = {r[1] for r in conn.execute("PRAGMA table_info(snapshots)").fetchall()}
    if "power_of_sale" not in existing:
        conn.execute("ALTER TABLE snapshots ADD COLUMN power_of_sale INTEGER")
    conn.commit()


def _migrate_v3_to_v4(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS listing_images (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            listing_id INTEGER NOT NULL REFERENCES listings(id),
            url TEXT NOT NULL,
            source TEXT NOT NULL DEFAULT '',
            local_path TEXT,
            position INTEGER NOT NULL DEFAULT 0,
            UNIQUE(listing_id, url)
        );
        CREATE INDEX IF NOT EXISTS idx_listing_images_listing
            ON listing_images(listing_id, position);
    """)
    conn.commit()


def _migrate_v4_to_v5(conn: sqlite3.Connection) -> None:
    existing = {r[1] for r in conn.execute("PRAGMA table_info(listings)").fetchall()}
    if "favorited" not in existing:
        conn.execute("ALTER TABLE listings ADD COLUMN favorited INTEGER NOT NULL DEFAULT 0")
    conn.commit()


def _migrate_v5_to_v6(conn: sqlite3.Connection) -> None:
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS comparables (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            favorite_id INTEGER NOT NULL REFERENCES listings(id),
            listing_id INTEGER NOT NULL REFERENCES listings(id),
            similarity_score REAL NOT NULL DEFAULT 0,
            first_seen TEXT NOT NULL,
            last_checked TEXT,
            predicted_target_date TEXT,
            price_trend_pct_per_month REAL,
            notes TEXT NOT NULL DEFAULT '',
            UNIQUE(favorite_id, listing_id)
        );
        CREATE INDEX IF NOT EXISTS idx_comparables_favorite ON comparables(favorite_id);
    """)
    conn.commit()


def _migrate_v7_to_v8(conn: sqlite3.Connection) -> None:
    """A listing is a home for sale or one for rent (rentals are tracked when the profile rents)."""
    existing = {r[1] for r in conn.execute("PRAGMA table_info(listings)").fetchall()}
    if "deal" not in existing:
        conn.execute("ALTER TABLE listings ADD COLUMN deal TEXT NOT NULL DEFAULT 'sale'")


def _migrate_v8_to_v9(conn: sqlite3.Connection) -> None:
    """A rental's terms: furnished, the lease, pets, and the part of the house that's rented."""
    existing = {r[1] for r in conn.execute("PRAGMA table_info(snapshots)").fetchall()}
    for col in RENTAL_TERMS:
        if col not in existing:
            conn.execute(f"ALTER TABLE snapshots ADD COLUMN {col} TEXT")


def _migrate_v6_to_v7(conn: sqlite3.Connection) -> None:
    """A suggested offer keeps the down payment it was tried with."""
    existing = {r[1] for r in conn.execute("PRAGMA table_info(offer_suggestions)").fetchall()}
    if "down" not in existing:
        conn.execute("ALTER TABLE offer_suggestions ADD COLUMN down REAL")
    conn.commit()


def _seed_listings(conn: sqlite3.Connection) -> None:
    now = datetime.utcnow().isoformat()
    for url in SEED_URLS:
        site = "strata.ca"
        existing = conn.execute(
            "SELECT id FROM listings WHERE url = ?", (url,)
        ).fetchone()
        if existing is None:
            conn.execute(
                "INSERT INTO listings (url, site, address, city, date_added) "
                "VALUES (?, ?, '', '', ?)",
                (url, site, now),
            )
            logger.info("Seeded listing: %s", url)
    conn.commit()


def add_listing(url: str, site: str) -> Optional[Listing]:
    url = normalize_url(url)
    with _connect() as conn:
        now = datetime.utcnow().isoformat()
        cursor = conn.execute(
            "INSERT OR IGNORE INTO listings (url, site, address, city, date_added) "
            "VALUES (?, ?, '', '', ?)",
            (url, site, now),
        )
        conn.commit()
        if cursor.lastrowid == 0 or cursor.rowcount == 0:
            return None
        listing = Listing(
            id=cursor.lastrowid,
            url=url,
            site=site,
            date_added=datetime.fromisoformat(now),
        )
        return listing


def get_all_listings(active_only: bool = True) -> list[Listing]:
    with _connect() as conn:
        query = "SELECT * FROM listings"
        if active_only:
            query += " WHERE active = 1"
        query += " ORDER BY date_added DESC"
        rows = conn.execute(query).fetchall()
        return [_row_to_listing(r) for r in rows]


def get_listing_by_id(listing_id: int) -> Optional[Listing]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        return _row_to_listing(row) if row else None


def get_listing_by_url(url: str) -> Optional[Listing]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM listings WHERE url = ?", (url,)
        ).fetchone()
        return _row_to_listing(row) if row else None


def update_listing_details(listing: Listing) -> None:
    """Save what a listing's page says about it (address, unit, building, city, neighbourhood, MLS),
    leaving what the user set (favourite, notes) as it is now."""
    with _connect() as conn:
        conn.execute(
            "UPDATE listings SET mls_number=?, address=?, unit=?, building_name=?, city=?, "
            "neighbourhood=? WHERE id=?",
            (listing.mls_number, listing.address, listing.unit, listing.building_name,
             listing.city, listing.neighbourhood, listing.id))
        conn.commit()


def set_listing_active(listing_id: int, active: bool) -> None:
    with _connect() as conn:
        conn.execute("UPDATE listings SET active=? WHERE id=?", (1 if active else 0, listing_id))
        conn.commit()


def update_listing(listing: Listing) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE listings SET mls_number=?, address=?, unit=?, "
            "building_name=?, city=?, neighbourhood=?, active=?, favorited=?, user_notes=? "
            "WHERE id=?",
            (
                listing.mls_number,
                listing.address,
                listing.unit,
                listing.building_name,
                listing.city,
                listing.neighbourhood,
                1 if listing.active else 0,
                1 if listing.favorited else 0,
                listing.user_notes,
                listing.id,
            ),
        )
        conn.commit()


def toggle_favorite(listing_id: int) -> bool:
    """Toggle the favorited flag. Returns the new state."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT favorited FROM listings WHERE id = ?", (listing_id,)
        ).fetchone()
        if not row:
            return False
        new_val = 0 if row["favorited"] else 1
        conn.execute(
            "UPDATE listings SET favorited = ? WHERE id = ?", (new_val, listing_id)
        )
        conn.commit()
        return bool(new_val)


def get_favorited_listings() -> list[Listing]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM listings WHERE favorited = 1 AND active = 1"
        ).fetchall()
        return [_row_to_listing(r) for r in rows]


def add_snapshot(snapshot: Snapshot) -> int:
    with _connect() as conn:
        cursor = conn.execute(
            "INSERT INTO snapshots "
            "(listing_id, fetched_at, status, list_price, maintenance_fee, "
            "taxes_annual, beds, baths, sqft_min, sqft_max, parking, locker, "
            "balcony, exposure, days_on_market, site_estimate, broker, "
            "fee_includes, property_type, year_built, ensuite_laundry, outdoor_space, "
            "possession_date, rent_controlled, furnished, lease_term, pets, portion, "
            "power_of_sale, raw_html_path, parse_errors) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                snapshot.listing_id,
                snapshot.fetched_at or datetime.utcnow().isoformat(),
                snapshot.status.value,
                snapshot.list_price,
                snapshot.maintenance_fee,
                snapshot.taxes_annual,
                snapshot.beds,
                snapshot.baths,
                snapshot.sqft_min,
                snapshot.sqft_max,
                snapshot.parking,
                snapshot.locker,
                snapshot.balcony,
                snapshot.exposure,
                snapshot.days_on_market,
                snapshot.site_estimate,
                snapshot.broker,
                snapshot.fee_includes,
                snapshot.property_type,
                snapshot.year_built,
                snapshot.ensuite_laundry,
                snapshot.outdoor_space,
                snapshot.possession_date,
                snapshot.rent_controlled,
                snapshot.furnished,
                snapshot.lease_term,
                snapshot.pets,
                snapshot.portion,
                1 if snapshot.power_of_sale else (0 if snapshot.power_of_sale is False else None),
                snapshot.raw_html_path,
                snapshot.parse_errors,
            ),
        )
        conn.commit()
        return cursor.lastrowid


_UPDATABLE_SNAPSHOT_FIELDS = {
    "list_price", "maintenance_fee", "taxes_annual", "beds", "baths",
    "sqft_min", "sqft_max", "parking", "locker", "balcony", "exposure",
    "days_on_market", "site_estimate", "broker", "fee_includes",
    "property_type", "year_built", "ensuite_laundry", "outdoor_space",
    "possession_date", "rent_controlled", "furnished", "lease_term", "pets", "portion",
}


def update_snapshot_fields(snapshot_id: int, fields: dict) -> None:
    """Update specific fields on an existing snapshot."""
    updates = {k: v for k, v in fields.items() if k in _UPDATABLE_SNAPSHOT_FIELDS}
    if not updates:
        return
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [snapshot_id]
    with _connect() as conn:
        conn.execute(f"UPDATE snapshots SET {set_clause} WHERE id = ?", values)
        conn.commit()


def get_latest_snapshot(listing_id: int) -> Optional[Snapshot]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM snapshots WHERE listing_id = ? "
            "ORDER BY fetched_at DESC LIMIT 1",
            (listing_id,),
        ).fetchone()
        return _row_to_snapshot(row) if row else None


def set_snapshot_status(snapshot_id: int, status: str) -> None:
    """Correct a check's status, when its saved page is read better than it was then."""
    with _connect() as conn:
        conn.execute("UPDATE snapshots SET status = ? WHERE id = ?", (status, snapshot_id))
        conn.commit()


def get_all_latest_snapshots() -> dict[int, Snapshot]:
    """Return {listing_id: latest_snapshot} for all listings in one query."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT s.* FROM snapshots s "
            "INNER JOIN ("
            "  SELECT listing_id, MAX(fetched_at) AS max_ts "
            "  FROM snapshots GROUP BY listing_id"
            ") latest ON s.listing_id = latest.listing_id "
            "AND s.fetched_at = latest.max_ts"
        ).fetchall()
        return {r["listing_id"]: _row_to_snapshot(r) for r in rows}


def get_previous_snapshot(listing_id: int) -> Optional[Snapshot]:
    with _connect() as conn:
        row = conn.execute(
            "SELECT * FROM snapshots WHERE listing_id = ? "
            "ORDER BY fetched_at DESC LIMIT 1 OFFSET 1",
            (listing_id,),
        ).fetchone()
        return _row_to_snapshot(row) if row else None


def get_snapshots_for_listing(listing_id: int) -> list[Snapshot]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM snapshots WHERE listing_id = ? "
            "ORDER BY fetched_at ASC",
            (listing_id,),
        ).fetchall()
        return [_row_to_snapshot(r) for r in rows]


def get_peer_stats(
    listing_id: int,
    city: str = "",
    beds: int = 0,
    list_price: float = 0,
    sqft: int = 0,
) -> dict:
    """Return price-per-sqft stats for peer listings (same beds, same city, FOR_SALE).

    When city/beds/list_price/sqft are provided, they're used directly instead of
    re-querying the DB for data the caller already has.
    """
    with _connect() as conn:
        if not city or not beds or not list_price or not sqft:
            row = conn.execute(
                "SELECT l.city FROM listings l WHERE l.id = ?", (listing_id,)
            ).fetchone()
            if not row:
                return {}
            city = city or row["city"]
            if not beds or not list_price or not sqft:
                snap = get_latest_snapshot(listing_id)
                if not snap or not snap.list_price or not snap.beds:
                    return {}
                beds = beds or snap.beds
                list_price = list_price or snap.list_price
                sqft = sqft or snap.sqft_max or snap.sqft_min or 0

        if not city or not beds or not list_price or not sqft or sqft <= 0:
            return {}

        this_ppsf = list_price / sqft

        rows = conn.execute(
            "SELECT s.list_price, s.sqft_min, s.sqft_max, s.listing_id "
            "FROM snapshots s "
            "JOIN listings l ON l.id = s.listing_id "
            "WHERE l.city = ? AND s.beds = ? AND s.status = 'FOR_SALE' AND l.deal != 'rent' "
            "AND s.list_price > 0 AND (s.sqft_max > 0 OR s.sqft_min > 0) "
            "AND s.id = ("
            "  SELECT s2.id FROM snapshots s2 "
            "  WHERE s2.listing_id = s.listing_id "
            "  ORDER BY s2.fetched_at DESC LIMIT 1"
            ")",
            (city, beds),
        ).fetchall()

        ppsf_values = []
        for r in rows:
            sf = r["sqft_max"] or r["sqft_min"]
            if sf and sf > 0:
                ppsf_values.append(r["list_price"] / sf)

        if len(ppsf_values) < 2:
            return {}

        avg_ppsf = sum(ppsf_values) / len(ppsf_values)
        discount_pct = (1 - this_ppsf / avg_ppsf) * 100 if avg_ppsf > 0 else 0

        return {
            "this_ppsf": this_ppsf,
            "avg_ppsf": avg_ppsf,
            "discount_pct": discount_pct,
            "peer_count": len(ppsf_values),
            "city": city,
            "beds": beds,
        }


def _delete_listings(conn: sqlite3.Connection, ids: list[int]) -> None:
    """Delete listings and every row that belongs to them (the caller commits)."""
    if not ids:
        return
    ph = ",".join("?" * len(ids))
    for table, column in _LISTING_CHILDREN:
        conn.execute(f"DELETE FROM {table} WHERE {column} IN ({ph})", ids)
    conn.execute(f"DELETE FROM listings WHERE id IN ({ph})", ids)


# When the same home is on several sites, the copy kept: Strata carries the building's sales and
# the fullest history, then the others by how much they show
SITE_PREFERENCE = ("strata.ca", "condos.ca", "zolo.ca", "realtor.ca", "rew.ca")
JUST_FOUND = timedelta(days=1)  # a copy this new, untouched by the user, may give way to a better one


def site_rank(site: str) -> int:
    return SITE_PREFERENCE.index(site) if site in SITE_PREFERENCE else len(SITE_PREFERENCE)


def listings_with_mls(mls_number: str, other_than: int) -> list[dict]:
    """The other listings of the same MLS listing (the same home on other sites), with what decides
    which copy is kept: site, favourite, notes and when it was found."""
    if not mls_number:
        return []
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT id, site, favorited, user_notes, date_added, "
            "(SELECT count(*) FROM snapshots s WHERE s.listing_id = listings.id) AS snaps "
            "FROM listings WHERE mls_number = ? AND id != ? ORDER BY id", (mls_number, other_than))]


def replaceable(row: dict) -> bool:
    """A copy found in the last day that the user hasn't favourited or written on."""
    recent = (datetime.utcnow() - JUST_FOUND).isoformat()
    return not row["favorited"] and not (row["user_notes"] or "").strip() and (row["date_added"] or "") >= recent


def keep_order(row: dict) -> tuple:
    """Which copy of a home tracked more than once stays (the lowest): one tracked from before,
    or favourited or written on, over one just found; then the one with the longest history (the
    most checks); then the best site's (SITE_PREFERENCE); then the oldest. The favourite, notes,
    comments and offers of the others carry over to it (_merge_listing)."""
    return (replaceable(row), -(row.get("snaps") or 0), site_rank(row["site"]), row["id"])


def _merge_listing(conn: sqlite3.Connection, from_id: int, to_id: int) -> None:
    """A copy of the same home gives way to the kept one (the caller deletes it and commits): its
    favourite, notes, comments and suggested offers carry over, and its page and the pages it knew
    of on other sites become the kept copy's links. Its own history stays behind with it."""
    gone = conn.execute("SELECT site, url, favorited, user_notes FROM listings WHERE id = ?", (from_id,)).fetchone()
    kept = conn.execute("SELECT url, favorited, user_notes FROM listings WHERE id = ?", (to_id,)).fetchone()
    if gone is None or kept is None:
        return
    notes = [n.strip() for n in (kept["user_notes"] or "", gone["user_notes"] or "") if n and n.strip()]
    conn.execute("UPDATE listings SET favorited = ?, user_notes = ? WHERE id = ?",
                 (1 if kept["favorited"] or gone["favorited"] else 0,
                  "\n\n".join(dict.fromkeys(notes)), to_id))
    conn.execute("UPDATE listing_comments SET listing_id = ? WHERE listing_id = ?", (to_id, from_id))
    # an offer by the same person on both: the kept copy's stands
    conn.execute("UPDATE OR IGNORE offer_suggestions SET listing_id = ? WHERE listing_id = ?", (to_id, from_id))
    pages = [(r["site"], r["url"]) for r in conn.execute(
        "SELECT site, url FROM listing_links WHERE listing_id = ?", (from_id,))] + [(gone["site"], gone["url"])]
    conn.executemany("INSERT OR IGNORE INTO listing_links (listing_id, site, url) VALUES (?,?,?)",
                     [(to_id, site, url) for site, url in pages if url != kept["url"]])


def merge_listing(from_id: int, to_id: int) -> None:
    """_merge_listing, then the copy that gave way is deleted."""
    with _connect() as conn:
        _merge_listing(conn, from_id, to_id)
        _delete_listings(conn, [from_id])
        conn.commit()


def add_listing_link(listing_id: int, site: str, url: str) -> None:
    """Remember the same home's page on another site (a copy not tracked twice)."""
    url = normalize_url(url)
    with _connect() as conn:
        own = conn.execute("SELECT url FROM listings WHERE id = ?", (listing_id,)).fetchone()
        if own is None or own["url"] == url:
            return
        conn.execute("INSERT OR IGNORE INTO listing_links (listing_id, site, url) VALUES (?,?,?)",
                     (listing_id, site, url))
        conn.commit()


def move_listing_links(from_id: int, to_id: int) -> None:
    """A copy gives way to another of the same home: its page, and the pages it knew of on other
    sites, become the kept copy's links."""
    with _connect() as conn:
        row = conn.execute("SELECT site, url FROM listings WHERE id = ?", (from_id,)).fetchone()
        own = conn.execute("SELECT url FROM listings WHERE id = ?", (to_id,)).fetchone()
        if own is None:
            return
        pages = [(r["site"], r["url"]) for r in conn.execute(
            "SELECT site, url FROM listing_links WHERE listing_id = ?", (from_id,))]
        if row is not None:
            pages.append((row["site"], row["url"]))
        conn.executemany("INSERT OR IGNORE INTO listing_links (listing_id, site, url) VALUES (?,?,?)",
                         [(to_id, site, url) for site, url in pages if url != own["url"]])
        conn.commit()


def listing_links(listing_id: int) -> list[dict]:
    """Every site the home is on, as [{"site", "url"}]: the tracked copy first, then the others
    by SITE_PREFERENCE, one page per site."""
    with _connect() as conn:
        own = conn.execute("SELECT site, url FROM listings WHERE id = ?", (listing_id,)).fetchone()
        if own is None:
            return []
        others = [dict(r) for r in conn.execute(
            "SELECT site, url FROM listing_links WHERE listing_id = ? ORDER BY rowid DESC", (listing_id,))]
    links, seen = [{"site": own["site"], "url": own["url"]}], {own["site"]}
    for o in sorted(others, key=lambda o: site_rank(o["site"])):  # stable: the newest page per site
        if o["site"] not in seen:
            seen.add(o["site"])
            links.append(o)
    return links


def linked_urls() -> set[str]:
    """Pages known to be a tracked home's copy on another site; searches don't load them again."""
    with _connect() as conn:
        return {r[0] for r in conn.execute("SELECT url FROM listing_links")}


def tracked_mls_numbers() -> set[str]:
    with _connect() as conn:
        return {r[0] for r in conn.execute("SELECT mls_number FROM listings WHERE mls_number IS NOT NULL "
                                           "AND mls_number != ''")}


def delete_listing(listing_id: int) -> None:
    with _connect() as conn:
        _delete_listings(conn, [listing_id])
        conn.commit()


def cleanup_empty_listings() -> int:
    """Delete listings that have no address and no snapshots (failed fetches)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT l.id FROM listings l "
            "LEFT JOIN snapshots s ON l.id = s.listing_id "
            "WHERE l.address = '' AND s.id IS NULL"
        ).fetchall()
        ids = [r["id"] for r in rows]
        _delete_listings(conn, ids)
        conn.commit()
        return len(ids)


def cleanup_bad_listings(after_fetch: bool = False) -> int:
    """Delete listings that have never had useful data, and deduplicate.

    Only removes listings that have NEVER had a good snapshot (valid address
    or price). Listings that previously parsed successfully are always kept
    even if the latest fetch failed or was blocked.

    Pass after_fetch=True to skip the 2-hour grace period.
    """
    with _connect() as conn:
        ids_to_delete = set()

        grace = "" if after_fetch else (
            " AND l.date_added < '" +
            (datetime.utcnow() - timedelta(hours=2)).isoformat() + "'"
        )

        # Listings with no address AND no snapshot with a valid price — never useful
        rows = conn.execute(
            "SELECT l.id FROM listings l "
            "WHERE (l.address IS NULL OR l.address = '')" + grace + " "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM snapshots s WHERE s.listing_id = l.id "
            "  AND s.list_price IS NOT NULL AND s.list_price >= (CASE WHEN l.deal = 'rent' THEN 300 ELSE 10000 END)"
            ")"
        ).fetchall()
        ids_to_delete.update(r["id"] for r in rows)

        # Listings with no snapshots at all (and past grace period)
        rows = conn.execute(
            "SELECT l.id FROM listings l "
            "LEFT JOIN snapshots s ON l.id = s.listing_id "
            "WHERE s.id IS NULL" + grace
        ).fetchall()
        ids_to_delete.update(r["id"] for r in rows)

        # Anomalous prices: delete the BAD SNAPSHOTS, not the listing (a rental's price is its
        # monthly rent)
        conn.execute(
            "DELETE FROM snapshots WHERE list_price > 0 AND list_price < 10000 "
            "AND listing_id NOT IN (SELECT id FROM listings WHERE deal = 'rent')"
        )

        # Deduplicate: same normalized URL, keep the oldest (lowest id)
        all_listings = conn.execute(
            "SELECT id, url FROM listings ORDER BY id"
        ).fetchall()
        seen_urls = {}
        for r in all_listings:
            norm = normalize_url(r["url"])
            if norm in seen_urls:
                ids_to_delete.add(r["id"])
            else:
                seen_urls[norm] = r["id"]

        # The same home tracked more than once (one MLS number): searches read several sites at
        # once, so each can add it before the others are known, and a home could be found again
        # on a better site after it was tracked. One copy stays (keep_order); the others give way
        # to it, their favourite, notes, comments and offers carried over (_merge_listing).
        groups: dict[str, list[dict]] = {}
        for r in conn.execute(
                "SELECT id, site, favorited, user_notes, date_added, mls_number, "
                "(SELECT count(*) FROM snapshots s WHERE s.listing_id = listings.id) AS snaps FROM listings "
                "WHERE mls_number IN (SELECT mls_number FROM listings WHERE mls_number IS NOT NULL "
                "AND mls_number != '' GROUP BY mls_number HAVING count(*) > 1)"):
            groups.setdefault(r["mls_number"], []).append(dict(r))
        for rows in groups.values():
            rows = [r for r in rows if r["id"] not in ids_to_delete]
            if len(rows) < 2:
                continue
            best = min(rows, key=keep_order)
            for r in rows:
                if r is not best:
                    _merge_listing(conn, r["id"], best["id"])
                    ids_to_delete.add(r["id"])
        ids = list(ids_to_delete)
        _delete_listings(conn, ids)
        # Normalize URLs on remaining listings
        remaining = conn.execute("SELECT id, url FROM listings").fetchall()
        for r in remaining:
            normed = normalize_url(r["url"])
            if normed != r["url"]:
                conn.execute(
                    "UPDATE listings SET url = ? WHERE id = ?",
                    (normed, r["id"]),
                )
        conn.commit()
        return len(ids)


def cleanup_non_purchasable() -> int:
    """Delete freshly-discovered listings that a buyer can't purchase.

    Only targets listings with exactly one snapshot whose ONLY snapshot is
    SOLD, TERMINATED, or has no price. Never deletes listings with BLOCKED
    or UNKNOWN status (those may just be a temporary fetch failure).
    """
    with _connect() as conn:
        rows = conn.execute(
            "SELECT l.id FROM listings l "
            "JOIN snapshots s ON s.listing_id = l.id "
            "GROUP BY l.id "
            "HAVING COUNT(s.id) = 1 "
            "AND ("
            "  MAX(s.status) IN ('SOLD', 'TERMINATED')"
            "  OR (MAX(COALESCE(s.list_price, 0)) <= 0 "
            "      AND MAX(s.status) NOT IN ('BLOCKED', 'UNKNOWN'))"
            ")"
        ).fetchall()
        ids = [r["id"] for r in rows]
        _delete_listings(conn, ids)
        conn.commit()
        return len(ids)


def normalize_url(url: str) -> str:
    """Normalize a listing URL for dedup: strip trailing slashes/backslashes, fragments."""
    url = url.strip().rstrip("/").rstrip("\\")
    if "#" in url:
        url = url.split("#")[0]
    return url


def get_consecutive_blocked_count(listing_id: int) -> int:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT status FROM snapshots WHERE listing_id = ? "
            "ORDER BY fetched_at DESC LIMIT 3",
            (listing_id,),
        ).fetchall()
        count = 0
        for row in rows:
            if row["status"] == Status.BLOCKED.value:
                count += 1
            else:
                break
        return count


def upsert_comparable(
    favorite_id: int, listing_id: int, similarity_score: float,
    predicted_target_date: Optional[str] = None,
    price_trend_pct_per_month: Optional[float] = None,
    notes: str = "",
) -> int:
    with _connect() as conn:
        now = datetime.utcnow().isoformat()
        cursor = conn.execute(
            "INSERT INTO comparables "
            "(favorite_id, listing_id, similarity_score, first_seen, last_checked, "
            "predicted_target_date, price_trend_pct_per_month, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(favorite_id, listing_id) DO UPDATE SET "
            "similarity_score = excluded.similarity_score, "
            "last_checked = excluded.last_checked, "
            "predicted_target_date = excluded.predicted_target_date, "
            "price_trend_pct_per_month = excluded.price_trend_pct_per_month, "
            "notes = excluded.notes",
            (favorite_id, listing_id, similarity_score, now, now,
             predicted_target_date, price_trend_pct_per_month, notes),
        )
        conn.commit()
        return cursor.lastrowid


def get_comparables_for_favorite(favorite_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT c.*, l.address, l.city, l.url, l.site "
            "FROM comparables c "
            "JOIN listings l ON l.id = c.listing_id "
            "WHERE c.favorite_id = ? AND l.active = 1 "
            "ORDER BY c.similarity_score DESC",
            (favorite_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def delete_comparables_for_favorite(favorite_id: int) -> int:
    with _connect() as conn:
        cursor = conn.execute(
            "DELETE FROM comparables WHERE favorite_id = ?", (favorite_id,)
        )
        conn.commit()
        return cursor.rowcount


def delete_stale_comparables() -> int:
    """Remove comparables where the favorite is no longer favorited or the comp is inactive."""
    with _connect() as conn:
        cursor = conn.execute(
            "DELETE FROM comparables WHERE "
            "favorite_id NOT IN (SELECT id FROM listings WHERE favorited = 1) "
            "OR listing_id NOT IN (SELECT id FROM listings WHERE active = 1)"
        )
        conn.commit()
        return cursor.rowcount


def _row_to_listing(row: sqlite3.Row) -> Listing:
    keys = row.keys()
    return Listing(
        id=row["id"],
        url=row["url"],
        site=row["site"],
        mls_number=row["mls_number"],
        address=row["address"],
        unit=row["unit"],
        building_name=row["building_name"],
        city=row["city"],
        neighbourhood=row["neighbourhood"],
        date_added=datetime.fromisoformat(row["date_added"]) if row["date_added"] else None,
        active=bool(row["active"]),
        favorited=bool(row["favorited"]) if "favorited" in keys else False,
        user_notes=row["user_notes"],
        deal=(row["deal"] if "deal" in keys else None) or "sale",
    )


def set_listing_deal(listing_id: int, deal: str) -> None:
    """Mark a listing as a home for sale ("sale") or for rent ("rent")."""
    with _connect() as conn:
        conn.execute("UPDATE listings SET deal = ? WHERE id = ?", (deal, listing_id))
        conn.commit()


def save_listing_images(listing_id: int, urls: list[str], source: str = "") -> None:
    """Save a listing's photos; ones of other homes shown on its page are left out (own_pictures)."""
    from listingtracker.images import own_pictures
    if not urls:
        return
    with _connect() as conn:
        row = conn.execute("SELECT mls_number FROM listings WHERE id = ?", (listing_id,)).fetchone()
        urls = own_pictures(urls, row[0] if row else None)
        for i, url in enumerate(urls):
            conn.execute(
                "INSERT OR IGNORE INTO listing_images "
                "(listing_id, url, source, position) VALUES (?, ?, ?, ?)",
                (listing_id, url, source, i),
            )
        conn.commit()


def drop_other_homes_pictures() -> int:
    """Remove stored photos of other homes (see own_pictures); returns how many."""
    from listingtracker.images import own_pictures
    with _connect() as conn:
        by_listing: dict[int, tuple[Optional[str], list]] = {}
        for lid, mls, img_id, url in conn.execute(
                "SELECT l.id, l.mls_number, i.id, i.url FROM listing_images i "
                "JOIN listings l ON l.id = i.listing_id ORDER BY i.position"):
            by_listing.setdefault(lid, (mls, []))[1].append((img_id, url))
        gone = []
        for mls, imgs in by_listing.values():
            kept = set(own_pictures([u for _, u in imgs], mls))
            gone += [img_id for img_id, u in imgs if u not in kept]
        conn.executemany("DELETE FROM listing_images WHERE id = ?", [(i,) for i in gone])
        conn.commit()
    return len(gone)


def get_listing_images(listing_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, url, source, local_path, position "
            "FROM listing_images WHERE listing_id = ? ORDER BY position",
            (listing_id,),
        ).fetchall()
        return [dict(r) for r in rows]


def get_first_image_urls() -> dict[int, str]:
    """{listing_id: url of its first image} for every listing that has images, in one query."""
    with _connect() as conn:
        # SQLite takes the bare `url` column from the row that holds MIN(position)
        rows = conn.execute(
            "SELECT listing_id, url, MIN(position) FROM listing_images GROUP BY listing_id"
        ).fetchall()
        return {r["listing_id"]: r["url"] for r in rows}


PriceHistory = tuple[Optional[str], list[tuple[str, float]]]  # (list date, [(date, price)] oldest first)


def save_price_history(listing_id: int, list_date: Optional[str], points: list[tuple[str, float]]) -> None:
    """Replace a listing's site-reported history; the site's latest record is the authority.
    A page that reported nothing leaves the stored history alone."""
    if not list_date and not points:
        return
    rows = [(listing_id, "price", d, p) for d, p in points]
    if list_date:
        rows.append((listing_id, "listed", list_date, None))
    with _connect() as conn:
        conn.execute("DELETE FROM price_events WHERE listing_id = ?", (listing_id,))
        conn.executemany(
            "INSERT OR REPLACE INTO price_events (listing_id, kind, event_date, price) VALUES (?, ?, ?, ?)",
            rows,
        )
        conn.commit()


def get_price_histories(listing_id: Optional[int] = None) -> dict[int, PriceHistory]:
    """{listing_id: (list date, [(date, price)])} for one listing, or for all when none is given."""
    where, args = ("WHERE listing_id = ?", (listing_id,)) if listing_id is not None else ("", ())
    out: dict[int, PriceHistory] = {}
    with _connect() as conn:
        for r in conn.execute(
            f"SELECT listing_id, kind, event_date, price FROM price_events {where} "
            "ORDER BY listing_id, event_date", args,
        ):
            list_date, points = out.setdefault(r["listing_id"], (None, []))
            if r["kind"] == "listed":
                out[r["listing_id"]] = (r["event_date"], points)
            else:
                points.append((r["event_date"], r["price"]))
    return out


def get_snapshot_ids() -> list[tuple[int, int, str]]:
    """(snapshot id, listing id, listing url) for every snapshot, oldest first."""
    with _connect() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT s.id, s.listing_id, l.url FROM snapshots s "
            "JOIN listings l ON l.id = s.listing_id ORDER BY s.id"
        )]


def save_past_sales(listing_id: int, sales: list[tuple[str, float]]) -> None:
    """Replace a listing's earlier sales with what its page reported (possibly none)."""
    with _connect() as conn:
        conn.execute("DELETE FROM past_sales WHERE listing_id = ?", (listing_id,))
        conn.executemany(
            "INSERT OR REPLACE INTO past_sales (listing_id, sold_date, sold_price) VALUES (?, ?, ?)",
            [(listing_id, d, p) for d, p in sales],
        )
        conn.commit()


def get_past_sales(listing_id: Optional[int] = None) -> dict[int, list[tuple[str, float]]]:
    """{listing_id: [(date, price)] oldest first} for one listing, or for all when none is given."""
    where, args = ("WHERE listing_id = ?", (listing_id,)) if listing_id is not None else ("", ())
    out: dict[int, list[tuple[str, float]]] = {}
    with _connect() as conn:
        for r in conn.execute(
            f"SELECT listing_id, sold_date, sold_price FROM past_sales {where} "
            "ORDER BY listing_id, sold_date", args,
        ):
            out.setdefault(r["listing_id"], []).append((r["sold_date"], r["sold_price"]))
    return out


AREA_SALE_FIELDS = ("sale_key", "sold_date", "sold_price", "city", "address", "type", "beds", "sqft")


def save_area_sales(sales: list[dict]) -> None:
    """Add area sales; one seen again (same key) is updated with the newer details."""
    if not sales:
        return
    with _connect() as conn:
        conn.executemany(
            f"INSERT OR REPLACE INTO area_sales ({', '.join(AREA_SALE_FIELDS)}) "
            f"VALUES ({', '.join('?' * len(AREA_SALE_FIELDS))})",
            [tuple(s.get(f) for f in AREA_SALE_FIELDS) for s in sales],
        )
        conn.commit()


def get_area_sales() -> list[dict]:
    with _connect() as conn:
        return [dict(r) for r in conn.execute(f"SELECT {', '.join(AREA_SALE_FIELDS)} FROM area_sales")]


BUILDING_SALE_FIELDS = ("building", "unit", "sold_date", "sold_price", "address", "list_price", "list_date",
                        "beds", "beds_plus", "baths", "sqft", "parking", "fee", "taxes", "mls")


def save_building_sales(sales: list[dict]) -> None:
    if not sales:
        return
    with _connect() as conn:
        conn.executemany(
            f"INSERT OR REPLACE INTO building_sales ({', '.join(BUILDING_SALE_FIELDS)}) "
            f"VALUES ({', '.join('?' * len(BUILDING_SALE_FIELDS))})",
            [tuple(s.get(f) for f in BUILDING_SALE_FIELDS) for s in sales],
        )
        conn.commit()


def get_building_sales(building: Optional[str] = None) -> list[dict]:
    """Sales of one building (or all), newest first."""
    where, args = ("WHERE building = ?", (building,)) if building else ("", ())
    with _connect() as conn:
        return [dict(r) for r in conn.execute(
            f"SELECT {', '.join(BUILDING_SALE_FIELDS)} FROM building_sales {where} "
            "ORDER BY sold_date DESC", args)]


def fill_missing_property_type(listing_id: int, property_type: str) -> None:
    """Set the latest snapshot's property type if it has none."""
    with _connect() as conn:
        conn.execute(
            "UPDATE snapshots SET property_type = ? WHERE id = "
            "(SELECT MAX(id) FROM snapshots WHERE listing_id = ?) AND property_type IS NULL",
            (property_type, listing_id),
        )
        conn.commit()


FILLABLE_FIELDS = ("outdoor_space", "balcony", "exposure", "locker", "parking", "possession_date",
                   "ensuite_laundry", "year_built", "days_on_market", "maintenance_fee", "broker")


def fill_missing_fields(listing_id: int, values: dict) -> int:
    """Fill the latest snapshot's empty details (FILLABLE_FIELDS) from values; what it already
    has is kept. Returns how many fields were filled."""
    values = {k: v for k, v in values.items() if k in FILLABLE_FIELDS and v not in (None, "")}
    if not values:
        return 0
    filled = 0
    with _connect() as conn:
        for field, value in values.items():  # names from FILLABLE_FIELDS only
            filled += conn.execute(
                f"UPDATE snapshots SET {field} = ? WHERE id = "
                "(SELECT MAX(id) FROM snapshots WHERE listing_id = ?) "
                f"AND ({field} IS NULL OR {field} = '')",
                (value, listing_id),
            ).rowcount
        conn.commit()
    return filled


def set_fee_includes(listing_id: int, fee_includes: Optional[str]) -> None:
    """Set what the latest snapshot says the maintenance fee covers."""
    with _connect() as conn:
        conn.execute(
            "UPDATE snapshots SET fee_includes = ? WHERE id = "
            "(SELECT MAX(id) FROM snapshots WHERE listing_id = ?)",
            (fee_includes, listing_id),
        )
        conn.commit()


def get_state(key: str) -> Optional[str]:
    with _connect() as conn:
        row = conn.execute("SELECT value FROM app_state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None


def set_state(key: str, value: str) -> None:
    with _connect() as conn:
        conn.execute("INSERT OR REPLACE INTO app_state (key, value) VALUES (?, ?)", (key, value))
        conn.commit()


PASS_OVER_DAYS = 30  # a page that wasn't a home for sale is left alone this long


def _passed_over_map() -> dict[str, str]:
    try:
        value = json.loads(get_state("passed_over") or "{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def pass_over(url: str, rental: bool = False) -> None:
    """Remembers a page that turned out not to be a home for sale (a rental, a lot), so searches
    don't add it again for a while. A unit's page can come back for sale later, hence the limit.
    A rental is marked as one ("<when>|rental"), for when the buyer starts looking at rentals."""
    now = datetime.utcnow()
    keep = {u: when for u, when in _passed_over_map().items()
            if when >= (now - timedelta(days=PASS_OVER_DAYS)).isoformat()}
    keep[normalize_url(url)] = now.isoformat() + ("|rental" if rental else "|other")
    set_state("passed_over", json.dumps(keep))


def passed_over(rentals_wanted: bool = False) -> set[str]:
    """The pages passed over within the last PASS_OVER_DAYS days. When rentals are wanted, only
    the pages known not to be rentals (those passed over before the reason was kept may be)."""
    since = (datetime.utcnow() - timedelta(days=PASS_OVER_DAYS)).isoformat()
    return {u for u, when in _passed_over_map().items()
            if when >= since and not (rentals_wanted and not when.endswith("|other"))}


def update_image_local_path(image_id: int, local_path: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE listing_images SET local_path = ? WHERE id = ?",
            (local_path, image_id),
        )
        conn.commit()


def _row_to_snapshot(row: sqlite3.Row) -> Snapshot:
    keys = row.keys()
    return Snapshot(
        id=row["id"],
        listing_id=row["listing_id"],
        fetched_at=row["fetched_at"],
        status=Status(row["status"]) if row["status"] else Status.UNKNOWN,
        list_price=row["list_price"],
        maintenance_fee=row["maintenance_fee"],
        taxes_annual=row["taxes_annual"],
        beds=row["beds"],
        baths=row["baths"],
        sqft_min=row["sqft_min"],
        sqft_max=row["sqft_max"],
        parking=clean_text(row["parking"]),
        locker=clean_text(row["locker"]),
        balcony=clean_text(row["balcony"]),
        exposure=clean_text(row["exposure"]),
        days_on_market=row["days_on_market"],
        site_estimate=row["site_estimate"],
        broker=clean_text(row["broker"]),
        fee_includes=clean_text(row["fee_includes"]),
        property_type=clean_text(row["property_type"]) if "property_type" in keys else None,
        year_built=row["year_built"] if "year_built" in keys else None,
        ensuite_laundry=clean_text(row["ensuite_laundry"]) if "ensuite_laundry" in keys else None,
        outdoor_space=clean_text(row["outdoor_space"]) if "outdoor_space" in keys else None,
        possession_date=clean_text(row["possession_date"]) if "possession_date" in keys else None,
        rent_controlled=clean_text(row["rent_controlled"]) if "rent_controlled" in keys else None,
        **{col: clean_text(row[col]) if col in keys else None for col in RENTAL_TERMS},
        power_of_sale=bool(row["power_of_sale"]) if "power_of_sale" in keys and row["power_of_sale"] is not None else None,
        raw_html_path=row["raw_html_path"],
        parse_errors=row["parse_errors"],
    )
