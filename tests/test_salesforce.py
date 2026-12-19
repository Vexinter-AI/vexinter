import httpx
import pytest

from vexinter.core.tools import (
    IndeterminateOutcome,
    OperationClass,
    OperationRequest,
)
from vexinter.salesforce import SalesforceClient, SalesforceCrm


def _client(handler, **kw):
    return SalesforceClient("example.my.salesforce.com", "id", "secret",
                            "u@x.com", "pw+token",
                            transport=httpx.MockTransport(handler), **kw)


def _auth_then_api(api_handler):
    def handler(request):
        if request.url.path == "/services/oauth2/token":
            return httpx.Response(200, json={
                "access_token": "tok", "instance_url":
                "https://example.my.salesforce.com",
                "expires_in": 7200})
        return api_handler(request)
    return handler


def _req(args):
    return OperationRequest(tool="t", args=args)


def _account(id_="001x", name="Acme"):
    return {"Id": id_, "Name": name, "IsDeleted": False}


def test_tools_declare_measured_contract():
    spec = SalesforceCrm(_client(_auth_then_api(
        lambda r: httpx.Response(200, json={"records": []}))
    )).tools()["create_account"]
    assert spec.supports_idempotency is True
    assert spec.operation_class == OperationClass.IDEMPOTENT_WRITE


def test_create_returns_existing_on_soql_hit():
    seen = []

    def api(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={
            "records": [_account()], "done": True})

    res = SalesforceCrm(_client(_auth_then_api(api))).invoke(
        "create_account", _req({"name": "Acme"}))
    assert res.ok and res.data["id"] == "001x"
    assert seen == ["/services/data/v62.0/query/"]


def test_create_posts_when_query_empty():
    paths = []

    def api(request):
        paths.append((request.method, request.url.path))
        if request.url.path.endswith("/query/"):
            return httpx.Response(200, json={"records": [], "done": True})
        return httpx.Response(201, json={"id": "001y", "success": True})

    res = SalesforceCrm(_client(_auth_then_api(api))).invoke(
        "create_account", _req({"name": "Acme"}))
    assert res.ok and res.data["id"] == "001y"
    assert paths[-1] == ("POST", "/services/data/v62.0/sobjects/Account")


def test_soql_string_is_escaped():
    captured = {}

    def api(request):
        if request.url.path.endswith("/query/"):
            captured["q"] = request.url.params["q"]
            return httpx.Response(200, json={"records": [], "done": True})
        return httpx.Response(201, json={"id": "001y", "success": True})

    SalesforceCrm(_client(_auth_then_api(api))).invoke(
        "create_account", _req({"name": "O'Brien \\ Co"}))
    assert "O\\'Brien \\\\ Co" in captured["q"]


def test_401_refreshes_token_once():
    calls = {"auth": 0, "api": 0}

    def handler(request):
        if request.url.path == "/services/oauth2/token":
            calls["auth"] += 1
            return httpx.Response(200, json={
                "access_token": f"tok{calls['auth']}",
                "instance_url":
                "https://example.my.salesforce.com",
                "expires_in": 7200})
        calls["api"] += 1
        if calls["api"] == 1:
            return httpx.Response(401, json=[])
        return httpx.Response(200, json={"records": [], "done": True})

    SalesforceCrm(_client(handler)).invoke(
        "create_account", _req({"name": "Acme"}))
    # the 401 forces one re-auth before the retried request succeeds
    assert calls["auth"] == 2 and calls["api"] >= 1


def test_5xx_is_indeterminate():
    def api(request):
        return httpx.Response(503, json={"message": "unavailable"})

    with pytest.raises(IndeterminateOutcome):
        SalesforceCrm(_client(_auth_then_api(api))).invoke(
            "create_account", _req({"name": "Acme"}))


def test_observe_is_strong():
    def api(request):
        return httpx.Response(200, json={
            "records": [_account()], "done": True})

    obs = SalesforceCrm(_client(_auth_then_api(api))).observe(
        {"type": "account", "where": {"name": "Acme"}})
    assert obs.consistency == "strong"
    assert obs.data["id"] == "001x"


def test_client_credentials_grant_sends_only_client_creds():
    bodies = []

    def handler(request):
        if request.url.path == "/services/oauth2/token":
            bodies.append(dict(httpx.QueryParams(
                request.content.decode())))
            return httpx.Response(200, json={
                "access_token": "tok", "instance_url":
                "https://example.my.salesforce.com",
                "expires_in": 7200})
        return httpx.Response(200, json={"records": [], "done": True})

    c = SalesforceClient("example.my.salesforce.com", "id", "secret",
                         grant="client_credentials",
                         transport=httpx.MockTransport(handler))
    assert c._grant == "client_credentials"
    SalesforceCrm(c).observe({"where": {"name": "Acme"}})
    assert bodies[0]["grant_type"] == "client_credentials"
    assert "username" not in bodies[0] and "password" not in bodies[0]


def test_password_grant_still_default_with_user_creds():
    bodies = []

    def handler(request):
        if request.url.path == "/services/oauth2/token":
            bodies.append(dict(httpx.QueryParams(
                request.content.decode())))
            return httpx.Response(200, json={
                "access_token": "tok", "instance_url":
                "https://example.my.salesforce.com",
                "expires_in": 7200})
        return httpx.Response(200, json={"records": [], "done": True})

    c = _client(handler)
    assert c._grant == "password"
    SalesforceCrm(c).observe({"where": {"name": "Acme"}})
    assert bodies[0]["grant_type"] == "password"
    assert bodies[0]["username"] == "u@x.com"
    assert bodies[0]["password"] == "pw+token"
