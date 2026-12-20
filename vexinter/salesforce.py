"""Salesforce adapter: Accounts as the 'crm' system.

Contract to verify against a real Developer Edition org
(developer.salesforce.com, free):
- Auth is OAuth2 against `{domain}/services/oauth2/token`. Two
  grants are supported: `client_credentials` (External Client Apps,
  the modern server-to-server flow; the app runs as a configured
  user) and `password` (legacy Connected Apps; `password` must
  include the security token appended, Setup → My Personal
  Information → Reset My Security Token). Sessions last ~2h; the
  client re-authenticates once on 401.
- REST base is `{instance_url}/services/data/{version}/`; the version
  is pinned (default v62.0, override with SALESFORCE_API_VERSION).
- There is no native idempotency key: business idempotency = SOQL
  pre-check on `Name` before create. Name is NOT unique in Salesforce,
  so this is best-effort dedupe; orgs that need hard guarantees should
  add an External ID field and use the upsert endpoint (not wired here).
- SOQL reads are strongly consistent.
- Network outage or 5xx: UNKNOWN outcome (IndeterminateOutcome), never
  a definitive failure. A 4xx is a definitive rejection (ok=False).
"""
from __future__ import annotations

import os
import time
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

_TIMEOUT = 30.0


def _soql_str(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


class SalesforceClient:
    def __init__(self, domain: str, client_id: str, client_secret: str,
                 username: str = "", password: str = "",
                 api_version: str = "v62.0", grant: str | None = None,
                 transport=None):
        self._domain = domain.rstrip("/")
        self._creds = {"client_id": client_id,
                       "client_secret": client_secret}
        if grant is None:
            grant = "password" if username and password \
                else "client_credentials"
        self._grant = grant
        if grant == "password":
            self._creds["username"] = username
            self._creds["password"] = password
        self._version = api_version
        self._token: str | None = None
        self._instance_url: str | None = None
        self._expires_at = 0.0
        self._http = httpx.Client(timeout=_TIMEOUT, transport=transport,
                                  headers={"Accept": "application/json"})

    def _authenticate(self) -> None:
        try:
            r = self._http.post(
                f"https://{self._domain}/services/oauth2/token",
                data={"grant_type": self._grant, **self._creds})
        except httpx.TransportError as e:
            raise IndeterminateOutcome(
                f"no response from Salesforce auth: {e}") from e
        if r.status_code != 200:
            raise IndeterminateOutcome(
                f"Salesforce auth failed ({r.status_code})")
        body = r.json()
        self._token = body["access_token"]
        self._instance_url = body["instance_url"].rstrip("/")
        self._expires_at = time.monotonic() + float(
            body.get("expires_in", 7200)) - 60

    def _ensure_auth(self) -> None:
        if self._token is None or time.monotonic() >= self._expires_at:
            self._authenticate()
        assert self._token and self._instance_url

    def _base(self) -> str:
        return f"{self._instance_url}/services/data/{self._version}"

    def request(self, method: str, path: str,
                body: dict | None = None, params: dict | None = None,
                _retried: bool = False):
        """Returns (status, body). Network outage and 5xx →
        IndeterminateOutcome. A 401 refreshes the session once."""
        self._ensure_auth()
        try:
            r = self._http.request(
                method, f"{self._base()}{path}", json=body,
                params=params,
                headers={"Authorization": f"Bearer {self._token}"})
        except httpx.TransportError as e:
            raise IndeterminateOutcome(
                f"no response from Salesforce: {e}") from e
        if r.status_code == 401 and not _retried:
            self._token = None
            return self.request(method, path, body=body, params=params,
                                _retried=True)
        if r.status_code >= 500:
            raise IndeterminateOutcome(
                f"Salesforce responded {r.status_code}")
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, None

    def query(self, soql: str) -> list[dict]:
        """Runs SOQL, following nextRecordsUrl pagination. Raises
        IndeterminateOutcome on any incomplete read."""
        st, body = self.request("GET", "/query/", params={"q": soql})
        if st != 200 or not isinstance(body, dict):
            raise IndeterminateOutcome(f"SOQL query failed ({st})")
        records = list(body.get("records") or [])
        url = body.get("nextRecordsUrl")
        while url:
            # nextRecordsUrl is absolute on the instance
            self._ensure_auth()
            try:
                r = self._http.get(
                    url, headers={"Authorization":
                                  f"Bearer {self._token}"})
            except httpx.TransportError as e:
                raise IndeterminateOutcome(
                    f"no response during pagination: {e}") from e
            if r.status_code != 200:
                raise IndeterminateOutcome(
                    f"pagination failed ({r.status_code})")
            body = r.json()
            records.extend(body.get("records") or [])
            url = body.get("nextRecordsUrl")
        return records


def _account(d: dict) -> dict:
    return {"id": d.get("Id"), "name": d.get("Name"),
            "status": "active" if not d.get("IsDeleted") else "deleted"}


def _matches(record: dict, where: dict) -> bool:
    return all(record.get(k) == v for k, v in where.items())


def _fail(status: int, body: Any) -> OperationResult:
    msg = None
    if isinstance(body, list) and body and isinstance(body[0], dict):
        msg = body[0].get("message")
    elif isinstance(body, dict):
        msg = body.get("message") or [e.get("message") for e in
                                      body.get("errors", [])
                                      if isinstance(e, dict)][:1]
    return OperationResult(
        ok=False,
        error=f"Salesforce responded {status}: {msg or str(body)[:200]}")


class SalesforceCrm:
    system = "crm"

    def __init__(self, client: SalesforceClient):
        self._c = client

    def _find_by_name(self, name: str) -> list[dict]:
        records = self._c.query(
            "SELECT Id, Name, IsDeleted FROM Account "
            f"WHERE Name = {_soql_str(name)}")
        return [_account(r) for r in records]

    def tools(self):
        return {
            "create_account": ToolSpec(
                system="crm", name="create_account",
                description="Creates (or returns) a Salesforce Account "
                            "matched by Name (best-effort dedupe).",
                input_schema={"type": "object",
                              "properties": {"name": {"type": "string"}},
                              "required": ["name"]},
                operation_class=OperationClass.IDEMPOTENT_WRITE,
                supports_idempotency=True),
        }

    def invoke(self, tool: str, req: OperationRequest) -> OperationResult:
        a = req.args
        if tool == "create_account":
            found = self._find_by_name(a["name"])
            if found:
                return OperationResult(ok=True, data=found[0])
            st, body = self._c.request(
                "POST", "/sobjects/Account", body={"Name": a["name"]})
            if st in (200, 201) and isinstance(body, dict) and body.get("id"):
                return OperationResult(ok=True, data={
                    "id": body["id"], "name": a["name"],
                    "status": "active"})
            return _fail(st, body)
        return OperationResult(ok=False, error=f"unknown tool: {tool}")

    def observe(self, query: dict) -> Observation:
        where = (query or {}).get("where", {})
        if not isinstance(where.get("name"), str):
            return Observation(data=None, observed_at=now(),
                               source="salesforce/api",
                               consistency="unknown")
        recs = self._find_by_name(where["name"])
        many = bool((query or {}).get("many"))
        data = recs if many else (recs[0] if recs else None)
        return Observation(data=data, observed_at=now(),
                           source="salesforce/api", consistency="strong")


def adapters_from_env():
    """Factory for
    VEXINTER_ADAPTERS=vexinter.salesforce:adapters_from_env.

    Requires SALESFORCE_DOMAIN (e.g. mydomain.my.salesforce.com),
    SALESFORCE_CLIENT_ID and SALESFORCE_CLIENT_SECRET. Auth grant via
    SALESFORCE_GRANT: `client_credentials` (default for External
    Client Apps; no user credentials needed) or `password` (legacy
    Connected Apps; then SALESFORCE_USERNAME and SALESFORCE_PASSWORD
    with the security token appended are required). Optional
    SALESFORCE_API_VERSION."""
    c = SalesforceClient(
        os.environ["SALESFORCE_DOMAIN"],
        os.environ["SALESFORCE_CLIENT_ID"],
        os.environ["SALESFORCE_CLIENT_SECRET"],
        username=os.environ.get("SALESFORCE_USERNAME", ""),
        password=os.environ.get("SALESFORCE_PASSWORD", ""),
        api_version=os.environ.get("SALESFORCE_API_VERSION", "v62.0"),
        grant=os.environ.get("SALESFORCE_GRANT"))
    return [SalesforceCrm(c)]


def example_condition() -> dict:
    """Ready-to-edit verification condition for the Salesforce flow:
    an Account exists matching `input.name` and is not deleted."""
    return {"op": "all", "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "account",
                   "where": {"name": {"$ref": "input.name"}}},
         "as": "account"},
        {"op": "field_equals", "from": "account", "path": "status",
         "equals": "active"},
    ]}
