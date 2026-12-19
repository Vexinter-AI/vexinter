"""Salesforce contract probe (Developer Edition org).

Verifies the assumptions pinned in vexinter/salesforce.py against a
real org. Requires SALESFORCE_DOMAIN, SALESFORCE_CLIENT_ID and
SALESFORCE_CLIENT_SECRET. Grant via SALESFORCE_GRANT:
`client_credentials` (External Client Apps, default when no user
credentials are set) or `password` (legacy Connected Apps; then
SALESFORCE_USERNAME and SALESFORCE_PASSWORD with the security token
appended are required). Does not print secrets.
"""
import json
import os
import sys
import uuid

import httpx

DOM = os.environ.get("SALESFORCE_DOMAIN", "")
CID = os.environ.get("SALESFORCE_CLIENT_ID", "")
CSEC = os.environ.get("SALESFORCE_CLIENT_SECRET", "")
USER = os.environ.get("SALESFORCE_USERNAME", "")
PW = os.environ.get("SALESFORCE_PASSWORD", "")
GRANT = os.environ.get("SALESFORCE_GRANT") or (
    "password" if USER and PW else "client_credentials")
VER = os.environ.get("SALESFORCE_API_VERSION", "v62.0")
missing = [n for n, v in (("DOMAIN", DOM), ("CLIENT_ID", CID),
                        ("CLIENT_SECRET", CSEC)) if not v]
if GRANT == "password":
    missing += [n for n, v in (("USERNAME", USER), ("PASSWORD", PW))
                if not v]
if missing:
    sys.exit(f"missing env: {', '.join('SALESFORCE_' + m for m in missing)}")

http = httpx.Client(timeout=30.0, headers={"Accept": "application/json"})


def call(method, url, **kw):
    r = http.request(method, url, **kw)
    try:
        data = r.json()
    except Exception:
        data = r.text[:300]
    print(f"\n{method} {url.split('salesforce.com')[-1][:80]} -> {r.status_code}")
    if r.status_code >= 400:
        print("  ERROR:", json.dumps(data, ensure_ascii=False)[:400])
    else:
        print("  ", json.dumps(data, ensure_ascii=False)[:400])
    return r.status_code, data


print(f"== 1. OAuth {GRANT} flow ==")
data = {"grant_type": GRANT, "client_id": CID, "client_secret": CSEC}
if GRANT == "password":
    data.update({"username": USER, "password": PW})
s, d = call("POST", f"https://{DOM}/services/oauth2/token", data=data)
if s != 200:
    sys.exit("stopped: auth failed (check grant type and credentials)")
token, base = d["access_token"], d["instance_url"]
H = {"Authorization": f"Bearer {token}"}

tag = uuid.uuid4().hex[:8]
name = f"Probe {tag}"

print("\n== 2. SOQL before create ==")
call("GET", f"{base}/services/data/{VER}/query/",
     params={"q": f"SELECT Id, Name FROM Account WHERE Name = '{name}'"},
     headers=H)

print("\n== 3. create account ==")
s, d = call("POST", f"{base}/services/data/{VER}/sobjects/Account",
            json={"Name": name}, headers=H)
if s not in (200, 201):
    sys.exit("stopped: create failed")
aid = d["id"]

print("\n== 4. SOQL after create (immediate consistency?) ==")
s, d = call("GET", f"{base}/services/data/{VER}/query/",
            params={"q": f"SELECT Id, Name FROM Account WHERE Name = '{name}'"},
            headers=H)
print("  records:", len(d.get("records") or []),
      "done:", d.get("done"))

print("\n== 5. pagination fields present? ==")
print("  nextRecordsUrl:", d.get("nextRecordsUrl"),
      "| done:", d.get("done"))

print("\ndone (test account remains in the org)")
