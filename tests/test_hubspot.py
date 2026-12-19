import httpx
import pytest

from vexinter.core.tools import (
    IndeterminateOutcome,
    OperationClass,
    OperationRequest,
)
from vexinter.hubspot import HubSpotClient, HubSpotCrm


def _client(handler):
    return HubSpotClient("pat-x", transport=httpx.MockTransport(handler))


def _req(args):
    return OperationRequest(tool="t", args=args)


def _contact(id_="1", email="a@b.c"):
    return {"id": id_, "properties": {
        "email": email, "firstname": "A", "lastname": "B"}}


def test_tools_declare_measured_contract():
    spec = HubSpotCrm(_client(
        lambda r: httpx.Response(200, json={"results": []}))
    ).tools()["create_contact"]
    assert spec.supports_idempotency is True
    assert spec.operation_class == OperationClass.IDEMPOTENT_WRITE


def test_create_returns_existing_on_search_hit():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        return httpx.Response(200, json={"results": [_contact()]})

    res = HubSpotCrm(_client(handler)).invoke(
        "create_contact", _req({"email": "a@b.c"}))
    assert res.ok and res.data["id"] == "1"
    assert seen == ["/crm/v3/objects/contacts/search"]


def test_create_posts_when_search_empty():
    def handler(request):
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={"results": []})
        assert request.url.path == "/crm/v3/objects/contacts"
        return httpx.Response(201, json=_contact("9"))

    res = HubSpotCrm(_client(handler)).invoke(
        "create_contact",
        _req({"email": "a@b.c", "firstname": "A", "lastname": "B"}))
    assert res.ok and res.data["id"] == "9"


def test_409_confirms_by_search():
    state = {"created": False}

    def handler(request):
        if request.url.path.endswith("/search"):
            results = [_contact("7")] if state["created"] else []
            return httpx.Response(200, json={"results": results})
        state["created"] = True
        return httpx.Response(409, json={
            "status": "error", "category": "CONFLICT",
            "message": "Contact already exists"})

    res = HubSpotCrm(_client(handler)).invoke(
        "create_contact", _req({"email": "a@b.c"}))
    assert res.ok and res.data["id"] == "7"


def test_5xx_is_indeterminate_and_4xx_definitive():
    def five(request):
        return httpx.Response(503, json={})

    with pytest.raises(IndeterminateOutcome):
        HubSpotCrm(_client(five)).invoke(
            "create_contact", _req({"email": "a@b.c"}))

    def four(request):
        if request.url.path.endswith("/search"):
            return httpx.Response(200, json={"results": []})
        return httpx.Response(400, json={
            "status": "error", "category": "VALIDATION_ERROR",
            "message": "Property email is invalid"})

    res = HubSpotCrm(_client(four)).invoke(
        "create_contact", _req({"email": "bad"}))
    assert not res.ok and "invalid" in res.error


def test_observe_is_eventually_consistent():
    def handler(request):
        return httpx.Response(200, json={"results": [_contact()]})

    obs = HubSpotCrm(_client(handler)).observe(
        {"type": "contact", "where": {"email": "a@b.c"}})
    assert obs.consistency == "eventual"
    assert obs.data["id"] == "1"
