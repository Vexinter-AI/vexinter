"""HubSpot adapter: contacts as the 'crm' system.

Contract to verify against a real developer/test portal
(app.hubspot.com → Development → private app with
`crm.objects.contacts.write` + `crm.objects.contacts.read` scopes):
- Auth is a private-app bearer token (`pat-...` or `pat-na...`).
- There is NO native idempotency key on object creation: business
  idempotency = search by email first, return the existing contact.
  HubSpot dedupes contacts by email, so a raced create returns 409;
  that is treated as "already exists" only after a confirming search.
- The search endpoint is index-backed: reads are eventually
  consistent (Observation.consistency='eventual'), so the verifier
  may need its reverify path on fresh writes.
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
    ToolSpec,
)

_PAGE = 100


class HubSpotClient:
    def __init__(self, token: str,
                 base_url: str = "https://api.hubapi.com",
                 transport=None):
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=30.0,
            transport=transport,
            headers={"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json",
                     "Accept": "application/json"})

    def request(self, method: str, path: str, body: dict | None = None,
                params: dict | None = None):
        """Returns (status, body). Network outage and 5xx →
        IndeterminateOutcome."""
        try:
            r = self._http.request(method, path, json=body, params=params)
        except httpx.TransportError as e:
            raise IndeterminateOutcome(
                f"no response from HubSpot: {e}") from e
        if r.status_code >= 500:
            raise IndeterminateOutcome(
                f"HubSpot responded {r.status_code}")
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None


def _contact(d: dict) -> dict:
    props = d.get("properties") or {}
    return {"id": d.get("id"),
            "email": props.get("email"),
            "firstname": props.get("firstname"),
            "lastname": props.get("lastname"),
            "status": "active"}


def _matches(record: dict, where: dict) -> bool:
    return all(record.get(k) == v for k, v in where.items())


def _fail(status: int, body: Any) -> OperationResult:
    msg = None
    if isinstance(body, dict):
        cats = body.get("category") or (body.get("errors") or [{}])[0]
        msg = cats.get("message") if isinstance(cats, dict) else None
    return OperationResult(
        ok=False,
        error=f"HubSpot responded {status}: {msg or str(body)[:200]}")


class HubSpotCrm:
    system = "crm"

    def __init__(self, client: HubSpotClient):
        self._c = client

    def _find_by_email(self, email: str) -> list[dict]:
        st, body = self._c.request(
            "POST", "/crm/v3/objects/contacts/search",
            body={"filterGroups": [{"filters": [
                {"propertyName": "email", "operator": "EQ",
                 "value": email}]}],
                  "properties": ["email", "firstname", "lastname"],
                  "limit": _PAGE})
        if st != 200 or not isinstance(body, dict):
            raise IndeterminateOutcome(
                f"contact search failed ({st})")
        return [_contact(r) for r in body.get("results") or []]

    def tools(self):
        return {
            "create_contact": ToolSpec(
                system="crm", name="create_contact",
                description="Creates (or returns) a HubSpot contact "
                            "identified by email.",
                input_schema={"type": "object",
                              "properties": {
                                  "email": {"type": "string"},
                                  "firstname": {"type": "string"},
                                  "lastname": {"type": "string"}},
                              "required": ["email"]},
                operation_class=OperationClass.IDEMPOTENT_WRITE,
                supports_idempotency=True),
        }

    def invoke(self, tool: str, req: OperationRequest) -> OperationResult:
        a = req.args
        if tool == "create_contact":
            found = self._find_by_email(a["email"])
            if found:
                return OperationResult(ok=True, data=found[0])
            properties = {k: v for k, v in {
                "email": a["email"],
                "firstname": a.get("firstname"),
                "lastname": a.get("lastname"),
            }.items() if v is not None}
            st, body = self._c.request(
                "POST", "/crm/v3/objects/contacts",
                body={"properties": properties})
            if st == 201 and isinstance(body, dict) and body.get("id"):
                return OperationResult(ok=True, data=_contact(body))
            if st == 409:
                # raced create: the contact exists now, confirm by search
                found = self._find_by_email(a["email"])
                if found:
                    return OperationResult(ok=True, data=found[0])
            return _fail(st, body)
        return OperationResult(ok=False, error=f"unknown tool: {tool}")

    def observe(self, query: dict) -> Observation:
        where = (query or {}).get("where", {})
        if not isinstance(where.get("email"), str):
            return Observation(data=None, observed_at=now(),
                               source="hubspot/api",
                               consistency="unknown")
        recs = self._find_by_email(where["email"])
        many = bool((query or {}).get("many"))
        data = recs if many else (recs[0] if recs else None)
        # the search index lags writes by seconds: an empty result right
        # after a create is not proof the write failed
        return Observation(data=data, observed_at=now(),
                           source="hubspot/api", consistency="eventual")


def example_condition() -> dict:
    """Ready-to-edit verification condition for the HubSpot flow.

    HubSpot reads are `eventual` (search-index backed), so the
    exists clause is wrapped in `within_window`: a read that cannot
    yet see the write yields a provisional verdict plus a scheduled
    follow-up instead of a hard failure."""
    return {"op": "within_window", "seconds": 60, "arg": {
        "op": "exists", "system": "crm",
        "query": {"type": "contact",
                  "where": {"email": {"$ref": "input.email"}}}}}


def adapters_from_env():
    """Factory for VEXINTER_ADAPTERS=vexinter.hubspot:adapters_from_env.

    HUBSPOT_PRIVATE_APP_TOKEN is a private-app bearer token
    (pat-...) with contacts read/write scopes."""
    c = HubSpotClient(os.environ["HUBSPOT_PRIVATE_APP_TOKEN"])
    return [HubSpotCrm(c)]
