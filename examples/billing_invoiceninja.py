"""End-to-end: a billing agent whose success is verified against the
real system, not against what the agent claims.

Two scenarios on Invoice Ninja semantics (customer + exactly one
issued invoice, no duplicates):

  1. happy path     -> verdict "met"
  2. double invoice -> verdict "not_met" (the duplicate is caught)

Run with no external services (in-memory demo systems):

    pip install vexinter
    python examples/billing_invoiceninja.py

Run against a real Invoice Ninja v5 instance (self-hosted or cloud):

    export INVOICENINJA_URL=https://ninja.example.com
    export INVOICENINJA_API_TOKEN=...
    python examples/billing_invoiceninja.py

The condition is identical in both modes: it is evaluated against
whatever systems the adapters wrap, live API or demo.
"""
from __future__ import annotations

import os
import secrets
import sys
import uuid

from vexinter import Vexinter
from vexinter.demo import BillingSystem, CrmSystem

# The business rule, in the verification DSL: after the task ends,
# the outside world must show an active customer AND exactly one
# ISSUED invoice linked to it. "Exactly one" is what catches
# duplicates; "issued" (not draft) is what catches half-done work.
CONDITION = {
    "op": "all",
    "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "customer",
                   "where": {"email": {"$ref": "input.email"}}},
         "as": "customer"},
        {"op": "exists", "system": "billing",
         "query": {"type": "invoice",
                   "where": {"customer_id": {"$ref": "customer.id"},
                             "status": "issued"}},
         "as": "invoice"},
        {"op": "var_equals",
         "a": {"from": "invoice", "path": "customer_id"},
         "b": {"from": "customer", "path": "id"}},
        {"op": "count", "system": "billing",
         "query": {"type": "invoice",
                   "where": {"customer_id": {"$ref": "customer.id"},
                             "status": "issued"}},
         "equals": 1},
    ],
}


def build_vex() -> tuple[Vexinter, str]:
    """Real Invoice Ninja when configured, demo systems otherwise."""
    # Embedded runtimes require an admin token; this example never
    # exposes admin endpoints, so a random per-process one suffices.
    os.environ.setdefault("VEXINTER_ADMIN_TOKEN", secrets.token_hex(24))
    url = os.environ.get("INVOICENINJA_URL", "").rstrip("/")
    token = os.environ.get("INVOICENINJA_API_TOKEN", "")
    if url and token:
        from vexinter.invoiceninja import (
            InvoiceNinjaBilling,
            InvoiceNinjaClient,
            InvoiceNinjaCrm,
        )
        client = InvoiceNinjaClient(url, token)
        return (Vexinter(embedded=True,
                         adapters=[InvoiceNinjaCrm(client),
                                   InvoiceNinjaBilling(client)]),
                f"Invoice Ninja @ {url}")
    return (Vexinter(embedded=True,
                     adapters=[CrmSystem(), BillingSystem()]),
            "demo systems (in-memory)")


def new_email() -> str:
    return f"billing-{uuid.uuid4().hex[:10]}@example.com"


def show_verdict(label: str, v) -> None:
    print(f"\n=== {label} ===")
    print(f"verdict: {v.status}"
          + (f" ({v.detail})" if v.detail else ""))
    for check in (v.tree.flatten() if v.tree else []):
        print(f"  [{check['outcome']:>12}] {check['op']}"
              + (f" - {check['detail']}" if check.get("detail") else ""))


def scenario_happy_path(vex: Vexinter) -> None:
    """Onboard a customer and issue their invoice. The verifier
    re-reads the real systems: 'met' means the records are actually
    there, not that the tool calls returned ok."""
    email = new_email()
    with vex.task(agent="billing_bot",
                  objective=f"Onboard {email} and invoice them $150",
                  condition=CONDITION, input={"email": email}) as t:
        c = t.tools.crm.create_customer(
            {"name": "Jane", "email": email})
        t.tools.billing.create_invoice({"customer_id": c.id,
                                        "amount": 150})
        show_verdict("scenario 1: invoice issued once", t.verify())


def scenario_duplicate(vex: Vexinter) -> None:
    """A retry after a timeout creates a REAL second invoice:
    Invoice Ninja ignores idempotency keys and the demo systems only
    dedup on them. The condition's count==1 clause catches it."""
    email = new_email()
    with vex.task(agent="billing_bot",
                  objective=f"Onboard {email} and invoice them $150",
                  condition=CONDITION, input={"email": email}) as t:
        c = t.tools.crm.create_customer(
            {"name": "Jane", "email": email})
        t.tools.billing.create_invoice({"customer_id": c.id,
                                        "amount": 150})
        # Simulated retry: same operation, no dedup safety net.
        t.tools.billing.create_invoice({"customer_id": c.id,
                                        "amount": 150})
        show_verdict("scenario 2: retried invoice (duplicate)",
                     t.verify())
        print("\nThe agent 'succeeded' twice from its own point of "
              "view. The verifier counted the invoices in the real "
              "system and reported not_met: the duplicate exists.")


def main() -> int:
    vex, backend = build_vex()
    print(f"backend: {backend}")
    scenario_happy_path(vex)
    scenario_duplicate(vex)
    print("\nDone. 'met' means the verifier read the systems of "
          "record; 'not_met' lists exactly which claim failed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
