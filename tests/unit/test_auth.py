"""API の認証と認可。トークンは手元の鍵で署名し、鍵の配布だけを代役にする。"""
from __future__ import annotations

import json
import time

import httpx
import jwt
import pytest
import respx
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from workorder import state
from workorder.auth import Auth
from workorder.main import app

ISS = "https://sso.test/realms/building-os"
KEY, OTHER = (rsa.generate_private_key(public_exponent=65537, key_size=2048) for _ in range(2))


def jwk(key=KEY, kid="k1", **over) -> dict:
    return {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": kid, "alg": "RS256",
            "use": "sig", **over}


def token(*roles, key=KEY, kid="k1", drop=(), **over) -> str:
    claims = {"iss": ISS, "aud": ["workorder", "account"], "sub": "u1", "typ": "Bearer", "exp": time.time() + 300,
              "realm_access": {"roles": list(roles)}, **over}
    return jwt.encode({k: v for k, v in claims.items() if k not in drop}, key, "RS256", headers={"kid": kid})


def bearer(value: str) -> dict:
    return {"Authorization": f"Bearer {value}"}


VIEWER, OPERATOR = "workorder-viewer", "workorder-operator"
ISSUE = {"title": "空調故障", "issue_type": "FacilityAsset"}


@pytest.fixture
def certs():
    with respx.mock:
        yield respx.get(f"{ISS}/protocol/openid-connect/certs").respond(json={"keys": [jwk()]})


@pytest.fixture
def http(certs):
    state.auth = Auth(ISS)
    return TestClient(app)


def test_every_route_except_the_screen_and_health_needs_a_token(http):
    public = {"/healthz", "/auth/config"}
    routes = [(m, r.path) for r in app.routes if isinstance(r, APIRoute) for m in r.methods]
    assert len(routes) > 40
    for method, path in [*routes, ("GET", "/docs"), ("GET", "/openapi.json"), ("OPTIONS", "/issues"),
                         ("POST", "/healthz"), ("GET", "/dashboardx"), ("GET", "/none")]:
        status = http.request(method, path).status_code
        assert (status == 200) if (method, path) in {("GET", p) for p in public} else (status == 401), (method, path)
    assert http.get("/dashboard/").status_code == http.get("/dashboard/src/auth.js").status_code == 200
    # 画面のパスを経由して API に回り込めない
    assert http.get("/dashboard/../issues").status_code == 401
    assert http.get("/dashboard/%2e%2e/issues").status_code in (401, 404)


def test_host_header_does_not_make_the_api_public(http):
    for host in ("app/dashboard/", "app/dashboard/?", "app/healthz?"):
        assert http.get("/issues", headers={"Host": host}).status_code == 401, host


@pytest.mark.parametrize(("roles", "read", "write"), [
    ([VIEWER], 200, 403), ([OPERATOR], 200, 201), ([VIEWER, OPERATOR], 200, 201),
    ([], 403, 403), (["portal-office-user", "building-os-admin"], 403, 403),
])
def test_roles(http, roles, read, write):
    headers = bearer(token(*roles))
    assert http.get("/issues", headers=headers).status_code == read
    assert http.post("/issues", json=ISSUE, headers=headers).status_code == write
    assert len(state.issues) == (write == 201)


@pytest.mark.parametrize("bad", [
    lambda: token(OPERATOR, key=OTHER),
    lambda: token(OPERATOR, kid="unknown"),
    lambda: token(OPERATOR, exp=time.time() - 60),
    lambda: token(OPERATOR, iss="https://sso.test/realms/other"),
    lambda: token(OPERATOR, aud=["tenant-portal", "api-server"]),
    lambda: token(OPERATOR, typ="ID"),
    lambda: token(OPERATOR, drop=["exp"]),
    lambda: token(OPERATOR, drop=["aud"]),
    lambda: token(OPERATOR, drop=["sub"]),
    lambda: jwt.encode({"iss": ISS, "aud": "workorder", "sub": "u1", "exp": time.time() + 300,
                        "realm_access": {"roles": [OPERATOR]}}, "x" * 32, "HS256", headers={"kid": "k1"}),
    lambda: jwt.encode({"iss": ISS, "aud": "workorder", "sub": "u1", "exp": time.time() + 300,
                        "realm_access": {"roles": [OPERATOR]}}, None, "none", headers={"kid": "k1"}),
    lambda: "not-a-jwt",
    lambda: "",
], ids=["signature", "kid", "expired", "issuer", "audience", "id-token", "no-exp", "no-aud", "no-sub", "hs256", "none",
        "garbage", "empty"])
def test_bad_tokens_are_refused(http, bad):
    resp = http.get("/issues", headers=bearer(bad()))
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"
    assert http.get("/issues", headers=bearer(token(VIEWER))).status_code == 200


@pytest.mark.parametrize("access", [None, [], "workorder-operator", {"roles": None}, {"roles": "workorder-operator"}])
def test_malformed_roles_grant_nothing(http, access):
    assert http.get("/issues", headers=bearer(token(realm_access=access))).status_code == 403


def test_keys_are_cached_and_a_new_key_is_picked_up(http, certs, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr("workorder.auth.time.monotonic", lambda: clock[0])

    def get(**over) -> int:
        return http.get("/issues", headers=bearer(token(VIEWER, **over))).status_code

    assert [get(), get(), certs.call_count] == [200, 200, 1]
    certs.respond(json={"keys": [jwk(OTHER, "k2"), jwk(kid="enc", use="enc", alg="RSA-OAEP")]})
    assert [get(key=OTHER, kid="k2"), certs.call_count] == [401, 1]  # 直後は取り直さない
    clock[0] += 11
    assert [get(key=OTHER, kid="k2"), get(), certs.call_count] == [200, 401, 2]
    certs.mock(side_effect=httpx.ConnectError("down"))
    clock[0] += 4000
    assert [get(key=OTHER, kid="k2"), certs.call_count] == [200, 3]  # 取り直せない間は前の鍵で続ける


def test_unreachable_keys_are_not_reported_as_a_bad_token(http, certs):
    certs.respond(500)
    assert http.get("/issues", headers=bearer(token(VIEWER))).status_code == 503


def test_changes_are_logged_with_the_user(http, caplog):
    caplog.set_level("INFO")
    http.post("/issues", json=ISSUE, headers=bearer(token(OPERATOR)))
    assert "audit: POST /issues by u1 -> 201" in caplog.text


@pytest.mark.parametrize(("env", "ok"), [
    ({"WO_AUTH": ""}, False), ({"WO_AUTH": "off"}, True), ({"WO_AUTH": "on"}, False),
    ({"WO_AUTH": "", "WO_AUTH_ISSUER": ISS}, True), ({"WO_AUTH": "off", "WO_AUTH_ISSUER": ISS}, False),
])
def test_startup_needs_an_explicit_choice(bos, monkeypatch, env, ok):
    monkeypatch.setenv("BUILDING_OS_URL", bos.url)
    monkeypatch.setenv("BUILDING_OS_TOKEN", "t1")
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    if not ok:
        with pytest.raises(RuntimeError, match="WO_AUTH"), TestClient(app):
            pass
        return
    with TestClient(app) as http:
        on = "WO_AUTH_ISSUER" in env
        expected = {"enabled": True, "issuer": ISS, "client_id": "workorder"} if on else {"enabled": False}
        assert http.get("/auth/config").json() == expected
        assert http.get("/issues").status_code == (401 if on else 200)


def test_requests_before_startup_are_refused():
    state.auth = None
    assert TestClient(app).get("/issues").status_code == 503
