"""HubSpot contract probe (developer/test portal).

Verifies the assumptions pinned in vexinter/hubspot.py against a real
portal. Requires HUBSPOT_PRIVATE_APP_TOKEN=pat-... with contacts
read/write scopes. Does not print the token.
"""
import json
import os
import sys
import uuid

import httpx

TOKEN = os.environ.get("HUBSPOT_PRIVATE_APP_TOKEN", "")
if not TOKEN or TOKEN.startswith("your-"):
    sys.exit("HUBSPOT_PRIVATE_APP_TOKEN missing: create a Service Key "
             "(Settings > Integrations > Service Keys) with "
             "crm.objects.contacts read/write scopes.")

http = httpx.Client(
    base_url="https://api.hubapi.com", timeout=30.0,
    headers={"Authorization": f"Bearer {TOKEN}",
             "Content-Type": "application/json", "Accept": "application/json"})


def call(method, path, body=None):
    r = http.request(method, path, json=body)
    try:
        data = r.json()
    except Exception:
        data = r.text[:300]
    print(f"\n{method} {path} -> {r.status_code}")
    if r.status_code >= 400:
        print("  ERROR:", json.dumps(data, ensure_ascii=False)[:400])
    else:
        if isinstance(data, dict) and "results" in data:
            print(f"  results: {len(data['results'])}")
        else:
            keep = {k: (data.get("properties") or {}).get(k) or data.get(k)
                    for k in ("id", "email", "firstname", "lastname")}
            print("  ", json.dumps(keep, ensure_ascii=False))
    return r.status_code, data


def search(email):
    return call("POST", "/crm/v3/objects/contacts/search",
                {"filterGroups": [{"filters": [
                    {"propertyName": "email", "operator": "EQ",
                     "value": email}]}],
                 "properties": ["email", "firstname", "lastname"],
                 "limit": 10})


tag = uuid.uuid4().hex[:8]
email = f"probe-{tag}@example.com"

print("== 1. search before create ==")
s, d = search(email)
if s >= 400:
    sys.exit("stopped: search failed (check token scopes)")

print("\n== 2. create contact ==")
s, d = call("POST", "/crm/v3/objects/contacts",
            {"properties": {"email": email, "firstname": "Probe",
                            "lastname": tag}})
if s >= 400:
    sys.exit("stopped: create failed")
cid = d["id"]

print("\n== 3. immediate search (index lag?) ==")
s, d = search(email)
print("  found immediately:", len(d.get("results") or []))

print("\n== 4. create same email again ==")
s, d = call("POST", "/crm/v3/objects/contacts",
            {"properties": {"email": email}})

print("\n== 5. final search ==")
s, d = search(email)
print("  total contacts with that email:", len(d.get("results") or []))

print("\ndone (test contact remains in the portal)")
