"""Comments on listings, and suggested offers, from the owner and the people the listings are
shared with (accesskeys).

Comments: Peers and Admins write; everyone reads; each person deletes their own, and an Admin
deletes anyone's.

Suggested offers: one per listing set by an Admin (the "official" suggestion, which any Admin may
change or remove), and one of their own per Peer, each compared with the Admin's. Only the price
and a note are kept, never the down payment or anything else from anyone's finances, so Viewers
may see them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from listingtracker.db import _connect

OFFICIAL = "official"
MAX_COMMENT = 2000
MAX_NOTE = 300
MIN_PRICE, MAX_PRICE = 1_000, 100_000_000


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


# --- Comments -------------------------------------------------------------------------------

def comments(listing_id: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, author_id, author, text, created FROM listing_comments "
            "WHERE listing_id = ? ORDER BY id", (listing_id,)).fetchall()
    return [dict(r) for r in rows]


def comment_counts() -> dict[int, int]:
    with _connect() as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT listing_id, count(*) FROM listing_comments GROUP BY listing_id")}


def add_comment(listing_id: int, author_id: str, author: str, text: str) -> dict:
    text = text.strip()
    if not text:
        raise ValueError("The comment is empty")
    text = text[:MAX_COMMENT]
    created = _now()
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO listing_comments (listing_id, author_id, author, text, created) "
            "VALUES (?, ?, ?, ?, ?)", (listing_id, author_id, author, text, created))
        conn.commit()
        return {"id": cur.lastrowid, "author_id": author_id, "author": author, "text": text,
                "created": created}


def get_comment(comment_id: int) -> Optional[dict]:
    with _connect() as conn:
        row = conn.execute("SELECT id, listing_id, author_id, author, text, created "
                           "FROM listing_comments WHERE id = ?", (comment_id,)).fetchone()
    return dict(row) if row else None


def delete_comment(comment_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM listing_comments WHERE id = ?", (comment_id,))
        conn.commit()


# --- Suggested offers ---------------------------------------------------------------------------

def _check_price(price) -> float:
    if isinstance(price, bool) or not isinstance(price, (int, float)):
        raise ValueError("The offer should be a number")
    if not MIN_PRICE <= price <= MAX_PRICE:
        raise ValueError("The offer is out of range")
    return round(float(price))


def _check_down(down, price: float) -> Optional[float]:
    if down is None:
        return None
    if isinstance(down, bool) or not isinstance(down, (int, float)):
        raise ValueError("The down payment should be a number")
    if not 0 < down < price:
        raise ValueError("The down payment should be less than the offer")
    return round(float(down))


def set_offer(listing_id: int, author_id: str, author: str, price, note: str = "",
              down=None) -> None:
    """Set or change one suggestion: the official one (author_id OFFICIAL) or a person's own.
    down: the down payment it was tried with in the Offer tab (None when it's only a price; a
    changed price without one drops the old one, which was for the old price)."""
    price = _check_price(price)
    down = _check_down(down, price)
    with _connect() as conn:
        conn.execute(
            "INSERT INTO offer_suggestions (listing_id, author_id, author, price, note, updated, down) "
            "VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT (listing_id, author_id) DO UPDATE SET "
            "author = excluded.author, price = excluded.price, note = excluded.note, "
            "updated = excluded.updated, down = excluded.down",
            (listing_id, author_id, author, price, (note or "").strip()[:MAX_NOTE], _now(), down))
        conn.commit()


def remove_offer(listing_id: int, author_id: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM offer_suggestions WHERE listing_id = ? AND author_id = ?",
                     (listing_id, author_id))
        conn.commit()


def offers(listing_id: int) -> tuple[Optional[dict], list[dict]]:
    """(the official suggestion or None, everyone else's), each compared with the official one."""
    with _connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT author_id, author, price, note, updated, down FROM offer_suggestions "
            "WHERE listing_id = ? ORDER BY updated", (listing_id,))]
    official = next((r for r in rows if r["author_id"] == OFFICIAL), None)
    others = [r for r in rows if r["author_id"] != OFFICIAL]
    for r in others:
        if official:
            diff = r["price"] - official["price"]
            r["vs_official"] = {"diff": round(diff), "pct": round(diff / official["price"] * 100, 1)}
    return official, others


def suggested_by() -> dict[int, list[dict]]:
    """Each listing's suggested offers from people other than the Admin: [{"by": name, "price"}],
    oldest first, to mark the listing with who suggested what."""
    out: dict[int, list[dict]] = {}
    with _connect() as conn:
        for r in conn.execute("SELECT listing_id, author, price FROM offer_suggestions "
                              "WHERE author_id != ? ORDER BY updated", (OFFICIAL,)):
            out.setdefault(r[0], []).append({"by": r[1] or "Someone", "price": r[2]})
    return out


def suggestions_stamp() -> tuple:
    """Changes whenever anyone sets, changes or removes a suggested offer (the list shows each
    listing's count)."""
    with _connect() as conn:
        return tuple(conn.execute("SELECT count(*), max(updated), sum(price) FROM offer_suggestions").fetchone())


def all_offers() -> dict[int, list[dict]]:
    """Every listing's suggested offers: {listing id: [{"author", "official", "price", "down",
    "note", "updated"}]}, the official one first, then by when they were made."""
    out: dict[int, list[dict]] = {}
    with _connect() as conn:
        for r in conn.execute("SELECT listing_id, author_id, author, price, down, note, updated "
                              "FROM offer_suggestions ORDER BY author_id != ?, updated", (OFFICIAL,)):
            out.setdefault(r[0], []).append({"author": r[2] or "Someone", "official": r[1] == OFFICIAL,
                                             "price": r[3], "down": r[4], "note": r[5] or "",
                                             "updated": r[6] or ""})
    return out


def offer_counts() -> dict[int, tuple[int, str]]:
    """Each listing with suggested offers (the official one and everyone's): (how many, when the
    latest was made or changed)."""
    with _connect() as conn:
        return {r[0]: (r[1], r[2] or "") for r in conn.execute(
            "SELECT listing_id, count(*), max(updated) FROM offer_suggestions GROUP BY listing_id")}


def offered_listings() -> dict[int, float]:
    """Listings with an official suggested offer, and its price."""
    with _connect() as conn:
        return {r[0]: r[1] for r in conn.execute(
            "SELECT listing_id, price FROM offer_suggestions WHERE author_id = ?", (OFFICIAL,))}
