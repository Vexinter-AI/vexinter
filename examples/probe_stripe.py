"""Stripe contract probe (test mode only).

Verifies the assumptions pinned in vexinter/stripe.py against a real
test-mode instance. Requires STRIPE_SECRET_KEY=sk_test_... — a live
key would charge real cards. Does not print the key.
"""
import json
import os
import sys
import uuid

import httpx

KEY = os.environ.get("STRIPE_SECRET_KEY", "")
if not KEY.startswith("sk_test_"):
    sys.exit("STRIPE_SECRET_KEY must be a test-mode key (sk_test_...).")

http = httpx.Client(
    base_url="https://api.stripe.com/v1", timeout=30.0,
    headers={"Authorization": f"Bearer {KEY}", "Accept": "application/json"})


def call(method, path, form=None, params=None, idem=None):
    headers = {"Idempotency-Key": idem} if idem else None
    r = http.request(method, path, data=form, params=params,
                     headers=headers)
    try:
        data = r.json()
    except Exception:
        data = r.text[:300]
    print(f"\n{method} {path} -> {r.status_code}")
    if r.status_code >= 400:
        print("  ERROR:", json.dumps(data, ensure_ascii=False)[:400])
    else:
        keep = {k: data.get(k) for k in
                ("id", "email", "name", "customer", "amount", "currency",
                 "status", "object", "has_more") if k in data}
        if isinstance(data, dict) and "data" in data:
            keep["rows"] = len(data["data"])
            keep["has_more"] = data.get("has_more")
        print("  ", json.dumps(keep, ensure_ascii=False))
    return r.status_code, data


tag = uuid.uuid4().hex[:8]
email = f"probe-{tag}@example.com"

print("== 1. create customer ==")
s, d = call("POST", "/customers",
            {"email": email, "name": f"Probe {tag}"}, idem=f"probe-{tag}-c")
if s >= 400:
    sys.exit("stopped: customer creation failed")
cid = d["id"]

print("\n== 2. customer visible in list? ==")
call("GET", "/customers", params={"email": email, "limit": 3})

print("\n== 3. payment intent with idempotency key, twice ==")
form = {"amount": 1500, "currency": "usd", "customer": cid,
        "payment_method": "pm_card_visa", "confirm": "true",
        "payment_method_types[0]": "card"}
s1, d1 = call("POST", "/payment_intents", form, idem=f"probe-{tag}-p")
if s1 >= 400:
    sys.exit("stopped: payment intent failed")
pi = d1["id"]
s2, d2 = call("POST", "/payment_intents", form, idem=f"probe-{tag}-p")
print("  same id on retry:", s2 < 400 and d2.get("id") == pi)

print("\n== 4. refund ==")
call("POST", "/refunds", {"payment_intent": pi}, idem=f"probe-{tag}-r")

print("\n== 5. intents for customer ==")
call("GET", "/payment_intents", params={"customer": cid, "limit": 5})

print("\ndone (test-mode objects remain in the account)")
