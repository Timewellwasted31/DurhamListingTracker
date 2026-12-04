"""Sharing from an Admin's phone: invites emailed from the computer or sent from the phone."""

import asyncio
import base64
import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from listingtracker import accesskeys, addressmail, api, invitemail

PAIR = {"urls": ["https://wan:8444"], "fp": "ab" * 32}


class Remote:
    fingerprint = PAIR["fp"]

    def urls(self):
        return PAIR["urls"]


@pytest.fixture(autouse=True)
def setup(tmp_path, monkeypatch):
    monkeypatch.setattr(accesskeys, "PATH", tmp_path / "access_keys.json")
    monkeypatch.setattr(addressmail, "PATH", tmp_path / "address_mail.json")
    monkeypatch.setattr(accesskeys, "owner_name", lambda: "Alex")
    monkeypatch.setattr(api, "_remote", Remote())
    monkeypatch.setattr(addressmail, "configured", lambda: True)


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(addressmail, "send", sent.append)
    return sent


def request(body=None, who="phone1"):
    payload = json.dumps(body or {}).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}
    return Request({"type": "http", "scheme": "https", "method": "POST", "path": "/api/sharing",
                    "headers": [(b"content-type", b"application/json")], "query_string": b"",
                    "state": {"role": "admin", "who": who, "who_name": "Alex's phone"}}, receive)


def invite(body, who="phone1"):
    return asyncio.run(api.create_sharing_invite(request(body, who), _="admin"))


MOM = {"name": "Mom", "email": "Mom@Example.com", "role": "viewer"}


def test_an_admin_phone_has_the_computer_email_an_invite(outbox):
    out = invite({**MOM, "via": "computer"})
    assert [m["To"] for m in outbox] == ["mom@example.com"]
    assert out["invites"][0]["email"] == "mom@example.com" and "email" not in out
    assert out["can_email"] and out["secure"] and [r["role"] for r in out["roles"]] == list(accesskeys.ROLES)


def test_or_gets_the_email_to_send_from_its_own_email_app(outbox, monkeypatch):
    seen = []
    real = addressmail.qr_png
    monkeypatch.setattr(addressmail, "qr_png", lambda data: seen.append(data) or real(data))
    out = invite({**MOM, "via": "phone"})
    assert outbox == []  # nothing sent by the computer
    mail = out["email"]
    assert mail["to"] == "mom@example.com" and "Alex" in mail["subject"]
    assert invitemail.APP_DOWNLOAD in mail["text"] and mail["filename"] == invitemail.INVITE_PICTURE
    assert base64.b64decode(mail["picture"]).startswith(b"\x89PNG")
    # the picture holds a working invite: only Mom's address gets a code
    token = json.loads(seen[-1])["invite"]
    accesskeys.start_invite(token, "mom@example.com", lambda email, code: outbox.append((email, code)))
    assert outbox[0][0] == "mom@example.com"


@pytest.mark.parametrize("bad", [
    {**MOM, "via": "carrier pigeon"}, {**MOM, "role": "owner", "via": "phone"},
    {**MOM, "email": "not an email", "via": "phone"}, {**MOM, "name": " ", "via": "phone"},
    {"email": "a@b.co", "role": "viewer", "via": "phone"},
])
def test_incomplete_invites_are_refused(outbox, bad):
    with pytest.raises(HTTPException) as e:
        invite(bad)
    assert e.value.status_code == 400 and accesskeys.invites() == []


def test_no_invite_without_the_computers_email_or_a_secure_address(outbox, monkeypatch):
    monkeypatch.setattr(addressmail, "configured", lambda: False)
    with pytest.raises(HTTPException) as e:
        invite({**MOM, "via": "phone"})
    assert e.value.status_code == 503
    monkeypatch.setattr(addressmail, "configured", lambda: True)
    monkeypatch.setattr(api, "_remote", None)
    with pytest.raises(HTTPException) as e:
        invite({**MOM, "via": "phone"})
    assert e.value.status_code == 503 and accesskeys.invites() == []


def test_cancel_an_invite_and_remove_a_shared_phone_but_not_this_one(outbox):
    invite({**MOM, "via": "computer"})
    out = api.cancel_sharing_invite(accesskeys.invites()[0].id, request(), _="admin")
    assert out["invites"] == []
    dad, _ = accesskeys.create("Dad", "peer")
    me, _ = accesskeys.create("Alex's phone", "admin")
    view = api.get_sharing(request(who=me.id), _="admin")
    assert {s["name"]: s["me"] for s in view["shares"]} == {"Dad": False, "Alex's phone": True}
    with pytest.raises(HTTPException) as e:
        api.remove_sharing(me.id, request(who=me.id), _="admin")
    assert e.value.status_code == 409
    out = api.remove_sharing(dad.id, request(who=me.id), _="admin")
    assert [s["name"] for s in out["shares"]] == ["Alex's phone"]


def test_key_check_says_whose_listings_a_shared_phone_sees():
    dad, _ = accesskeys.create("Dad", "peer")
    shared = api.key_check(request(who=dad.id), role="peer")
    assert shared["shared"] is True and shared["owner"] == "Alex" and shared["role"] == "peer"
    own = api.key_check(request(who=accesskeys.OWNER_ID), role="admin")
    assert own["shared"] is False


def test_the_invite_email_walks_them_through_installing_and_the_apps_steps(outbox):
    invite({**MOM, "via": "computer"})
    body = outbox[-1].get_body(("plain",)).get_content()
    for words in ("Allow from this source", "Install anyway", "Get started", "mom@example.com",
                  "Use the QR code picture", "6-digit code"):
        assert words in body, words
