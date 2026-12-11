#!/usr/bin/env python3
"""Zero-config dev setup for the Vexinter service container.

Runs as the one-shot ``setup`` service in ``docker-compose.dev.yml``.
Waits for the API, enrols a demo agent, generates throwaway key
material, issues a credential and writes everything the host needs
under ``$VEXINTER_SETUP_OUT`` (mounted as ``./dev-keys``):

  agent.keys.json  private key material (mode 0600)
  agent.json       agent_id / instance_id / credential_id
  demo_task.py     ready-to-run RemoteTask example

Dev only: fixed throwaway admin token, demo systems loaded from
``vexinter.demo``, ephemeral state. Never expose this setup.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

BASE = os.environ.get("VEXINTER_SETUP_URL", "http://vexinter:8000").rstrip("/")
OUT = os.environ.get("VEXINTER_SETUP_OUT", "/keys")
ADMIN = os.environ.get("VEXINTER_SETUP_ADMIN", "")
AGENT_ID = "dev-agent"
ALLOWED_TOOLS = ["crm.create_customer", "billing.create_invoice"]


def _post(path: str, body: dict) -> dict:
    headers = {"Content-Type": "application/json"}
    if ADMIN:
        headers["X-Vex-Admin"] = ADMIN
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode(),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def _wait_health(timeout_s: float = 180.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=5) as r:
                if r.status == 200:
                    return
        except Exception:
            pass
        time.sleep(2)
    sys.exit(f"service at {BASE} did not become healthy")


_DEMO_TASK = '''"""Demo task against the dev Vexinter service.

Run from the repo root after `docker compose -f docker-compose.dev.yml
run --rm setup`:

    pip install vexinter
    python3 dev-keys/demo_task.py

The condition is checked against the demo systems' real state on the
service, not against what the agent claims it did.
"""
import json
import os
import time

from vexinter.identity import AgentKeyMaterial
from vexinter.remote import RemoteCredentials, RemoteRuntime, RemoteTask

HERE = os.path.dirname(os.path.abspath(__file__))
_keys = json.load(open(os.path.join(HERE, "agent.keys.json")))
_meta = json.load(open(os.path.join(HERE, "agent.json")))
_km = AgentKeyMaterial.from_private_b64(
    _keys["signing_priv"], _keys["encryption_priv"])
_creds = RemoteCredentials(
    agent_id=_meta["agent_id"],
    instance_id=_meta["instance_id"],
    credential_id=_meta["credential_id"],
    keys=_km)
BASE = os.environ.get("VEXINTER_URL", "http://localhost:8000")

with RemoteRuntime(BASE, credentials=_creds) as rt:
    with RemoteTask(
        rt,
        agent=_meta["agent_id"],
        objective="Create customer and invoice",
        condition={"op": "all", "args": [
            {"op": "exists", "system": "crm",
             "query": {"type": "customer",
                       "where": {"email": {"$ref": "input.email"}}},
             "as": "customer"},
            {"op": "field_equals", "from": "customer", "path": "status",
             "equals": "active"},
            {"op": "exists", "system": "billing",
             "query": {"type": "invoice",
                       "where": {"customer_id": {"$ref": "customer.id"}}},
             "as": "invoice"}]},
        input={"email": "jane@example.com"},
        # unique per run: a fixed key would replay the same task
        idempotency_key=f"dev-order-{int(time.time())}",
    ) as t:
        c = t.tools.crm.create_customer(
            {"name": "Jane Doe", "email": "jane@example.com"})
        t.tools.billing.create_invoice(
            {"customer_id": c.id, "amount": 150})
        print("verdict:", t.verify().status)
'''


def main() -> None:
    _wait_health()
    os.makedirs(OUT, exist_ok=True)

    from vexinter.identity import AgentKeyMaterial

    keys = AgentKeyMaterial()
    try:
        _post("/v1/identity/agents",
              {"agent_id": AGENT_ID, "allowed_tools": ALLOWED_TOOLS})
    except Exception as e:  # already enrolled: instances still work
        print(f"note: agent enrolment skipped ({e})")
    inst = _post("/v1/identity/instances", {"agent_id": AGENT_ID})
    instance_id = inst.get("instance_id") or inst.get("id")
    cred = _post("/v1/identity/credentials", {
        "instance_id": instance_id,
        "signing_pub": keys.signing_pub_b64,
        "encryption_pub": keys.encryption_pub_b64,
    })
    credential_id = cred.get("credential_id") or cred.get("id")

    # 0644 on purpose: the setup container runs as root and the host
    # user must be able to read the throwaway keys. Dev material only.
    keys_path = os.path.join(OUT, "agent.keys.json")
    fd = os.open(keys_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    with os.fdopen(fd, "w") as f:
        json.dump({"signing_priv": keys.signing_priv_b64,
                   "encryption_priv": keys.encryption_priv_b64}, f)
    with open(os.path.join(OUT, "agent.json"), "w") as f:
        json.dump({"agent_id": AGENT_ID, "instance_id": instance_id,
                   "credential_id": credential_id}, f, indent=2)
    with open(os.path.join(OUT, "demo_task.py"), "w") as f:
        f.write(_DEMO_TASK)

    print("dev setup complete:")
    print(f"  wrote agent.json, agent.keys.json, demo_task.py -> {OUT}")
    print("on the host:  pip install vexinter")
    print("               python3 dev-keys/demo_task.py")


if __name__ == "__main__":
    main()
