"""Live contract tests for the certified connectors.

Each section runs only when its sandbox credentials are present in
the environment; everything else is skipped. These tests write real
objects into the sandbox account (Stripe test mode, HubSpot test
portal, Salesforce dev org) and do not clean up: sandbox data is
cheap and the objects carry probe- tags.
"""
import os
import uuid

import pytest

from vexinter.core.tools import OperationRequest
from vexinter.hubspot import HubSpotClient, HubSpotCrm
from vexinter.salesforce import SalesforceClient, SalesforceCrm
from vexinter.stripe import StripeBilling, StripeClient, StripeCrm


def _req(args):
    return OperationRequest(tool="t", args=args,
                            idempotency_key=uuid.uuid4().hex)


# ── Stripe (test mode) ──────────────────────────────────────────────────
STRIPE_KEY = os.environ.get("STRIPE_SECRET_KEY", "")
pytestmark_stripe = pytest.mark.skipif(
    not STRIPE_KEY.startswith("sk_test_"),
    reason="requires STRIPE_SECRET_KEY=sk_test_...")


@pytestmark_stripe
def test_stripe_customer_and_payment_roundtrip():
    c = StripeClient(STRIPE_KEY)
    crm, billing = StripeCrm(c), StripeBilling(c)
    tag = uuid.uuid4().hex[:8]
    email = f"live-{tag}@example.com"

    res = crm.invoke("create_customer",
                     _req({"email": email, "name": f"Live {tag}"}))
    assert res.ok, res.error
    cid = res.data["id"]

    res = billing.invoke("create_payment", _req(
        {"customer_id": cid, "amount_cents": 100}))
    assert res.ok and res.data["status"] == "succeeded", res

    obs = billing.observe({"type": "payment_intent",
                           "where": {"customer": cid}, "many": True})
    assert obs.consistency == "strong"
    assert len(obs.data) == 1


# ── HubSpot (developer/test portal) ─────────────────────────────────────
HS_TOKEN = os.environ.get("HUBSPOT_PRIVATE_APP_TOKEN", "")
pytestmark_hs = pytest.mark.skipif(
    not HS_TOKEN, reason="requires HUBSPOT_PRIVATE_APP_TOKEN")


@pytestmark_hs
def test_hubspot_contact_dedupe_and_observe():
    crm = HubSpotCrm(HubSpotClient(HS_TOKEN))
    tag = uuid.uuid4().hex[:8]
    email = f"live-{tag}@example.com"

    res = crm.invoke("create_contact", _req({"email": email}))
    assert res.ok, res.error
    first_id = res.data["id"]

    # business idempotency: second call returns the same contact
    res2 = crm.invoke("create_contact", _req({"email": email}))
    assert res2.ok and res2.data["id"] == first_id

    obs = crm.observe({"type": "contact", "where": {"email": email}})
    assert obs.data and obs.data["id"] == first_id


# ── Salesforce (Developer Edition org) ──────────────────────────────────
def _sf_client():
    grant = os.environ.get("SALESFORCE_GRANT") or "client_credentials"
    env = {k: os.environ.get(f"SALESFORCE_{k}", "")
           for k in ("DOMAIN", "CLIENT_ID", "CLIENT_SECRET")}
    if grant == "password":
        env.update({k: os.environ.get(f"SALESFORCE_{k}", "")
                    for k in ("USERNAME", "PASSWORD")})
    if not all(env.values()):
        pytest.skip("requires SALESFORCE_* env vars")
    return SalesforceClient(
        env["DOMAIN"], env["CLIENT_ID"], env["CLIENT_SECRET"],
        username=env.get("USERNAME", ""), password=env.get("PASSWORD", ""),
        api_version=os.environ.get("SALESFORCE_API_VERSION", "v62.0"),
        grant=grant)


def test_salesforce_account_dedupe_and_observe():
    crm = SalesforceCrm(_sf_client())
    name = f"Live Probe {uuid.uuid4().hex[:8]}"

    res = crm.invoke("create_account", _req({"name": name}))
    assert res.ok, res.error
    first_id = res.data["id"]

    res2 = crm.invoke("create_account", _req({"name": name}))
    assert res2.ok and res2.data["id"] == first_id

    obs = crm.observe({"type": "account", "where": {"name": name}})
    assert obs.consistency == "strong"
    assert obs.data and obs.data["id"] == first_id
