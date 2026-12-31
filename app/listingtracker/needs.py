"""The buyer's needs from their profile (size, bedrooms, bathrooms), held against each listing.

A listing short of one is left out of the listings unless the "Below your needs" filter asks for
them. What a listing doesn't say (no size given) never counts against it, so nothing is hidden on
a guess. Price and monthly cost aren't needs: the Qualifies filter and the budget handle those.
"""

from __future__ import annotations

from typing import Optional


def _sqft(n: int) -> str:
    return f"{n:,} sqft"


def shortfalls(snap, profile) -> list[str]:
    """How the listing falls short of the profile's minimums, as short phrases; [] when it
    doesn't (or there's no profile, or the listing doesn't say)."""
    return [text for text, _field, _to in short_items(snap, profile)]


def short_items(snap, profile) -> list[tuple]:
    """shortfalls, each as (phrase, the profile setting it falls short of, the value that setting
    would need for this listing to meet it); the setting is None when no setting changes it."""
    if snap is None or profile is None:
        return []
    out = []
    lo, hi = snap.sqft_min or 0, snap.sqft_max or 0
    size = max(lo, hi)  # a range ("500-599") counts by its top: it may be the bigger end
    if profile.min_sqft and size and size < profile.min_sqft:
        shown = f"{lo:,}-{_sqft(hi)}" if lo and hi and lo != hi else _sqft(size)
        out.append((f"{shown}, under your {_sqft(profile.min_sqft)}", "min_sqft", int(size)))
    if profile.min_beds and snap.beds is not None and snap.beds < profile.min_beds:
        have = "A studio" if snap.beds == 0 else f"{snap.beds} bed{'s' if snap.beds != 1 else ''}"
        out.append((f"{have}, under your {profile.min_beds} bed{'s' if profile.min_beds != 1 else ''}",
                    "min_beds", int(snap.beds)))
    if profile.min_baths and snap.baths is not None and 0 < snap.baths < profile.min_baths:
        out.append((f"{snap.baths} bath{'s' if snap.baths != 1 else ''}, under your {profile.min_baths}",
                    "min_baths", int(snap.baths)))
    if is_room(getattr(snap, "portion", None)):  # its beds and baths are the whole home's, shared
        out.append(("A room in a shared home, not a place of your own", None, None))
    return out


def is_room(portion) -> bool:
    """A rental of one room in a home shared with others (its listing gives the whole home's
    bedrooms and bathrooms, so they can't be held to the needs)."""
    return bool(portion) and "room" in str(portion).lower()


def meets(snap, profile) -> bool:
    return not shortfalls(snap, profile)


def summary(profile) -> Optional[str]:
    """The needs in a few words, for the filter's explanation: "500+ sqft, 1+ bed"."""
    if profile is None:
        return None
    sqft, beds, baths = (getattr(profile, k, 0) for k in ("min_sqft", "min_beds", "min_baths"))
    parts = []
    if sqft:
        parts.append(f"{sqft:,}+ sqft")
    if beds:
        parts.append(f"{beds}+ bed{'s' if beds != 1 else ''}")
    if baths:
        parts.append(f"{baths}+ bath{'s' if baths != 1 else ''}")
    return ", ".join(parts) or None
