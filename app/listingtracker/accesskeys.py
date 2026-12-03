"""Keys for phones the owner shares the listings with, each with its own level of access.

The computer's own key (remote.api_key) is the owner's and can do everything. Shared keys are
made one at a time for a person, shown once as a QR code, and kept here only as a hash, so this
file never holds a usable key. Removing one cuts that phone off without touching any other.

Roles, from least to most:
  viewer  sees the listings, but nothing personal: the owner's finances (or what's worked out
          from them), notes on listings, or where they live and work
  peer    also sees the buyer profile and finances, favourites, rescans comparables and runs
          Recheck and Search
  admin   also changes the buyer profile, and gets the computer's saved site sign-ins (e.g. Strata)
"""

from __future__ import annotations

import getpass
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from typing import Optional

from listingtracker.paths import DATA_DIR

PATH = DATA_DIR / "access_keys.json"
ROLES = ("viewer", "peer", "admin")
ROLE_LABELS = {"viewer": "Viewer", "peer": "Peer", "admin": "Admin"}
ROLE_HELP = {
    "viewer": "Sees your listings, details and photos. Can't change anything, and never sees "
              "anything personal: your finances or what's worked out from them (monthly costs, "
              "whether you qualify, your budget, offers), your notes, or where you live and work "
              "(no Commute tab).",
    "peer": "Also sees your buyer profile and finances (but can't change them), stars favourites, "
            "rescans comparables and runs Recheck and Search on this computer. Your saved site "
            "sign-ins stay yours.",
    "admin": "Everything you can do, including changing your buyer profile and finances, switching "
             "profiles, and opening listings with your saved site sign-ins (e.g. Strata).",
}
LAST_USED_EVERY = 600  # seconds between saves of when a key was last used

_lock = threading.Lock()


@dataclass
class Share:
    id: str
    name: str            # whose phone, as the owner called it
    role: str
    hash: str            # sha256 of the key; the key itself is never kept
    created: float = field(default_factory=time.time)
    last_used: float = 0.0


def rank(role: str) -> int:
    return ROLES.index(role) if role in ROLES else -1


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _load() -> dict:
    try:
        data = json.loads(PATH.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(data: dict) -> None:
    PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, PATH)


def shares() -> list[Share]:
    out = []
    for s in _load().get("shares", []):
        try:
            out.append(Share(**s))
        except TypeError:
            continue
    return out


OWNER_ID = "owner"


def owner_name() -> str:
    """What the owner's comments and offers are signed with."""
    saved = _load().get("owner_name", "")
    if saved:
        return saved
    try:
        return getpass.getuser()
    except Exception:
        return "Owner"


def set_owner_name(text: str) -> None:
    with _lock:
        data = _load()
        data["owner_name"] = text.strip()[:40]
        _save(data)


def label() -> str:
    """What the listings are called on the phones they're shared with."""
    saved = _load().get("label", "")
    if saved:
        return saved
    try:
        return f"{getpass.getuser()}'s listings"
    except Exception:
        return "Durham Listings"


def set_label(text: str) -> None:
    with _lock:
        data = _load()
        data["label"] = text.strip()[:60]
        _save(data)


def create(name: str, role: str) -> tuple[Share, str]:
    """A new key for one person's phone. The key is returned once, for the QR code."""
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}")
    key = secrets.token_urlsafe(32)
    share = Share(id=secrets.token_hex(6), name=name.strip()[:40] or "Shared phone", role=role,
                  hash=_hash(key))
    with _lock:
        data = _load()
        data.setdefault("shares", []).append(asdict(share))
        _save(data)
    return share, key


def remove(share_id: str) -> bool:
    with _lock:
        data = _load()
        kept = [s for s in data.get("shares", []) if s.get("id") != share_id]
        if len(kept) == len(data.get("shares", [])):
            return False
        data["shares"] = kept
        _save(data)
        return True


def identify(key: str, owner_key: str) -> Optional[tuple[str, str, str]]:
    """(role, person's id, person's name) for a key, or None if it isn't one of this computer's.
    The id stays the same for as long as the key is shared; comments and offers carry it."""
    if not key:
        return None
    if hmac.compare_digest(key, owner_key):
        return "admin", OWNER_ID, owner_name()
    digest = _hash(key)
    for s in shares():
        if hmac.compare_digest(digest, s.hash):
            _touch(s)
            return (s.role, s.id, s.name) if s.role in ROLES else None
    return None


def role_for(key: str, owner_key: str) -> Optional[str]:
    """The role a key carries, or None if it isn't one of this computer's."""
    found = identify(key, owner_key)
    return found[0] if found else None


def _touch(share: Share) -> None:
    now = time.time()
    if now - share.last_used < LAST_USED_EVERY:
        return
    with _lock:
        data = _load()
        for s in data.get("shares", []):
            if s.get("id") == share.id:
                s["last_used"] = now
        _save(data)
