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
    email: str = ""      # from an emailed invite: where the computer's new address goes too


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


def create(name: str, role: str, email: str = "") -> tuple[Share, str]:
    """A new key for one person's phone. The key is returned once, for the QR code."""
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}")
    key = secrets.token_urlsafe(32)
    share = Share(id=secrets.token_hex(6), name=name.strip()[:40] or "Shared phone", role=role,
                  hash=_hash(key), email=normal_email(email))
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


# --- Emailed invites ----------------------------------------------------------------------------
#
# An invite is emailed to one address. Its QR code holds no key, only an invite code. The phone
# that scans it must give the address the invite was sent to, and then the six-digit code the
# computer emails there, which proves the person can read that inbox. Only then is a key made, for
# that one phone: the invite is used up, so a forwarded or copied invite is worth nothing.

INVITE_DAYS = 7
CODE_MINUTES = 15
CODE_TRIES = 5      # wrong codes before that code stops working (a new one can be sent)
EMAIL_TRIES = 5     # wrong email addresses before the invite is cancelled
CODE_SENDS = 5      # codes emailed per invite
SEND_GAP = 60       # seconds between codes


class InviteError(Exception):
    """The invite can't go on; the message says why, in the person's words."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


@dataclass
class Invite:
    id: str
    name: str
    role: str
    email: str
    hash: str           # sha256 of the invite code in the QR code; the code itself isn't kept
    created: float = field(default_factory=time.time)
    expires: float = 0.0
    email_tries: int = 0
    sends: int = 0
    last_sent: float = 0.0
    code_hash: str = ""
    code_expires: float = 0.0
    code_tries: int = 0


def normal_email(email: str) -> str:
    return (email or "").strip().lower()


def valid_email(email: str) -> bool:
    import re
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email or ""))


def _live_invites(data: dict) -> list[dict]:
    """The invites not yet expired; expired ones are dropped from `data`."""
    now = time.time()
    data["invites"] = [i for i in data.get("invites", []) if i.get("expires", 0) > now]
    return data["invites"]


def invites() -> list[Invite]:
    out = []
    for i in _live_invites(_load()):
        try:
            out.append(Invite(**i))
        except TypeError:
            continue
    return out


def create_invite(name: str, role: str, email: str) -> tuple[Invite, str]:
    """A new invite for one person; its code is returned once, for the emailed QR code."""
    if role not in ROLES:
        raise ValueError(f"Unknown role {role!r}")
    email = normal_email(email)
    if not valid_email(email):
        raise ValueError("That isn't an email address")
    token = secrets.token_urlsafe(24)
    now = time.time()
    invite = Invite(id=secrets.token_hex(6), name=name.strip()[:40] or "Shared phone", role=role,
                    email=email, hash=_hash(token), created=now, expires=now + INVITE_DAYS * 86400)
    with _lock:
        data = _load()
        _live_invites(data).append(asdict(invite))
        _save(data)
    return invite, token


def cancel_invite(invite_id: str) -> bool:
    with _lock:
        data = _load()
        before = len(_live_invites(data))
        data["invites"] = [i for i in data["invites"] if i.get("id") != invite_id]
        _save(data)
        return len(data["invites"]) < before


def _find(data: dict, token: str) -> dict:
    digest = _hash(token or "")
    for i in _live_invites(data):
        if hmac.compare_digest(digest, i.get("hash", "")):
            return i
    raise InviteError("This invite has expired, was already used, or was cancelled. Ask for a "
                      "new one.", 404)


def _code_hash(invite: dict, code: str) -> str:
    return _hash(f"{invite['id']}:{invite['hash']}:{code}")


def start_invite(token: str, email: str, send_code) -> None:
    """Check the address the person gives is the one the invite went to, then email it a code
    with send_code(address, code). Too many wrong addresses cancel the invite."""
    with _lock:
        data = _load()
        invite = _find(data, token)
        now = time.time()
        if not hmac.compare_digest(normal_email(email).encode(), invite["email"].encode()):
            invite["email_tries"] = invite.get("email_tries", 0) + 1
            if invite["email_tries"] >= EMAIL_TRIES:
                data["invites"].remove(invite)
                _save(data)
                raise InviteError("That isn't the address this invite was sent to, so the invite "
                                  "has been cancelled. Ask for a new one.", 403)
            _save(data)
            raise InviteError("That isn't the email address this invite was sent to. Enter the "
                              "address the invite email came to.", 403)
        if invite.get("sends", 0) >= CODE_SENDS:
            raise InviteError("Too many codes have been sent for this invite. Ask for a new one.", 429)
        if now - invite.get("last_sent", 0) < SEND_GAP:
            raise InviteError("A code was sent less than a minute ago. Check your email, "
                              "including the spam folder, or try again in a minute.", 429)
        code = f"{secrets.randbelow(1_000_000):06d}"
        invite.update(sends=invite.get("sends", 0) + 1, last_sent=now, code_tries=0,
                      code_hash=_code_hash(invite, code), code_expires=now + CODE_MINUTES * 60)
        _save(data)
        invite_id, address = invite["id"], invite["email"]
    try:
        send_code(address, code)
    except Exception:
        with _lock:  # not sent: don't count it, and let them try again at once
            data = _load()
            for i in _live_invites(data):
                if i.get("id") == invite_id:
                    i.update(sends=max(0, i.get("sends", 1) - 1), last_sent=0, code_hash="")
            _save(data)
        raise


def finish_invite(token: str, code: str) -> tuple[Share, str]:
    """The code start_invite emailed, from the phone: makes that person's key, once."""
    with _lock:
        data = _load()
        invite = _find(data, token)
        if not invite.get("code_hash") or time.time() > invite.get("code_expires", 0):
            raise InviteError("That code has expired or stopped working. Tap Send a new code.", 410)
        code = "".join(c for c in str(code or "") if c.isdigit())
        if not hmac.compare_digest(_code_hash(invite, code), invite["code_hash"]):
            invite["code_tries"] = invite.get("code_tries", 0) + 1
            if invite["code_tries"] >= CODE_TRIES:
                invite["code_hash"] = ""
                _save(data)
                raise InviteError("That code was wrong too many times, so it stopped working. "
                                  "Tap Send a new code.", 403)
            _save(data)
            raise InviteError("That code isn't right. Check the newest email from Durham "
                              "Listings.", 403)
        data["invites"].remove(invite)
        key = secrets.token_urlsafe(32)
        share = Share(id=secrets.token_hex(6), name=invite["name"], role=invite["role"],
                      hash=_hash(key), email=invite["email"])
        data.setdefault("shares", []).append(asdict(share))
        _save(data)
    return share, key
