# Production & Responsibility

Every trust boundary in a Vexinter deployment, in one place: what the
system protects cryptographically, and what your infrastructure must
secure. This document is deliberately agnostic to application code:
it applies whether you embed the SDK, call the HTTP API, or operate
the service itself.

If a requirement is not in the matrix below, it is not a deployment
responsibility. The matrix is the canonical list; the sections that
follow are the operational detail behind each row.

---

## The responsibility matrix

| Boundary | What Vexinter protects | What you must secure |
| --- | --- | --- |
| **Personal data at rest** | Per-record AES-256-GCM (`PrivacyStore`), one key per execution; erasure crypto-shreds content while the hash chain stays verifiable | Database volume encryption (LUKS, cloud volume encryption, managed-Postgres CMK), encrypted backups and `pg_dump` output, database credentials in a secret manager |
| **Agent credentials** | Ed25519 request signing verified per call; only public halves are stored server-side; rotation API with a grace window | Private key file permissions and volume on the agent host, HSM/KMS for high-value keys, a scheduled rotation job, secrecy of `VEXINTER_ADMIN_TOKEN` |
| **Agent-to-agent messages** | End-to-end ephemeral-static ECDH → AES-256-GCM; the relay sees metadata, never content | Long-term private keys on agent hosts (no forward secrecy against their compromise), acceptance that sender/recipient/timing metadata is visible to the relay |
| **Audit trail** | Append-only, hash-chained event log; tamper-evident and re-verifiable after the fact | A durable Postgres volume plus backups. The chain proves integrity, not completeness: a lost or truncated log cannot prove what it never recorded |
| **Transport and sessions** | Signed data-plane requests; session cookies `Secure` + `SameSite=Strict` by default | TLS termination (the container does not terminate TLS), a reverse proxy in front, `VEXINTER_COOKIE_SECURE=1` behind HTTPS |
| **Plan enforcement** | Ed25519-signed license documents validated locally; 7-day offline grace; local state cannot unlock paid features | Secrecy of `VEXINTER_LICENSE_TOKEN`; the license endpoint is the only credential that matters |
| **Erasure legality** | Crypto-shredding is implemented and its residue is documented and tested | Whether encrypted-but-intact residue satisfies an erasure request is a jurisdiction-dependent legal question. Counsel decides, not this document (see the banner in the Compliance tab) |
| **Execution durability** | Guardrails, budgets, idempotency deduplication and the recovery engine are enforced per execution | PostgreSQL on a persistent volume (the default store resets on restart); with Postgres the scheduler is leader-elected and messaging anti-replay state is shared across replicas |
| **Agent runtime** | Verification of what agents *claim*, never management of what they *are* | Agent processes, containers, scaling and lifecycle. Vexinter enrolls identities; it does not run or destroy workloads |

---

## Pre-deploy checks: `vexinter doctor`

`vexinter doctor` validates the environment the service would see,
without booting it. It applies the same fail-closed rules `app.py`
enforces at startup, so a configuration that would crash or silently
degrade is caught before deploy:

```bash
pip install "vexinter[server]"
vexinter doctor            # full check, incl. network probes
vexinter doctor --offline  # skip clock-skew and license fetches
vexinter doctor -q         # only warnings and failures
```

Exit code is 1 when any check fails. Checks, grouped:

- **Runtime**: Python >= 3.11, package importable, resolved plan
  (license payload, or `VEXINTER_DEFAULT_PLAN` in dev mode).
- **Env vars**: `VEXINTER_PG_DSN` scheme, numeric rate limits,
  `VEXINTER_COOKIE_SAMESITE` in `strict|lax|none`, absolute paths for
  `VEXINTER_KEYRING_DIR` / `VEXINTER_GDPR_INDEX_PATH` /
  `VEXINTER_LICENSE_CACHE`, complete `VEXINTER_LICENSE_*` triple.
- **Keyring vs plan**: `VEXINTER_KEYRING_DIR` set on a plan without a
  persistent keyring is a hard failure (the service refuses to start
  rather than fall back to volatile keys); `VEXINTER_ALLOW_VOLATILE_KEYS=1`
  downgrades it to a warning. The directory must be writable and
  should not live under a backup path.
- **GDPR index**: when `vexinter-pro` is installed,
  `VEXINTER_GDPR_INDEX_PATH` must be set and writable or the
  `/v1/gdpr/*` endpoints stay disabled.
- **Postgres**: `SELECT 1` against `VEXINTER_PG_DSN` when configured
  (skipped if `psycopg` is not installed).
- **Web console**: `vexinter/app/dist` present or `VEXINTER_UI_DIST`
  pointing at a built console.
- **Network** (skipped by `--offline`): clock skew vs the server Date
  header (license signature checks need < 60 s) and license plan /
  status from the verified payload.

`vexinter server` is equivalent to `uvicorn services.app:app` for
convenience; `vexinter-server` remains available as a standalone entry
point.

---

## Data at rest and disk encryption

Vexinter encrypts personal fields at the application layer
(`PrivacyStore`, AES-256-GCM, one key per execution) and messages
end-to-end, but the **database volume itself is not encrypted by the
service**. If the Postgres volume, a snapshot, or a `pg_dump` backup
leaks, an attacker gets event metadata, usage counters and license
caches in cleartext (personal fields stay ciphertext). Treat disk
encryption as your responsibility. Concrete options:

- **Bare-metal / own Linux server:** LUKS on the volume that hosts
  the Postgres data directory. `cryptsetup` on the data partition,
  mount it, point `PGDATA` at the data directory and configure `VEXINTER_PG_DSN` to it, and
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

The same rule applies to the on-disk key stores. `VEXINTER_KEYRING_DIR`
and `VEXINTER_GDPR_INDEX_PATH` both hold key material: the keyring
holds per-execution content keys, and the GDPR index file holds the
per-person keys that seal person-to-execution links in the event log.
Back up neither. A restored keyring or index file resurrects keys that
erasure destroyed, silently defeating crypto-shredding. If you must
copy them for failover, copy them only to an encrypted, access-
controlled location with the same retention policy as the live keys,
and re-destroy person keys after any restore that predates an erasure.

Both paths are fail-closed: `VEXINTER_KEYRING_DIR` on a plan without
persistent keyrings aborts startup (unless
`VEXINTER_ALLOW_VOLATILE_KEYS=1`), and a missing
`VEXINTER_GDPR_INDEX_PATH` disables the `/v1/gdpr/*` endpoints (403)
rather than serve an index that cannot survive a restart.
`GET /v1/compliance/posture` (admin token) reports the effective
posture: store backend, keyring persistence, GDPR index durability and
which guardrails are shared vs per-process. Check it after deploys and
before audits.

## Keys, credentials and rotation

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

## Transport, sessions and TLS

The container does not terminate TLS. Put a reverse proxy in front
(Caddy/Nginx/Traefik). Session cookies default to `Secure` +
`SameSite=Strict`; keep `VEXINTER_COOKIE_SECURE=1` behind HTTPS.

This topology is covered end to end by `tests/test_tls_proxy.py`:
a real TLS-terminating proxy in front of a live uvicorn proves the
app serves correctly, the session cookie keeps its `Secure` +
`HttpOnly` + `SameSite=Strict` flags, `X-Forwarded-For` from a
trusted (loopback) peer reaches the per-client login limiter, and
redirects stay relative so no internal `http://` scheme leaks to
the browser.

For orchestrated deploys prefer Docker secrets / your secret manager
over `env_file`; a single-host `.env` is acceptable for development.

## Durability, scheduling and scale

- **State durability.** The default in-memory event store resets
  executions, memory, counters and the audit log on every restart.
  Any deployment that must keep history must run on PostgreSQL
  (`VEXINTER_PG_DSN`) on a **persistent volume**, never
  ephemeral storage. Common ways teams accidentally reset state:
  CI/CD pipelines that recreate the Postgres container on every
  deploy, stateless pods with the database on `emptyDir`, and
  restores from old backups.
- **Recommended production topology.** Dedicated persistent volume
  for the database, separate from application containers. On
  Kubernetes, Postgres as a `StatefulSet` (or managed instance) with
  a `PersistentVolumeClaim` using a `Retain` reclaim policy; never
  mount the database on the same PVC/lifecycle as the Vexinter pods.
- **Scheduler placement.** With `VEXINTER_PG_DSN` the follow-up
  scheduler is leader-elected: every replica races an atomic lease
  (`vex_scheduler_lease`, TTL `max(15s, 3 x VEXINTER_SCHEDULER_INTERVAL_S)`)
  renewed by a heartbeat independent of tick duration, so
  `VEXINTER_SCHEDULER_INTERVAL_S` can be enabled on all replicas. The
  lease is released on shutdown for fast failover, `check()` fails
  closed on database errors, and leadership is an optimization only:
  the real mutual exclusion is `vex_followup_claim`, a per-attempt
  row inserted before each follow-up executes, so a split-brain window
  (paused leader resumed past its TTL) cannot run the same attempt
  twice. An attempt claimed but never completed goes stale after
  `VEXINTER_FOLLOWUP_CLAIM_STALE_S` (default 300s) and is reclaimed
  through re-verification, never blind re-execution; discards are
  audited as `followup.discarded` events. The leader also reconciles
  pending follow-ups from the event log every
  `VEXINTER_SCHEDULER_SYNC_S` seconds (default 30). Without Postgres
  the scheduler stays per-process: run it on exactly one replica.
- **Multi-node messaging.** With `VEXINTER_PG_DSN` the agent-to-agent
  anti-replay sequence state is shared and durable (`vex_api_seq`,
  scoped per sender tenant, monotonic per sender/recipient pair). The
  accept decision IS the compare-and-swap, committed in the same
  transaction as the `message.sent` event, so a crash can never
  advance the sequence for an unstored message or lose a stored one.
  Caveat: the per-pair floor is strictly increasing, so two honest
  concurrent sends on the same pair can arrive out of order and the
  later-arriving lower sequence is rejected as replay: serialize
  sends per pair or retry with a fresh sequence. Without Postgres the
  sequence floor is per-process: route a given agent pair through a
  single node.
- **Deduplication is cross-replica.** Idempotent task creation
  (`idempotency_key`) and tool-invocation dedup (`client_key`,
  `once_per_execution`, retry blocking) serialize their
  check-then-act sections on a Postgres advisory lock
  (`dedup_guard`), so two replicas racing the same key cannot both
  pass the "no prior work" check and double-execute. Execution state
  transitions were already atomic per execution
  (`append_state_transition`). Verified by multi-process race tests
  (`tests/test_replica_pg_proc.py`). Without Postgres the same
  sections are serialized per-process only: keep idempotent writes
  on a single node. The API itself is safe to replicate for
  authentication and replay protection (Postgres-backed sequence
  guard and rate limiting).
- **Per-client rate limits are replica-safe.** With
  `VEXINTER_REDIS_URL` the limiter is Redis-backed; without it, a
  Postgres-backed store switches to the event-sourced backend:
  allowed requests are counted in fixed windows and flushed to the
  log as batched `rate.track` events (one per second per replica,
  hashed client ids, no PII), which every replica folds back. The
  cap holds across N workers; the trade-off is fixed-window
  semantics (up to ~2x `burst` at a window boundary) and counts
  that lag one flush interval. `VEXINTER_RATE_LIMIT_BACKEND`
  (`auto`/`redis`/`store`/`memory`) overrides the selection;
  embedded or in-memory deployments stay per-process.
- **Execution guardrails and tenant quotas are store-backed.**
  `ExecutionBudgetTracker` (budget, steps, deadline, loop and
  no-progress accounting) persists a compact `budget.track` delta
  per tool call and replays peers' deltas on every invocation, so
  limits hold when an execution's calls spread over N API replicas.
  Deltas carry hashes and counters only, never raw arguments. The
  per-tenant daily execution quota is durable under Postgres
  (`vex_tenant_usage`); without Postgres both it and the ledger
  degrade to per-process state.
- **Agent lifecycle.** Agent instances are identities, not
  containers. Vexinter does not manage, scale or destroy the
  processes agents run on.

## Erasure and legal exposure

The erasure endpoints perform cryptographic destruction exactly as
specified, and the memory conformance suite documents the residue
they leave. Whether that residue satisfies a given erasure request
is a jurisdiction-dependent legal question: the decision belongs to
your counsel, evaluated against your obligations under GDPR or
equivalent regimes. Vexinter provides the mechanism and the honest
documentation of what remains; it cannot provide the legal opinion.
