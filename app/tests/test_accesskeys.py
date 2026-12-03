import asyncio

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from listingtracker import accesskeys, api

OWNER = "owner-key-0123456789"


@pytest.fixture(autouse=True)
def keys(tmp_path, monkeypatch):
    monkeypatch.setattr(accesskeys, "PATH", tmp_path / "access_keys.json")
    monkeypatch.setattr(api, "api_key", lambda: OWNER)


def request(key):
    headers = [(b"x-api-key", key.encode())] if key else []
    return Request({"type": "http", "scheme": "https", "method": "GET", "path": "/api/x",
                    "headers": headers, "query_string": b"", "server": ("pc", 8443),
                    "client": ("8.8.8.8", 5000)})


def run(dep, key):
    return asyncio.run(dep(request(key)))


def test_the_owner_key_is_admin_and_unknown_keys_are_refused():
    assert run(api.verify_api_key, OWNER) == "admin"
    for bad in ("", "nope", OWNER + "x"):
        with pytest.raises(HTTPException) as e:
            run(api.verify_api_key, bad)
        assert e.value.status_code == 401


def test_a_shared_key_is_kept_only_as_a_hash():
    share, key = accesskeys.create("Mom", "viewer")
    raw = accesskeys.PATH.read_text(encoding="utf-8")
    assert key not in raw and share.hash in raw
    assert accesskeys.role_for(key, OWNER) == "viewer"


@pytest.mark.parametrize("role,allowed", [
    ("viewer", {"viewer"}),
    ("peer", {"viewer", "peer"}),
    ("admin", {"viewer", "peer", "admin"}),
])
def test_each_role_reaches_only_its_level(role, allowed):
    _, key = accesskeys.create("Friend", role)
    for needed in accesskeys.ROLES:
        if needed in allowed:
            assert run(api.require(needed), key) == role
        else:
            with pytest.raises(HTTPException) as e:
                run(api.require(needed), key)
            assert e.value.status_code == 403


def test_removing_a_share_cuts_off_only_that_phone():
    a, key_a = accesskeys.create("A", "peer")
    _, key_b = accesskeys.create("B", "viewer")
    assert accesskeys.remove(a.id)
    with pytest.raises(HTTPException):
        run(api.verify_api_key, key_a)
    assert run(api.verify_api_key, key_b) == "viewer"
    assert run(api.verify_api_key, OWNER) == "admin"


def needs_by_route() -> dict:
    """{(methods, path): the least role each endpoint takes}."""
    import inspect
    table = {}
    for route in api.app.routes:
        for dep in getattr(getattr(route, "dependant", None), "dependencies", []):
            if dep.call is api.verify_api_key:
                table[(tuple(route.methods), route.path)] = "viewer"
            else:
                role = inspect.getclosurevars(dep.call).nonlocals.get("role")
                if role:
                    table[(tuple(route.methods), route.path)] = role
    return table


def test_the_sensitive_endpoints_need_the_right_role():
    needs = needs_by_route()
    assert needs[(("GET",), "/api/site-sign-in")] == "admin"
    assert needs[(("POST",), "/api/profiles/active")] == "admin"
    assert needs[(("POST",), "/api/listings/{listing_id}/favorite")] == "peer"
    assert needs[(("POST",), "/api/operations/{job}")] == "peer"
    assert needs[(("POST",), "/api/scan-comparables")] == "peer"
    assert needs[(("GET",), "/api/listings")] == "viewer"


def test_last_used_is_recorded():
    share, key = accesskeys.create("Dad", "viewer")
    accesskeys.role_for(key, OWNER)
    assert accesskeys.shares()[0].last_used > 0
