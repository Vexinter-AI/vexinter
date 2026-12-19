import httpx
import pytest

from vexinter.core.tools import (
    IndeterminateOutcome,
    OperationClass,
    OperationRequest,
)
from vexinter.stripe import StripeBilling, StripeClient, StripeCrm


def _client(handler):
    return StripeClient("sk_test_x", transport=httpx.MockTransport(handler))


def _req(args, key="k1"):
    return OperationRequest(tool="t", args=args, idempotency_key=key)


def _customer(id_="cus_1", email="a@b.c"):
    return {"id": id_, "email": email, "name": "N", "object": "customer"}


def _pi(id_="pi_1", customer="cus_1", status="succeeded"):
    return {"id": id_, "customer": customer, "amount": 1500,
            "currency": "usd", "status": status, "object": "payment_intent"}


def test_tools_declare_measured_contract():
    crm = StripeCrm(_client(lambda r: httpx.Response(200, json={"data": []})))
    billing = StripeBilling(_client(lambda r: httpx.Response(200, json={})))
    cc = crm.tools()["create_customer"]
    cp = billing.tools()["create_payment"]
    rp = billing.tools()["refund_payment"]
    assert cc.supports_idempotency is True
    assert cc.operation_class == OperationClass.IDEMPOTENT_WRITE
    assert cp.supports_idempotency is True
    assert cp.operation_class == OperationClass.REVERSIBLE_WRITE
    assert cp.compensation.tool == "billing.refund_payment"
    assert rp.operation_class == OperationClass.EFFECTFUL_IRREVERSIBLE


def test_create_customer_sends_form_and_idempotency_key():
    seen = {}

    def handler(request):
        seen["path"] = request.url.path
        seen["idem"] = request.headers.get("idempotency-key")
        seen["ctype"] = request.headers.get("content-type", "")
        return httpx.Response(200, json=_customer())

    res = StripeCrm(_client(handler)).invoke(
        "create_customer", _req({"email": "a@b.c", "name": "N"}))
    assert res.ok and res.data["id"] == "cus_1"
    assert seen["path"] == "/v1/customers"
    assert seen["idem"] == "k1"
    assert "x-www-form-urlencoded" in seen["ctype"]


def test_create_payment_and_refund():
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/v1/payment_intents":
            return httpx.Response(200, json=_pi())
        return httpx.Response(200, json={
            "id": "re_1", "payment_intent": "pi_1", "status": "succeeded"})

    billing = StripeBilling(_client(handler))
    res = billing.invoke("create_payment", _req(
        {"customer_id": "cus_1", "amount_cents": 1500}))
    assert res.ok and res.data["status"] == "succeeded"
    res = billing.invoke("refund_payment",
                         _req({"payment_intent_id": "pi_1"}))
    assert res.ok and res.data["id"] == "re_1"
    assert calls == [("POST", "/v1/payment_intents"),
                     ("POST", "/v1/refunds")]


def test_4xx_is_definitive_4xx_and_5xx_is_indeterminate():
    def bad4xx(request):
        return httpx.Response(402, json={
            "error": {"message": "card declined"}})

    res = StripeBilling(_client(bad4xx)).invoke(
        "create_payment", _req({"customer_id": "cus_1",
                                "amount_cents": 1}))
    assert not res.ok and "card declined" in res.error

    def bad5xx(request):
        return httpx.Response(500, json={})

    with pytest.raises(IndeterminateOutcome):
        StripeBilling(_client(bad5xx)).invoke(
            "create_payment", _req({"customer_id": "cus_1",
                                    "amount_cents": 1}))


def test_observe_filters_and_reports_completeness():
    def handler(request):
        return httpx.Response(200, json={
            "data": [_pi("pi_1", "cus_1"), _pi("pi_2", "cus_2")],
            "has_more": False})

    obs = StripeBilling(_client(handler)).observe(
        {"type": "payment_intent",
         "where": {"customer": "cus_1"}, "many": True})
    assert obs.consistency == "strong"
    assert len(obs.data) == 1 and obs.data[0]["id"] == "pi_1"


def test_truncated_list_marks_unknown_consistency():
    def handler(request):
        return httpx.Response(200, json={
            "data": [_customer()], "has_more": True})

    obs = StripeCrm(_client(handler)).observe(
        {"type": "customer", "where": {"email": "a@b.c"}})
    assert obs.consistency == "unknown"
