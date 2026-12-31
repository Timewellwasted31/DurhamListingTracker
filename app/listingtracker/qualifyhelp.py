"""When nothing qualifies: the smallest changes to the buyer profile's needs, must-haves and
ceilings that would let some homes in, and how many homes each change lets in.

A home qualifies when the buyer would likely qualify for it (the mortgage, or with the landlord)
and it meets every need, must-have and ceiling in the profile (offersboard.fit_items). Each home
that doesn't is held to what it would take: {setting: the value it would need}. Changes are only
suggested from those homes, so each one names homes that are really there."""

from __future__ import annotations

import math
from typing import Optional

# How each setting lets more homes in: "min" by going down, "max" by going up, "flag" by unticking
SETTINGS = {
    "min_beds": ("min", "Bedrooms (at least)"),
    "min_baths": ("min", "Bathrooms (at least)"),
    "min_sqft": ("min", "Size in sqft (at least)"),
    "parking_required": ("flag", "Parking"),
    "outdoor_space_required": ("flag", "Outdoor space"),
    "laundry_insuite": ("flag", "In-suite laundry"),
    "price_ceiling": ("max", "Most you'd pay for a home"),
    "monthly_allin_ceiling": ("max", "Most per month, all-in"),
    "fee_per_sqft_reject": ("max", "Highest condo fee per sqft"),
}
# What the phone's profile can change (the fee per sqft is set on the computer)
PHONE_FIELDS = set(SETTINGS) - {"fee_per_sqft_reject"}
SHOWN = 5          # suggestions shown at most
FLAG_COST = 0.25   # dropping a must-have counts as much as moving a number by a quarter


def blocks(snap, profile, deal: str, figs: dict) -> Optional[tuple[dict, Optional[str]]]:
    """What keeps a home out of Qualifies: ({setting: the value it would need}, stuck), stuck
    being "income" when the buyer likely wouldn't qualify for it, or "room" for a room in a shared
    home (no setting changes either). ({}, None) when it qualifies; None when it can't be judged
    (sold or rented, no price, or no income to qualify with)."""
    from listingtracker.offersboard import fit_items
    if not snap or not snap.list_price or figs.get("qualifies") is None:
        return None
    changes, stuck = {}, None
    for _text, field, to in fit_items(snap, profile, deal, snap.list_price, figs.get("monthly")):
        if field is None:
            stuck = "room"
        else:
            changes[field] = to
    if figs["qualifies"] is False and stuck is None:
        stuck = "income"
    return changes, stuck


def _cost(field: str, to, profile) -> float:
    """How far a setting moves, as a share of where it is now."""
    kind = SETTINGS[field][0]
    if kind == "flag":
        return FLAG_COST
    now = getattr(profile, field) or 0
    if not now:
        return 1.0
    return (now - to) / now if kind == "min" else (to - now) / now


def _covers(change: dict, needed: dict) -> bool:
    """Whether a change lets in a home that needs `needed`."""
    for field, to in needed.items():
        if field not in change:
            return False
        kind = SETTINGS[field][0]
        if (kind == "min" and change[field] > to) or (kind == "max" and change[field] < to):
            return False
    return True


def _merge(homes: list[dict]) -> dict:
    """The one change that lets in every one of these homes."""
    out = {}
    for needed in homes:
        for field, to in needed.items():
            kind = SETTINGS[field][0]
            if field not in out:
                out[field] = to
            elif kind == "min":
                out[field] = min(out[field], to)
            elif kind == "max":
                out[field] = max(out[field], to)
    return out


def _rounded(field: str, to):
    """A round number to set, still letting the same homes in: money up to the next $10 (a price
    to the next $1,000), a size down to the next 10 sqft."""
    if field == "price_ceiling":
        return float(math.ceil(to / 1000) * 1000)
    if field == "monthly_allin_ceiling":
        return float(math.ceil(to / 10) * 10)
    if field == "min_sqft":
        return int(to // 10 * 10)
    return to


def _show(field: str, value) -> str:
    if field in ("price_ceiling", "monthly_allin_ceiling"):
        return f"${value:,.0f}"
    if field == "fee_per_sqft_reject":
        return f"${value:.2f}/sqft"
    if field == "min_sqft":
        return f"{value:,} sqft"
    if field == "min_beds" and value == 0:
        return "0 (studios too)"
    return str(value)


def _describe(field: str, to, profile) -> dict:
    kind, label = SETTINGS[field]
    if kind == "flag":
        text = f"{label}: not required"
    else:
        text = f"{label}: {_show(field, to)} (now {_show(field, getattr(profile, field))})"
    return {"field": field, "label": label, "now": getattr(profile, field), "to": to, "text": text}


def suggest(homes: list, profile, can_apply: bool = False) -> dict:
    """{"suggestions": [{"changes": [{"field", "label", "now", "to", "text"}], "count": homes it
    lets in, "apply": {setting: value} for the phone to save, or None}], "income": homes that
    meet the whole profile but the buyer likely wouldn't qualify for, "considered": homes
    looked at}. homes: blocks() of each home in view (None for ones that can't be judged).
    Changes of one setting come first, then two; three or more only when nothing less will do."""
    judged = [h for h in homes if h is not None]
    fixable = [changes for changes, stuck in judged if changes and not stuck]
    income = sum(1 for changes, stuck in judged if stuck == "income" and not changes)
    groups: dict[frozenset, list[dict]] = {}
    for needed in fixable:
        groups.setdefault(frozenset(needed), []).append(needed)
    fewest = min((len(f) for f in groups), default=0)
    most = max(2, fewest)

    candidates = []
    for fields, group in groups.items():
        if len(fields) > most:
            continue
        group.sort(key=lambda needed: sum(_cost(f, to, profile) for f, to in needed.items()))
        # The least change that lets a home in, and the one that lets in up to three
        for step, k in enumerate(sorted({1, min(3, len(group))})):
            change = {f: _rounded(f, to) for f, to in _merge(group[:k]).items()}
            if change not in (c for c, _, _ in candidates):
                candidates.append((change, sum(1 for needed in fixable if _covers(change, needed)), step))
    # Each setting's least change before any bigger step, so every setting gets its say
    candidates.sort(key=lambda c: (len(c[0]), c[2], sum(_cost(f, to, profile) for f, to in c[0].items()), -c[1]))

    out = []
    for change, count, _step in candidates[:SHOWN]:
        applies = can_apply and all(f in PHONE_FIELDS for f in change)
        out.append({"changes": [_describe(f, to, profile) for f, to in sorted(change.items())],
                    "count": count, "apply": dict(change) if applies else None})
    return {"suggestions": out, "income": income, "considered": len(judged)}


def for_listings(listings, snapshots: dict, cfg, profile, deal: str, cities=None,
                 favorites: bool = False, can_apply: bool = False) -> dict:
    """suggest() for the homes to buy or rent in view: in these cities (all when none), and only
    the favourites when asked."""
    from listingtracker.homefigures import figures
    if not profile:
        return {"suggestions": [], "income": 0, "considered": 0}
    picked = set(cities or ())
    homes = []
    for lst in listings:
        if lst.deal != deal or (picked and (lst.city or "Unknown") not in picked):
            continue
        if favorites and not lst.favorited:
            continue
        snap = snapshots.get(lst.id)
        homes.append(blocks(snap, profile, deal, figures(snap, cfg, lst.city or "", deal == "rent")))
    return suggest(homes, profile, can_apply)
