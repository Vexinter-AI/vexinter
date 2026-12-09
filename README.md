# Vexinter

**Verification, memory, and secure communication infrastructure for AI agents.**

> Developer documentation: **https://vexinter.com/docs**

Vexinter sits between your AI agents and the real world, providing three
fundamental layers that ensure every decision is verifiable, every memory is
useful, and every message is private:

| Layer                        | Function                                                                 | Example                                                                                  |
| ---------------------------- | ------------------------------------------------------------------------ | ---------------------------------------------------------------------------------------- |
| **Operational Verification** | Declarative policies, per-action attestation, immutable log              | A refund agent can only execute if `amount <= 500` and the customer is verified          |
| **Dynamic Memory**           | Episodic/semantic/working memory, controlled retention, tenant isolation | Historical context that evolves with the agent and complies with GDPR (right to erasure) |
| **Secure Communication**     | E2E channels between agents, verifiable identity, granular permissions   | Agent A sends an order to Agent B with non-repudiation and integrity checks              |

---

## Features

- **Verifiable execution**: tasks run under declarative conditions; every tool
  call is attested and appended to a hash-chained, append-only audit log.
- **Memory with governance**: episodic/semantic/working memory tiers,
  retention policies, per-person GDPR erasure that preserves chain integrity.
- **Cryptographic identity**: Ed25519 agent keys, rotation, nonces, signed
  envelopes; X25519 E2E encrypted messaging interoperable across SDKs.
  Hybrid post-quantum mode (ML-DSA-65 signatures + ML-KEM-768 key
  establishment) is on by default, with full classical interop.
- **FastAPI service**: signed data plane + admin control plane, automatic
  PostgreSQL schema migration, rate limiting, circuit breaker, optional Redis.
- **Web console**: React/Vite SPA served at `/vexinter` with HttpOnly-cookie auth
  and theme support.
- **Observability**: Prometheus metrics (`/metrics`), OpenAPI spec
  (`/openapi.json`), health/readiness endpoints.
- **Multi-tenancy**: tenant records with tiers, agent binding, suspension and
  per-tier execution quotas.
- **SDKs**: Python (`vexinter.sdk` sync + `vexinter.remote` async) and
  TypeScript (`@vexinter-ai/sdk` on npm).

---

## Quickstart

### Docker Compose (recommended)

```bash
cp .env.example .env
# Edit .env: POSTGRES_PASSWORD and VEXINTER_ADMIN_TOKEN are required
docker compose up --build
```

Endpoints:

- **API / Console**: http://localhost:8000/vexinter
- **Prometheus Metrics**: http://localhost:8000/metrics
- **OpenAPI Spec**: http://localhost:8000/openapi.json
- **Health**: http://localhost:8000/health (also `/ready`, `/live`, `/health/full`)

The compose file fails fast if required secrets are missing, does not expose
the PostgreSQL port, and runs the service as a non-root user with a
`HEALTHCHECK` and CPU/memory limits (`VEXINTER_CPUS` / `VEXINTER_MEMORY`).

**Production notes**

- **TLS**: the container does not terminate TLS, put a reverse proxy in
  front (Caddy/Nginx/Traefik). Session cookies default to `Secure` +
  `SameSite=Strict`; keep `VEXINTER_COOKIE_SECURE=1` behind HTTPS.
- **Secrets**: `.env` is fine for a single host; for orchestrated deploys
  prefer Docker secrets / your secret manager and drop `env_file`.
- **Scaling**: multiple replicas are safe for the API (Postgres-backed
  sequence guard and rate limiting), but keep `VEXINTER_SCHEDULER_INTERVAL_S`
  enabled on **one** replica only, follow-up scheduling is not
  leader-elected.

### Synchronous SDK

`LocalRuntime` requires `VEXINTER_ADMIN_TOKEN` to be set, or
`VEXINTER_DEV_MODE=1` for local development only:

```bash
export VEXINTER_DEV_MODE=1   # local development only
```

```python
from vexinter.sdk import Task
from vexinter.core.runtime import LocalRuntime
from vexinter.demo import CrmAdapter, BillingAdapter

rt = LocalRuntime([CrmAdapter(), BillingAdapter()])

with Task(
    rt,
    agent="soporte_bot",
    objective="Customer signup and invoice",
    condition={"op": "all", "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "customer",
                   "where": {"email": {"$ref": "input.email"}}},
         "as": "customer"},
        {"op": "field_equals", "from": "customer", "path": "status",
         "equals": "active"}]},
    input={"email": "client@example.com"}
) as t:
    c = t.tools.crm.create_customer({"name": "John Doe", "email": "client@example.com"})
    t.tools.billing.create_invoice({"customer_id": c.id, "amount": 150})
    verdict = t.verify()
    print(f"Status: {verdict.status}")  # "met" | "not_met" | "inconclusive"
```

### Async SDK

```python
import asyncio
import os

from vexinter.identity import AgentKeyMaterial
from vexinter.remote import AsyncRemoteRuntime, AsyncRemoteTask

ADMIN_TOKEN = os.environ["VEXINTER_ADMIN_TOKEN"]


async def main() -> None:
    keys = AgentKeyMaterial()

    # One-time onboarding (admin token): enroll the agent, spawn an
    # instance and issue its credential. The service only stores the
    # public halves, the private keys stay here and sign each request.
    async with AsyncRemoteRuntime(
        "http://localhost:8000", admin_token=ADMIN_TOKEN
    ) as admin_rt:
        await admin_rt.enroll_agent("bot-async")
        inst = await admin_rt.spawn_instance("bot-async")
        creds = await admin_rt.issue_credential(inst["instance_id"], keys)

    async with AsyncRemoteRuntime(
        "http://localhost:8000", credentials=creds
    ) as rt:
        async with AsyncRemoteTask(
            rt,
            agent="bot-async",
            objective="Customer signup",
            condition={"op": "all", "args": [
                {"op": "exists", "system": "crm",
                 "query": {"type": "customer",
                           "where": {"email": {"$ref": "input.email"}}},
                 "as": "customer"},
                {"op": "field_equals", "from": "customer",
                 "path": "status", "equals": "active"}]},
            input={"email": "client@example.com"},
        ) as t:
            await t.tools.crm.create_customer(
                {"name": "Jane Doe", "email": "client@example.com"})
            print("Status:", (await t.verify()).status)


asyncio.run(main())
```

### GDPR erasure

```python
from vexinter.privacy import InMemoryKeyRing, PrivacyStore
from vexinter.store_pg import PostgresEventStore

inner = PostgresEventStore("postgresql://user:pass@localhost:5432/db")
store = PrivacyStore(inner, InMemoryKeyRing())

# Sensitive data is encrypted at rest and redacted in logs.
# Right to erasure (Art. 17 GDPR): destroys content, preserves integrity.
store.erase(execution_id="exec_12345", reason="data subject request")
assert store.verify_chain("task:exec_12345").ok
```

Right to erasure is crypto-shredding: per-record content keys are
destroyed while the append-only hash chain stays verifiable. The HTTP
erasure endpoints are paid-plan features; the mechanism, its
documented residue and the
deployment requirements (`VEXINTER_KEYRING_DIR`,
`VEXINTER_GDPR_INDEX_PATH`, backup exclusions) are covered in
[docs/compliance.md](docs/compliance.md#data-protection-and-gdpr).

---

## Installation

### Community (PyPI)

SDK and library only:

```bash
pip install vexinter
```

Full service (FastAPI + web console):

```bash
pip install "vexinter[server]"
vexinter-server   # or: uvicorn services.app:app
```

For the sources (development, contributing):

```bash
git clone https://github.com/Vexinter-AI/vexinter.git
cd vexinter
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

### Paid plans (signed wheels via the billing endpoint)

Subscribers receive a **license token** (secret) and **customer id**
(`lic_…`) by email after purchase. Configure pip once via `~/.netrc`
(`chmod 600`):

```
machine billing.vexinter.com login lic_xxxxxxxxxxxxxxxx password <token>
```

then install the signed wheel. Your welcome email contains the exact
`pip install` URL for the current version (the endpoint only serves
wheels to active licenses):

```bash
pip install https://billing.vexinter.com/pro/vexinter_pro-<version>-py3-none-any.whl
```

---

## Licensing and commercial model

Vexinter is **source-available** under the
[Community License](LICENSE-COMMUNITY.md): free for
non-commercial use (personal projects, hobby, education, research,
evaluation, and nonprofit/government entities). Commercial use,
including **internal use inside for-profit organizations** to automate
business processes, requires a paid [subscription](https://vexinter.com/#pricing)
(Professional / Business). See the
[Terms of Service](TERMS-OF-SERVICE.md) and the
[license page](https://vexinter.com/license).

Paid plans ship as a separately signed `vexinter-pro` package whose
license validation is pure local cryptography: Ed25519-signed license
documents fetched at most daily, verified against a vendor root key
compiled into the binaries, cached for 7 days of offline grace. Plan
features are enforced per operation (registered agents, MCP
connectors, persistent encrypted memory via `VEXINTER_KEYRING_DIR`,
GDPR erasure endpoints, per-task token ceilings, `max_instances`).
When a subscription ends the instance returns to Community limits
within ~24h without interrupting running work; env vars alone never
unlock paid tiers. The vendor backend only _issues_ documents, never
sits in your request path.

Full plan tables and the license lifecycle: [docs/compliance.md](docs/compliance.md#plans-and-licensing).

---

## Architecture

```
┌────────────────────────────────────────────────────────────┐
│                      AGENT / CLIENT                        │
│  ┌──────────────────────────────────────────────────────┐  │
│  │ vexinter.sdk.Task    vexinter.remote.AsyncRemoteTask │  │
│  └──────────────────────────────────────────────────────┘  │
└──────────────────────────┬─────────────────────────────────┘
                           │ HTTPS + Ed25519 Signed Requests
                           ▼
┌────────────────────────────────────────────────────────────┐
│                    VEXINTER SERVICE (FastAPI)              │
│  ┌──────────────────┐  ┌────────────────────────────────┐  │
│  │ Data Plane       │  │ Control Plane (Admin)          │  │
│  │ /v1/tasks        │  │ /v1/identity/*                 │  │
│  │ /v1/messages     │  │ /v1/cases, /v1/followups       │  │
│  │ /v1/memory       │  │ /v1/metrics, /v1/checkpoints   │  │
│  └──────────────────┘  └────────────────────────────────┘  │
│                           │                                │
│              ┌────────────┴────────────┐                   │
│              ▼                         ▼                   │
│      ┌─────────────┐           ┌──────────────┐            │
│      │ PostgreSQL  │           │  Console     │            │
│      │ (Events +   │           │  React/Vite  │            │
│      │  Hashchain) │           │  (/vexinter) │            │
│      └─────────────┘           └──────────────┘            │
└────────────────────────────────────────────────────────────┘
```

---

## Configuration

Copy `.env.example` to `.env`: it is the canonical, annotated list of
every variable the service reads (store, auth, rate limits, guardrails,
memory, notifications, keyring, GDPR index and license settings). The
essentials:

| Variable                | Purpose                                                                    |
| ----------------------- | -------------------------------------------------------------------------- |
| `VEXINTER_PG_DSN`       | PostgreSQL DSN; without it the store is `InMemoryEventStore` (dev only)    |
| `VEXINTER_ADMIN_TOKEN`  | Control-plane token; without it the service runs in dev mode               |
| `VEXINTER_DEV_MODE`     | `"1"` disables auth and honors `VEXINTER_DEFAULT_PLAN`, **dev only**       |
| `VEXINTER_ADAPTERS`     | `"module:Class,other:Factory"` custom connectors                           |
| `VEXINTER_KEYRING_DIR`  | Persistent `FileKeyRing` dir (paid plans; startup fails closed otherwise)  |
| `VEXINTER_GDPR_INDEX_PATH` | Shared GDPR person-index path; `/v1/gdpr/*` is disabled without it      |
| `VEXINTER_LICENSE_*`    | License endpoint, customer id and token (Pro only, see above)              |

With `VEXINTER_PG_DSN` set, the event log is PostgreSQL-backed and
`TierUsage` quotas, `TenantService` membership/tier state, per-execution
budget guardrails (via `budget.track` ledger events), and the GDPR
person index and erasure requests all survive restarts and work across
multiple workers. With `InMemoryEventStore` they are per-process only.

See `.env.example` for the complete annotated list and the
**Configuration** section of the [developer docs](docs/developers.md#configuration)
for the grouped reference.

### Authentication

- **SPA / console**: `POST /v1/auth/login` exchanges the token for an
  **HttpOnly session cookie** (`vex_spa`, HMAC-signed,
  `SameSite=Strict` by default via `VEXINTER_COOKIE_SAMESITE`,
  optional `Secure`, 8h). The token is never stored in `localStorage`.
- **Non-browser clients** (SDK, scripts, Prometheus): `X-Vex-Admin` header or
  `Authorization: Bearer`.

### Multi-tenancy

Tenant records (name, tier, status, members with roles, per-tier quotas)
are enforced by the service: agents bind to tenants via
`POST /v1/admin/tenants/{id}/agents`, bound agents inherit tenant status
(suspension rejects with 403) and the tier's daily execution quota
(`POST /v1/tasks` returns 429 past the cap). Admin CRUD lives under
`/v1/admin/tenants*`; with `VEXINTER_PG_DSN` everything persists in
`vex_tenant*` tables, otherwise it is process-local.

> **Isolation scope**: enforcement is per-agent, a credential resolves to an
> agent, the agent to its tenant, and the tenant's status/quota apply. The
> event store itself is a single shared log: queries are not row-filtered by
> tenant, so cross-tenant reads are prevented by credential scoping, not by
> storage-level separation.

### Tasks and execution guardrails

A **task** is one accepted objective execution (`POST /v1/tasks`) that
ends in a terminal state (met / not_met / inconclusive / failed /
cancelled). Every execution is bounded by conservative defaults,
overridable per task at creation: tool-call cap
(`VEXINTER_MAX_STEPS`, 100), wall-clock deadline (1800s), identical-call
loop, call-pattern cycle and no-progress guards, optional token/USD
budgets (`max_tokens` is hard-capped on Community), and bounded subtask
delegation (`VEXINTER_MAX_SUBTASK_DEPTH`/`_PER_TASK`). Tasks are never
double-created on retry (`idempotency_key` returns the same task);
invalid requests and quota denials consume no unit. Plan-gated
features resolve from the signed license document described above;
`VEXINTER_DEFAULT_PLAN` is honored only in dev mode.

Full reference, including the budget fields and Python SDK knobs:
[docs/developers.md](docs/developers.md#guardrails-and-plan-limits).

---

## Observability

Prometheus metrics at `/metrics` (admin token or `VEXINTER_METRICS_TOKEN`),
OpenAPI spec at `/openapi.json`, health/readiness probes (`/health`,
`/ready`, `/live`, `/health/full`) and a per-task hash-chain audit
endpoint (`/v1/tasks/{id}/audit`). Counters cover executions, final
states, false successes, discrepancies, retries/compensations, human
decisions, rejections, auth errors, integrity failures and messaging
rejections, all derived exclusively from the append-only event log.

---

## Tests

```bash
pytest -v                              # full suite (testcontainers + Docker)
pytest -m "not pg and not live" -v     # unit tests only (no DB)
cd packages/sdk-ts && npm test         # TypeScript SDK tests
```

Current result: **337 passed, 5 skipped** (Python) + 55 SDK tests. `ruff` and
`mypy` are clean.

---

## Project structure

```
Vexinter/
├── packages/sdk-ts/        # TypeScript SDK (@vexinter-ai/sdk, public npm)
├── vexinter/               # Python package
│   ├── core/               # events, store, crypto, state machine, verifier,
│   │                       #   multitenancy, tiers, memory, recovery, ...
│   ├── identity/           # agent identity, hybrid PQC envelopes, messaging
│   ├── privacy.py          # PrivacyStore, KeyRing, E2E encryption
│   ├── remote.py           # AsyncRemoteRuntime / AsyncRemoteTask
│   ├── sdk.py              # Task / LocalRuntime high-level SDK
│   ├── store_pg.py         # PostgreSQL EventStore + SequenceGuard
│   ├── demo.py             # Example adapters (CRM, Billing)
│   ├── invoiceninja.py     # Invoice Ninja adapter
│   ├── models/             # shared models (budget, ...)
│   └── app/                # Web console (React + Vite + Tailwind)
├── services/app.py         # FastAPI server (API + console + metrics + webhooks)
├── sql/schema.sql          # PostgreSQL schema
├── tests/                  # pytest suite (unit + PG integration)
├── examples/               # demos and benchmarks
├── .github/workflows/      # CI (ruff+mypy+pytest), publish, sdk-ts release
├── Dockerfile / docker-compose.yml / .env.example
├── LICENSE-COMMUNITY.md   # Source-available license (non-commercial; MIT only if abandoned)
├── TERMS-OF-SERVICE.md     # Commercial terms
├── SECURITY.md             # Vulnerability reporting policy
└── docs/                   # Full documentation: overview, developers,
                            #   deployment, compliance (vexinter.com/docs)
```

Paid-only modules (license enforcement, GDPR erasure endpoints,
`FileKeyRing`) ship in the signed `vexinter-pro` package delivered to
subscribers; they are intentionally absent from this tree.

---

## Links

- Website & pricing: https://vexinter.com
- Terms of Service: https://vexinter.com/terms
- License: https://vexinter.com/license
- Security policy: [SECURITY.md](SECURITY.md)

## Support

- Community: GitHub issues on `Vexinter-AI/vexinter`
- Paid plans: `support@vexinter.com` (Professional: 48h response SLA,
  Business: 8h response SLA). Include your **customer ID** (`lic_…`,
  shown in your welcome email and as `VEXINTER_LICENSE_ID` in `.env`)
  so we can verify your plan and apply the SLA, it is also visible in
  the footer of every billing email.

---

_v0.7.0, December 2026_
