# Compliance & Security

Licensing, data protection, key management and the honest limits of
the verification model, for security, legal and ops reviewers.

---

## Plans and licensing

- **Community**, free, source-available under the Vexinter Community
  License (non-commercial; converts to MIT two years after each
  release). Sized as a complete development sandbox, not a trial.
- **Professional / Business**, commercial plans under the
  [Terms of Service](https://vexinter.com/terms). Pro capabilities
  ship as a separately signed package: plan validation is
  cryptographically bound to the software itself, so a valid plan can
  only come from a genuine signed license document, never from
  configuration or client-side changes.
- License documents are Ed25519-signed (v2: payload signed by a
  document key that is itself attested by a vendor **root key
  compiled into the Pro binaries** at build time). This is the
  enterprise guarantee: your infrastructure never has to trust an
  external verification service. Signature validation happens
  locally on every fetch, and the daily license check only refreshes
  the document (a 7-day offline grace means the vendor backend is
  never in your critical path). Wheel downloads are served only over
  TLS from the authenticated package endpoint while the license is
  active. License documents
  are fetched from `VEXINTER_LICENSE_BASE_URL` with the
  `VEXINTER_LICENSE_TOKEN` Bearer credential (license endpoint only; the customer id alone is
  not sufficient), cached
  for `VEXINTER_LICENSE_TTL_S` (default 24 h) and accepted stale for
  at most `VEXINTER_LICENSE_MAX_STALE_S` (default 7 days) if the
  endpoint is unreachable.
- Paid plans are also bound to infrastructure: the signed document
  carries `max_instances` (Professional: 5 concurrent agent instances,
  Business: unlimited). Plan capacity is explicit and enforced at
  spawn time, so one seat cannot stretch across an unbounded fleet.

### License lifecycle and degradation

**Resolution timeline.** The license document is cached for
`VEXINTER_LICENSE_TTL_S` (24 h). If the license endpoint is
unreachable, the cached document is accepted stale for up to
`VEXINTER_LICENSE_MAX_STALE_S` (7 days). A network outage does not
degrade a paying customer within that window. **Past the window**,
the instance can no longer verify the document and resolves to
Community limits until the endpoint is reachable again; running work
is still not interrupted, only new operations are held to Community
allowances. A **cancelled or expired** document resolves to
Community immediately, regardless of the stale window.

**Fully offline deployments.** `VEXINTER_LICENSE_MAX_STALE_S=-1`
disables the staleness cap: the last verified document is served
indefinitely while the endpoint stays unreachable. This is the
intended mode for air-gapped or intermittently connected
environments, and the Business plan's offline license is issued for
exactly this case. The trade-off is deliberate: an uncapped stale
cache means a revoked subscription keeps working until the document
naturally expires (`valid_until`), so offline mode should only be
enabled where the operator controls both the deployment and the
subscription lifecycle.

**What changes when a plan degrades to Community.** Degradation is a
*limit* change, not a shutdown. Vexinter never destroys customer
infrastructure:

- **Running work completes.** Nothing is killed mid-flight: running
  executions finish under their own budget and guardrail limits.
  Task volume is never limited on any plan; what *is* enforced are
  the feature gates below.
- **Instances are not revoked.** "Agent instances" are identity
  enrollments, not containers. Vexinter does not manage or destroy
  customer containers at all. Enrolled agents and issued credentials
  keep working after a downgrade; only *spawning new* instances is
  capped, and only for paid plans (Professional: 5). Community has
  **no instance cap**, so existing fleets are unaffected. Credentials
  are revoked only by explicit admin action
  (`DELETE /v1/identity/credentials/{id}`), never automatically.
- **Plan-gated features resolve to Community.** Anything licensed to
  paid tiers falls back to Community limits on the next license
  resolution, within the 24 h cache TTL at most:
  - **Registered agents**: Community allows 3; new enrollments beyond
    the cap are rejected with 403 until the plan is upgraded.
  - **MCP connectors**: Community allows 1; Professional 5; Business
    unlimited. The count is validated at startup against the resolved
    plan, an over-cap configuration fails fast with a clear error.
  - **Persistent encrypted memory**: Community gets the in-memory
    privacy store (volatile keys, lost on restart). `VEXINTER_KEYRING_DIR`
    only produces a persistent `FileKeyRing` on paid plans.
  - **GDPR erasure endpoints** (`/v1/privacy/erase`, `/v1/gdpr/*`):
    paid plans only, they return 403 on Community.
  - **Per-task token ceiling**: Community executions are capped at
    `VEXINTER_COMMUNITY_MAX_TOKENS` (default 50,000); paid plans get
    the higher default and custom budgets.

**Client-side handling.** `GET /v1/billing/usage` (admin auth)
reports the resolved plan and its feature allowances, so integrations
can display plan state without guessing. There is no volume rejection
to retry: only the feature gates above do.

See `TERMS-OF-SERVICE.md` for the full plan table and the
`LICENSE-COMMUNITY.md` file for the community license text.

---

## Data protection and GDPR

### Right to erasure

`POST /v1/privacy/erase` performs per-person erasure: sensitive fields
are encrypted at rest (`PrivacyStore`, AES-256-GCM, one key per
execution) and erasure destroys the content keys, crypto-shredding,
while the ciphertext remains in the append-only log and the hash
chain stays verifiable (`store.verify_chain()` still passes).
`GET /v1/gdpr/erasure-requests` exposes erasure request status to
admins. Both endpoints are **paid-plan features** (Professional and
Business); on Community they return 403, matching the pricing page.

**Erasure limitations (read before relying on this for compliance):**
erasure is crypto-shredding, ciphertext stays in the append-only
log, physical erasure is not guaranteed, and whether encrypted
records satisfy an erasure request is a jurisdiction-dependent legal
question. The shared-responsibility analysis lives in the Overview
tab under **A shared responsibility model**.

### Data at rest and key management

Vexinter encrypts personal fields at the application layer
(`PrivacyStore`, AES-256-GCM, one key per execution) and messages
end-to-end, but the **database volume itself is not encrypted by the
service**. If the Postgres volume, a snapshot, or a `pg_dump` backup
leaks, an attacker gets event metadata, usage counters and license
caches in cleartext (personal fields stay ciphertext). Treat disk
encryption as your responsibility. Concrete options:

- **Bare-metal / own Linux server:** LUKS on the volume that hosts
  the Postgres data directory. `cryptsetup` on the data partition,
  mount it, point `PGDATA`/`DATABASE_URL` at the unlocked mount, and
  add the volume to your boot/unlock runbook. Full-disk encryption
  (LUKS over LVM) is the stronger variant if the whole host is
  dedicated to Vexinter.
- **Cloud VM:** enable provider volume encryption (encrypted EBS /
  Persistent Disk / managed disk) and manage the volume key through
  the cloud KMS, AWS KMS, Azure Key Vault or GCP Cloud KMS, so key
  material is not stored next to the data it protects. Apply the
  same to snapshots and backups: an unencrypted `pg_dump` defeats
  volume encryption.
- **Managed Postgres:** most providers encrypt storage at rest by
  default and offer customer-managed keys (CMK). Enable CMK if your
  compliance posture requires it.

Keep the secrets that *do* unlock application-level ciphertext out of
the database itself: `VEXINTER_LICENSE_TOKEN`, database credentials,
and any master keys belong in your secret manager or KMS, not in
tables the service can read.

#### Key rotation workflow

If a long-term private key is compromised, every message ever
encrypted to the matching public key becomes decryptable. Rotation
limits the exposure window but cannot undo past disclosures. The
rotation is **agent-initiated** (private keys never leave the agent
host), and the previous credential stays valid for a grace period so
in-flight work is not interrupted:

1. **Detect.** Audit log `credential.*` events and unexpected
   `401/403` signature failures on the data plane.
2. **Rotate.** The agent calls `POST /v1/identity/credentials/rotate`
   (SDK: `RemoteRuntime.rotate_credentials()` /
   `runtime.rotateCredentials()`), which derives successor keys
   locally, registers the new public halves and returns a new
   `credential_id`. Persist the new private material immediately.
   The old credential stops working at the end of the grace period.
3. **Revoke if needed.** If the key may already be abused, skip the
   grace period: admin `DELETE /v1/identity/credentials/{id}` kills
   the credential immediately, then issue a fresh one via
   `POST /v1/identity/credentials`.
4. **Audit.** Rotation is a data-plane operation (the agent signs
   with its current credential); revocation is admin-plane
   (`require_admin`). Both are recorded as
   `identity.credential_issued` / `identity.credential_revoked`
   events in the hash-chained event store. Verify the chain if the
   incident is disputed.

Automate step 2 with a scheduled job on the agent host. For example, weekly rotation via cron:

```python
#!/usr/bin/env python3
# /opt/vexinter/rotate_keys.py, weekly credential rotation.
# cron:  17 4 * * 1 /opt/vexinter/venv/bin/python /opt/vexinter/rotate_keys.py
import json, os
from vexinter.identity import AgentKeyMaterial
from vexinter.remote import RemoteCredentials, RemoteRuntime

KEYS = os.path.expanduser("~/.vexinter/bot-1.keys.json")
k = json.load(open(KEYS))
keys = AgentKeyMaterial.from_private_b64(
    k["signing_priv"], k["encryption_priv"],
    previous=k.get("previous_keys"))
creds = RemoteCredentials(
    agent_id=k["agent_id"], instance_id=k["instance_id"],
    credential_id=k["credential_id"], keys=keys)

with RemoteRuntime(os.environ["VEXINTER_ENDPOINT"],
                   credentials=creds) as rt:
    new = rt.rotate_credentials()          # old cred valid ~15 min grace

# Persist the successor material atomically; the old file is the
# rollback path until the grace period ends.
tmp = KEYS + ".tmp"
with open(tmp, "w") as f:
    json.dump({
        "agent_id": new.agent_id,
        "instance_id": new.instance_id,
        "credential_id": new.credential_id,
        "signing_priv": new.keys.signing_priv_b64,
        "encryption_priv": new.keys.encryption_priv_b64,
        "previous_keys": new.keys.previous_keys_serialized(),
    }, f)
os.chmod(tmp, 0o600)
os.replace(tmp, KEYS)
```

Run it no more often than the grace window makes useful (weekly is
plenty) and monitor for rotation failures. A silently failing cron
means your credentials are aging. On the admin side, periodically
list credentials (`GET /v1/identity/credentials`) and revoke any you
cannot account for.

---

## Secure agent-to-agent messaging

Agent messages travel as signed, end-to-end encrypted envelopes over
`GET/POST /v1/tasks/{id}/messages`:

- **Encryption**: ephemeral X25519 ECDH per message → HKDF → AES-256-GCM.
  The service relays ciphertext; it cannot read message bodies.
- **Authentication**: Ed25519 signatures over the envelope, verified
  against the sender's registered public keys, with validity-window and
  replay/sequence checks.
- **Rotation**: key material rotates with a grace window so in-flight
  messages still verify; rotation is an admin-plane operation
  (`/v1/identity/*`).
- **Threat model**: encryption is ephemeral-static ECDH. Message
  bodies have forward secrecy against ephemeral-key disclosure, but
  **not** against compromise of the recipient's long-term private key
  (past messages to that recipient become decryptable). The relay sees
  metadata, sender, recipient, timestamps and sizes, but never
  content. Protect the admin plane and key storage accordingly.

---

## Verification caveats

Verification is only as good as the condition you write. The honest
boundaries of the model (authored conditions, evidence-not-absolution
verdicts, claimed-data rules, consistency semantics, cost) are
consolidated under **A shared responsibility model** in the Overview
tab. For the constructive counterpart, how to write conditions that
avoid these failure modes, see **Designing verification conditions**
in the Developers tab.

---

## Deployment hardening notes

For production self-hosted deployments:

- **TLS**: the container does not terminate TLS. Put a reverse proxy
  in front (Caddy/Nginx/Traefik). Session cookies default to `Secure` +
  `SameSite=Strict`; keep `VEXINTER_COOKIE_SECURE=1` behind HTTPS.
- **Secrets**: `.env` is fine for a single host; for orchestrated
  deploys prefer Docker secrets / your secret manager and drop
  `env_file`.
- **Scaling**: multiple replicas are safe for the API (Postgres-backed
  sequence guard and rate limiting), but keep
  `VEXINTER_SCHEDULER_INTERVAL_S` enabled on **one** replica only.
  Follow-up scheduling is not leader-elected.
- **State durability**: run Postgres on a persistent volume, never on
  ephemeral storage. See "Preserving state on self-hosted deployments"
  in the Developers tab. A wiped database resets executions, memory
  and the usage counters.
