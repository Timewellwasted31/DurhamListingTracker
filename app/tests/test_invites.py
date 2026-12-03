"""Emailed invites: only the person who can read the invited address gets a key, once."""

import asyncio
import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from listingtracker import accesskeys, addressmail, api, invitemail

OWNER = "owner-key-0123456789"
PAIR = {"url": "http://lan:8080", "urls": ["https://wan:8444"], "fp": "ab" * 32, "key": OWNER}


@pytest.fixture(autouse=True)
def keys(tmp_path, monkeypatch):
    monkeypatch.setattr(accesskeys, "PATH", tmp_path / "access_keys.json")
    monkeypatch.setattr(addressmail, "PATH", tmp_path / "address_mail.json")
    monkeypatch.setattr(api, "api_key", lambda: OWNER)
    monkeypatch.setattr(accesskeys, "owner_name", lambda: "Alex")


@pytest.fixture
def outbox(monkeypatch):
    sent = []
    monkeypatch.setattr(addressmail, "send", sent.append)
    monkeypatch.setattr(addressmail, "configured", lambda: True)
    return sent


def call(handler, body, scheme="https"):
    payload = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}
    r = Request({"type": "http", "scheme": scheme, "method": "POST", "path": "/api/invite",
                 "headers": [(b"content-type", b"application/json")], "query_string": b"",
                 "server": ("pc", 8444), "client": ("8.8.8.8", 5000)}, receive)
    return asyncio.run(handler(r))


def status(handler, body, scheme="https"):
    with pytest.raises(HTTPException) as e:
        call(handler, body, scheme)
    return e.value.status_code


def invited(outbox, email="Mom@Example.com", role="viewer"):
    invitemail.send_invite("Mom", role, email, PAIR)
    msg = outbox[-1]
    png = next(p for p in msg.iter_attachments()).get_content()
    return msg, png


def token_from(monkeypatch, outbox):
    """The invite code the QR picture holds, caught on its way into the picture."""
    seen = []
    real = addressmail.qr_png
    monkeypatch.setattr(addressmail, "qr_png", lambda data: seen.append(data) or real(data))
    invitemail.send_invite("Mom", "peer", "mom@example.com", PAIR)
    return json.loads(seen[-1])


def code_in(msg) -> str:
    import re
    return re.search(r"\b(\d{6})\b", msg["Subject"]).group(1)


def test_the_invite_email_holds_no_key_and_only_the_secure_address(monkeypatch, outbox):
    data = token_from(monkeypatch, outbox)
    msg = outbox[-1]
    assert msg["To"] == "mom@example.com" and "Alex" in msg["Subject"]
    assert set(data) == {"urls", "fp", "invite", "role", "name"} and data["urls"] == PAIR["urls"]
    assert OWNER not in msg.as_string() and "http://lan" not in msg.as_string()
    body = msg.get_body(("plain",)).get_content()
    assert invitemail.APP_DOWNLOAD in body and "mom@example.com" in body
    # the invite is kept only as a hash
    assert data["invite"] not in accesskeys.PATH.read_text(encoding="utf-8")


def test_only_the_invited_address_gets_a_code_and_then_a_key(monkeypatch, outbox):
    token = token_from(monkeypatch, outbox)["invite"]
    assert status(api.invite_start, {"invite": token, "email": "someone@else.com"}) == 403
    assert len(outbox) == 1  # nothing sent to the wrong address
    assert call(api.invite_start, {"invite": token, "email": " MOM@example.com "}) == {"sent": True}
    code_mail = outbox[-1]
    assert code_mail["To"] == "mom@example.com"
    code = code_in(code_mail)
    assert status(api.invite_finish, {"invite": token, "code": "000000" if code != "000000" else "111111"}) == 403
    got = call(api.invite_finish, {"invite": token, "code": code})
    assert got["role"] == "peer" and accesskeys.identify(got["key"], OWNER)[0] == "peer"
    share = accesskeys.shares()[0]
    assert share.name == "Mom" and share.email == "mom@example.com"
    # used up: the same invite and code can't make a second key
    assert status(api.invite_finish, {"invite": token, "code": code}) == 404
    assert status(api.invite_start, {"invite": token, "email": "mom@example.com"}) == 404
    assert accesskeys.invites() == []


def test_wrong_addresses_cancel_the_invite(monkeypatch, outbox):
    token = token_from(monkeypatch, outbox)["invite"]
    for _ in range(accesskeys.EMAIL_TRIES):
        assert status(api.invite_start, {"invite": token, "email": "guess@example.com"}) == 403
    assert status(api.invite_start, {"invite": token, "email": "mom@example.com"}) == 404


def test_wrong_codes_stop_the_code_and_codes_are_spaced(monkeypatch, outbox):
    token = token_from(monkeypatch, outbox)["invite"]
    call(api.invite_start, {"invite": token, "email": "mom@example.com"})
    code = code_in(outbox[-1])
    wrong = "123456" if code != "123456" else "654321"
    for _ in range(accesskeys.CODE_TRIES):
        status(api.invite_finish, {"invite": token, "code": wrong})
    assert status(api.invite_finish, {"invite": token, "code": code}) == 410
    # a new code only after a minute
    assert status(api.invite_start, {"invite": token, "email": "mom@example.com"}) == 429
    import time
    real = time.time
    monkeypatch.setattr(accesskeys.time, "time", lambda: real() + accesskeys.SEND_GAP + 1)
    call(api.invite_start, {"invite": token, "email": "mom@example.com"})
    assert call(api.invite_finish, {"invite": token, "code": code_in(outbox[-1])})["key"]


def test_invites_expire_and_can_be_cancelled(monkeypatch, outbox):
    token = token_from(monkeypatch, outbox)["invite"]
    accesskeys.cancel_invite(accesskeys.invites()[0].id)
    assert status(api.invite_start, {"invite": token, "email": "mom@example.com"}) == 404
    token = token_from(monkeypatch, outbox)["invite"]
    import time
    real = time.time
    monkeypatch.setattr(accesskeys.time, "time", lambda: real() + accesskeys.INVITE_DAYS * 86400 + 1)
    assert status(api.invite_start, {"invite": token, "email": "mom@example.com"}) == 404


def test_invites_only_over_https(monkeypatch, outbox):
    token = token_from(monkeypatch, outbox)["invite"]
    assert status(api.invite_start, {"invite": token, "email": "mom@example.com"}, scheme="http") == 403


def test_a_failed_code_email_can_be_tried_again_at_once(monkeypatch, outbox):
    token = token_from(monkeypatch, outbox)["invite"]

    def down(msg):
        raise addressmail.MailError("no network")
    monkeypatch.setattr(addressmail, "send", down)
    assert status(api.invite_start, {"invite": token, "email": "mom@example.com"}) == 503
    monkeypatch.setattr(addressmail, "send", outbox.append)
    assert call(api.invite_start, {"invite": token, "email": "mom@example.com"}) == {"sent": True}


def test_an_invite_that_couldnt_be_sent_isnt_kept(monkeypatch):
    monkeypatch.setattr(addressmail, "configured", lambda: True)

    def down(msg):
        raise addressmail.MailError("no network")
    monkeypatch.setattr(addressmail, "send", down)
    with pytest.raises(addressmail.MailError):
        invitemail.send_invite("Mom", "viewer", "mom@example.com", PAIR)
    assert accesskeys.invites() == []
    with pytest.raises(addressmail.MailError):  # no secure address: no invite
        invitemail.send_invite("Mom", "viewer", "mom@example.com", {"url": "http://lan:8080"})


def test_people_who_joined_by_email_get_the_new_address_once(monkeypatch, outbox):
    accesskeys.create("Mom", "viewer", "mom@example.com")
    accesskeys.create("Dad", "peer")  # no email: nothing to send
    invitemail.on_address("https://new:8444")
    invitemail.on_address("https://new:8444")
    assert [m["To"] for m in outbox] == ["mom@example.com"]
    assert "Alex" in outbox[0]["Subject"] and "new:8444" in outbox[0].get_body(("plain",)).get_content()
