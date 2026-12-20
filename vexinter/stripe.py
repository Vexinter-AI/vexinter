"""Stripe adapter: customers as the 'crm' system and payment intents
as the 'billing' system.

Contract to verify against a real test-mode instance
(`stripe` CLI or dashboard + sk_test_... key):
- POST bodies must be application/x-www-form-urlencoded (Stripe
  rejects JSON bodies on writes).
- `Idempotency-Key` on POST makes retries return the same object:
  supports_idempotency=True everywhere.
- Amounts are integers in the smallest currency unit (cents).
- A PaymentIntent created with confirm=true + pm_card_visa succeeds
  in test mode; `refund` is the compensation for a succeeded intent.
- Network outage or 5xx: UNKNOWN outcome (IndeterminateOutcome), never
  a definitive failure. A 4xx is a definitive rejection (ok=False).
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from .core.events import now
from .core.tools import (
    IndeterminateOutcome,
    Observation,
    OperationClass,
    OperationRequest,
    OperationResult,
    ToolCompensation,
    ToolProbe,
    ToolSpec,
)

_PAGE = 100


class StripeClient:
    def __init__(self, secret_key: str, base_url: str = "https://api.stripe.com",
                 transport=None):
        if not secret_key.startswith("sk_"):
            raise ValueError("STRIPE_SECRET_KEY must be a secret key (sk_...)")
        self._http = httpx.Client(
            base_url=f"{base_url.rstrip('/')}/v1", timeout=30.0,
            transport=transport,
            headers={"Authorization": f"Bearer {secret_key}",
                     "Accept": "application/json"})

    def request(self, method: str, path: str, form: dict | None = None,
                params: dict | None = None,
                idempotency_key: str | None = None):
        """Returns (status, body). Network outage and 5xx →
        IndeterminateOutcome."""
        headers = ({"Idempotency-Key": idempotency_key}
                   if idempotency_key else None)
        try:
            r = self._http.request(method, path, data=form,
                                   params=params, headers=headers)
        except httpx.TransportError as e:
            raise IndeterminateOutcome(
                f"no response from Stripe: {e}") from e
        if r.status_code >= 500:
            raise IndeterminateOutcome(
                f"Stripe responded {r.status_code}")
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    def list_all(self, path: str, params: dict | None = None):
        """Returns (records, complete). 'complete' is False if the list
        may have been truncated: then nothing can be asserted."""
        status, body = self.request(
            "GET", path,
            params={**(params or {}), "limit": _PAGE})
        rows = body.get("data") if isinstance(body, dict) else None
        if status != 200 or not isinstance(rows, list):
            raise IndeterminateOutcome(f"invalid listing ({status})")
        return rows, not (isinstance(body, dict)
                          and body.get("has_more"))


def _customer(d: dict) -> dict:
    return {"id": d.get("id"), "email": d.get("email"),
            "name": d.get("name"), "status": "active"}


def _payment(d: dict) -> dict:
    return {"id": d.get("id"), "customer": d.get("customer"),
            "amount": d.get("amount"), "currency": d.get("currency"),
            "status": d.get("status")}


def _matches(record: dict, where: dict) -> bool:
    return all(record.get(k) == v for k, v in where.items())


def _fail(status: int, body: Any) -> OperationResult:
    err = body.get("error", {}).get("message") if isinstance(body, dict) \
        else None
    return OperationResult(
        ok=False,
        error=f"Stripe responded {status}: {err or str(body)[:200]}")


def _observar(rows: list, complete: bool, query: dict, mapper,
              source: str) -> Observation:
    q = dict(query or {})
    many = q.pop("many", False)
    where = q.get("where", {})
    recs = [r for r in (mapper(x) for x in rows) if _matches(r, where)]
    data = recs if many else (recs[0] if recs else None)
    return Observation(data=data, observed_at=now(), source=source,
                       consistency="strong" if complete else "unknown")


class StripeCrm:
    system = "crm"

    def __init__(self, client: StripeClient):
        self._c = client

    def tools(self):
        return {
            "create_customer": ToolSpec(
                system="crm", name="create_customer",
                description="Creates a Stripe customer identified by email.",
                input_schema={"type": "object",
                              "properties": {"name": {"type": "string"},
                                             "email": {"type": "string"}},
                              "required": ["email"]},
                operation_class=OperationClass.IDEMPOTENT_WRITE,
                supports_idempotency=True),
        }

    def invoke(self, tool: str, req: OperationRequest) -> OperationResult:
        a = req.args
        if tool == "create_customer":
            form = {k: v for k, v in a.items() if v is not None}
            st, body = self._c.request(
                "POST", "/customers", form=form,
                idempotency_key=req.idempotency_key)
            d = body.get("id") if isinstance(body, dict) else None
            if st == 200 and d:
                return OperationResult(ok=True, data=_customer(body))
            return _fail(st, body)
        return OperationResult(ok=False, error=f"unknown tool: {tool}")

    def observe(self, query: dict) -> Observation:
        where = (query or {}).get("where", {})
        params = ({"email": where["email"]}
                  if isinstance(where.get("email"), str) else {})
        rows, complete = self._c.list_all("/customers", params)
        return _observar(rows, complete, query, _customer, "stripe/api")


class StripeBilling:
    system = "billing"

    def __init__(self, client: StripeClient):
        self._c = client

    def tools(self):
        return {
            "create_payment": ToolSpec(
                system="billing", name="create_payment",
                description="Charges a customer via a PaymentIntent "
                            "(amount in cents).",
                input_schema={"type": "object",
                              "properties": {"customer_id": {"type": "string"},
                                             "amount_cents": {"type": "integer"},
                                             "currency": {"type": "string"}},
                              "required": ["customer_id", "amount_cents"]},
                operation_class=OperationClass.REVERSIBLE_WRITE,
                supports_idempotency=True,
                compensation=ToolCompensation(
                    tool="billing.refund_payment",
                    args_from_result={"payment_intent_id": "id"}),
                effect_probe=ToolProbe(
                    system="billing",
                    query={"type": "payment_intent",
                           "where": {"customer":
                                     {"$ref": "args.customer_id"}}})),
            "refund_payment": ToolSpec(
                system="billing", name="refund_payment",
                description="Refunds a succeeded PaymentIntent.",
                input_schema={"type": "object",
                              "properties": {"payment_intent_id":
                                             {"type": "string"}},
                              "required": ["payment_intent_id"]},
                operation_class=OperationClass.EFFECTFUL_IRREVERSIBLE,
                supports_idempotency=True),
        }

    def invoke(self, tool: str, req: OperationRequest) -> OperationResult:
        a = req.args
        if tool == "create_payment":
            form = {
                "amount": a["amount_cents"],
                "currency": a.get("currency", "usd"),
                "customer": a["customer_id"],
                "payment_method": "pm_card_visa",
                "confirm": "true",
                "payment_method_types[0]": "card",
            }
            st, body = self._c.request(
                "POST", "/payment_intents", form=form,
                idempotency_key=req.idempotency_key)
            if st == 200 and isinstance(body, dict) and body.get("id"):
                return OperationResult(ok=True, data=_payment(body))
            return _fail(st, body)
        if tool == "refund_payment":
            st, body = self._c.request(
                "POST", "/refunds",
                form={"payment_intent": a["payment_intent_id"]},
                idempotency_key=req.idempotency_key)
            if st == 200 and isinstance(body, dict) and body.get("id"):
                return OperationResult(ok=True, data={
                    "id": body["id"],
                    "payment_intent": body.get("payment_intent"),
                    "status": body.get("status")})
            return _fail(st, body)
        return OperationResult(ok=False, error=f"unknown tool: {tool}")

    def observe(self, query: dict) -> Observation:
        q = dict(query or {})
        where = q.get("where", {})
        qtype = q.get("type")
        if qtype == "payment_intent":
            params = ({"customer": where["customer"]}
                      if isinstance(where.get("customer"), str) else {})
            rows, complete = self._c.list_all("/payment_intents", params)
            return _observar(rows, complete, q, _payment,
                             "stripe/api")
        return Observation(data=None, observed_at=now(),
                           source="stripe/api", consistency="unknown")


def example_condition() -> dict:
    """Ready-to-edit verification condition for the Stripe flow:
    customer exists by `input.email`, a PaymentIntent exists for
    that customer and its status is 'succeeded'."""
    return {"op": "all", "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "customer",
                   "where": {"email": {"$ref": "input.email"}}},
         "as": "customer"},
        {"op": "exists", "system": "billing",
         "query": {"type": "payment_intent",
                   "where": {"customer": {"$ref": "customer.id"}}},
         "as": "payment"},
        {"op": "field_equals", "from": "payment", "path": "status",
         "equals": "succeeded"},
    ]}


def adapters_from_env():
    """Factory for VEXINTER_ADAPTERS=vexinter.stripe:adapters_from_env.

    STRIPE_SECRET_KEY must be a test-mode key (sk_test_...) for
    development; a live key charges real cards."""
    c = StripeClient(os.environ["STRIPE_SECRET_KEY"])
    return [StripeCrm(c), StripeBilling(c)]
