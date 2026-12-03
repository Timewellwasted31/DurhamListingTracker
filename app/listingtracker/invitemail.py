"""The emails that share the listings with someone: the invite, the code that confirms the
invite reached their inbox (accesskeys), and the computer's new address when it changes.

They are sent from the owner's own email account, the one set up for the recovery email
(addressmail). The invite's QR code holds no key, only an invite code that works once, from the
address it was sent to, with a code emailed there; so the invite email itself can't let anyone
else in.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from email.message import EmailMessage
from html import escape

from listingtracker import accesskeys, addressmail

logger = logging.getLogger(__name__)

# The phone app, for someone who doesn't have it yet: every release carries it under this name
APP_DOWNLOAD = ("https://github.com/Timewellwasted31/DurhamListingTracker/releases/latest/"
                "download/DurhamListings.apk")
INVITE_PICTURE = "durham-listings-invite.png"


def _date(ts: float) -> str:
    d = datetime.fromtimestamp(ts)
    return f"{d:%B} {d.day}"


def invite_payload(pair_data: dict, token: str, role: str) -> str:
    """What the invite's QR code holds: the computer's secure addresses and certificate, and the
    invite code. Not the plain home-network address: the key the invite turns into must only
    ever travel encrypted."""
    if not pair_data.get("urls") or not pair_data.get("fp"):
        raise addressmail.MailError(
            "This computer can't be reached securely yet, so an invite can't be sent. Check "
            "Pair Mobile shows an internet (https) address.")
    data = {"urls": pair_data["urls"], "fp": pair_data["fp"], "invite": token, "role": role,
            "name": accesskeys.label()}
    return json.dumps(data, separators=(",", ":"))


def _message(to: str, subject: str, text: str, html: str) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["To"] = to
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")
    return msg


def compose_invite(invite: accesskeys.Invite, payload: str) -> EmailMessage:
    owner = accesskeys.owner_name()
    role = accesskeys.ROLE_LABELS[invite.role]
    steps = [
        ("On your Android phone, download and install the Durham Listings app: ", APP_DOWNLOAD,
         " Your phone may ask you to allow installing apps from your browser."),
        ("Save the QR code picture attached to this email to your phone.", "", ""),
        ("Open the app, tap Use a screenshot of the QR code, and pick the picture. (Reading this "
         "on a computer? Tap Scan QR Code in the app and point your phone at the picture on the "
         "screen instead.)", "", ""),
        (f"Enter this email address ({invite.email}). The app emails you a 6-digit code: type "
         "it in.", "", ""),
    ]
    opening = (f"{owner} invited you to see the house listings they've found, in the Durham "
               f"Listings app ({role} access).")
    closing = (f"The invite works once, on one phone, and only with this email address, until "
               f"{_date(invite.expires)}.")
    text = (f"Hi {invite.name},\n\n{opening}\n\n"
            + "".join(f"{i}. {a}{link}{b}\n" for i, (a, link, b) in enumerate(steps, 1))
            + f"\n{closing}\n")
    html = (f"<p>Hi {escape(invite.name)},</p><p>{escape(opening)}</p><ol>"
            + "".join(f"<li>{escape(a)}" + (f'<a href="{link}">{link}</a>' if link else "")
                      + f"{escape(b)}</li>" for a, link, b in steps)
            + f"</ol><p>{escape(closing)}</p>")
    msg = _message(invite.email, f"{owner} shared their house listings with you", text, html)
    msg.add_attachment(addressmail.qr_png(payload), maintype="image", subtype="png",
                       filename=INVITE_PICTURE)
    return msg


def send_invite(name: str, role: str, email: str, pair_data: dict) -> accesskeys.Invite:
    """Make an invite and email it; raises MailError (nothing is kept then) or ValueError."""
    if not addressmail.configured():
        raise addressmail.MailError("Set up your email first: Pair Mobile → Recovery email. "
                                    "Invites are sent from that account.")
    invite, token = accesskeys.create_invite(name, role, email)
    try:
        addressmail.send(compose_invite(invite, invite_payload(pair_data, token, role)))
    except Exception:
        accesskeys.cancel_invite(invite.id)
        raise
    return invite


def send_code(email: str, code: str) -> None:
    owner = accesskeys.owner_name()
    text = (f"Your code to see {owner}'s listings in the Durham Listings app is:\n\n{code}\n\n"
            "Type it into the app. It works for 15 minutes. If you didn't ask for it, ignore "
            "this email.\n")
    html = (f"<p>Your code to see {escape(owner)}'s listings in the Durham Listings app is:</p>"
            f'<p style="font-family:Consolas,monospace;font-size:28px;font-weight:bold;'
            f'letter-spacing:4px">{code}</p>'
            "<p>Type it into the app. It works for 15 minutes. If you didn't ask for it, "
            "ignore this email.</p>")
    addressmail.send(_message(email, f"Durham Listings code: {code}", text, html))


def on_address(url: str) -> None:
    """The computer's address changed: email it to everyone who joined by an emailed invite,
    once per address. A failed email is tried again on the next check."""
    state = addressmail.load_state()
    mailed = state.get("friends_mailed", {})
    people = [s for s in accesskeys.shares() if s.email]
    changed = False
    for share in people:
        if mailed.get(share.id) == url:
            continue
        msg = addressmail.compose(state.get("email", ""), url, to=share.email,
                                  owner=accesskeys.owner_name())
        try:
            addressmail.send(msg)
        except Exception as e:  # MailError is worded for the user and never holds the password
            logger.warning("Couldn't email the new address to a shared phone (%s)",
                           e if isinstance(e, addressmail.MailError) else type(e).__name__)
            continue
        mailed[share.id] = url
        changed = True
    ids = {s.id for s in people}
    if changed or set(mailed) - ids:
        state = addressmail.load_state()  # sending may have saved the mail server meanwhile
        state["friends_mailed"] = {k: v for k, v in mailed.items() if k in ids}
        addressmail.save_state(state)
