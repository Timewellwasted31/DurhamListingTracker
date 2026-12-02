import json

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from listingtracker import api, siteaccounts

SAVED = {
    "cookies": [{"name": "pref", "value": "1", "domain": "strata.ca", "path": "/", "expires": -1,
                 "secure": False, "httpOnly": False, "sameSite": "Lax"},
                {"name": "other", "value": "x", "domain": ".google.com", "path": "/"}],
    "origins": [{"origin": "https://strata.ca", "localStorage": [{"name": "auth", "value": "t"}]},
                {"origin": "https://accounts.google.com", "localStorage": [{"name": "g", "value": "y"}]}],
}


def request(scheme="https", client="8.8.8.8"):
    return Request({"type": "http", "scheme": scheme, "method": "GET", "path": "/api/site-sign-in",
                    "headers": [], "query_string": b"", "server": ("pc", 8443), "client": (client, 5000)})


@pytest.fixture
def signed_in(monkeypatch):
    monkeypatch.setattr(siteaccounts, "is_signed_in", lambda key: key == "strata")
    monkeypatch.setattr(siteaccounts, "load_session", lambda key: SAVED)


def test_the_phone_gets_only_the_listing_sites_sign_in(signed_in):
    out = json.loads(api.site_sign_in("https://strata.ca/toronto/1-main-st", request()).body)
    assert out["site"] == "Strata" and "strata.ca" in out["domains"]
    assert [c["name"] for c in out["cookies"]] == ["pref"]
    assert out["storage"] == {"https://strata.ca": {"auth": "t"}}


def test_nothing_for_a_site_the_computer_isnt_signed_in_to(signed_in):
    assert api.site_sign_in("https://www.zolo.ca/x", request()) == {}
    assert api.site_sign_in("https://example.com/x", request()) == {}


def test_never_sent_unencrypted(signed_in):
    for client in ("8.8.8.8", "192.168.1.20", "127.0.0.1"):
        with pytest.raises(HTTPException):
            api.site_sign_in("https://strata.ca/x", request(scheme="http", client=client))


def test_a_google_sign_in_used_on_the_site_is_never_sent(signed_in, monkeypatch):
    google = {
        "cookies": SAVED["cookies"] + [
            {"name": n, "value": "secret", "domain": d, "path": "/"}
            for n, d in (("SID", ".google.com"), ("__Secure-3PSID", ".google.com"),
                         ("LSID", "accounts.google.com"), ("NID", ".google.ca"))],
        "origins": SAVED["origins"] + [{"origin": "https://accounts.google.com",
                                        "localStorage": [{"name": "id_token", "value": "secret"}]}],
    }
    monkeypatch.setattr(siteaccounts, "load_session", lambda key: google)
    body = api.site_sign_in("https://strata.ca/x", request()).body.decode()
    assert "secret" not in body and "google.c" not in body
