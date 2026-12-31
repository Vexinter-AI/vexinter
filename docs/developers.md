# Developers

Installation, quickstart, SDKs, HTTP API and configuration for
integrating Vexinter or running it yourself. For the boundaries of
what the system does and does not cover, and which side of each
boundary is yours, see **A shared responsibility model** in the
Overview tab.

---

## Requirements

- **Python**: 3.11 or newer for the Python SDK and local runtime.
- **Community edition**: `pip install vexinter` from PyPI (source
  available, non-commercial use).
- **Service**: PostgreSQL 16+ and Docker, `docker compose up --build`
  brings up the API and its dependencies.
- **TypeScript SDK**: Node.js 20+ and `npm install @vexinter-ai/sdk`
  (MIT licensed, safe to embed in any product).
- **Pro edition**: subscribers receive installation credentials by
  email after purchase. See your welcome email.

<div class="callout">
<strong>Persistence warning. Read before self-hosting.</strong>
The default in-memory store resets <em>everything</em>, executions,
memory and the audit log, on every restart. Any deployment that
must keep history has to run on PostgreSQL.
Without it there is no durable state at all. See "Preserving state
on self-hosted deployments" under Guardrails and plan limits.
</div>

---

## Declaring success: the five questions

Before any code, the idea the whole product is built on: a condition
is not a test of what the agent *did*. It is a declaration of what
must be **true in the outside world** when the task ends. The
verifier never asks the agent "did you succeed?"; it re-reads your
CRM, your billing system, your database and checks the claim against
what is actually there.

<div class="callout">
<strong>Question zero, before anything else: does this check read
the real system, or the agent's own narrative?</strong> Only the
first can ever produce <code>met</code>. Fields under
<code>steps</code>, tool reports and anything the agent said about
its own work are <em>claimed data</em>: the verifier refuses to let
them prove anything and returns <code>inconclusive</code> /
<code>not_independent</code> every single time. If a leaf reads
<code>steps</code>, delete it before you write the rest of the
condition.
</div>

Answer these five questions for every task. Each maps to operations
in the DSL; the syntax comes later, the questions come first:

| Question | What it catches |
| --- | --- |
| What records must **exist**? | The write never landed |
| Exactly **how many**? | Duplicates from retries or loops |
| Do the right **fields** hold? | Wrong values written correctly |
| Do **related** records line up? | An invoice pointing at the wrong customer |
| What must **not** exist / what **changed**? | Orphans, double-charges, no-op tasks |

The last row is the one people skip and the one that catches the
subtlest failures: **negative space**. "Exactly one invoice exists"
passes on a hallucinated record; "no second customer was created and
no existing email changed" does not. A condition that only checks
existence verifies that *a* write happened, not that it was the
*right* write.

A robust condition usually answers at least three of the five. A
fragile one answers only the first, or worse, answers none and trusts
the agent's word.

The full design guide (worksheet, fragile vs. robust anatomy, verdict
evidence, inconclusive handling) lives in **Designing verification
conditions** below. Read it before writing conditions for anything
beyond a demo.

---

## Quickstart

<div class="callout">
<strong>New to verification conditions?</strong> The mental model fits
in one sentence: a condition declares what must be true in the real
system, and the verifier checks it independently of anything the
agent claims. The
<a href="#developers-declaring-success-the-five-questions">five
questions</a> above are the whole framework; everything below is
syntax.
</div>

### Local runtime (no service)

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

with Task(rt, agent="support_bot", objective="Create customer and invoice",
          condition={"op": "all", "args": [
              {"op": "exists", "system": "crm",
               "query": {"type": "customer",
                         "where": {"email": {"$ref": "input.email"}}},
               "as": "customer"},
              {"op": "field_equals", "from": "customer", "path": "status",
               "equals": "active"}]},
          input={"email": "customer@example.com"}) as t:
    c = t.tools.crm.create_customer(
        {"name": "Jane Doe", "email": "customer@example.com"})
    t.tools.billing.create_invoice({"customer_id": c.id, "amount": 150})
    verdict = t.verify()
    print(verdict.status)
```

### Remote service, zero-config (dev container)

To try the service without configuring keys or adapters:
`docker-compose.dev.yml` is self-contained (no `.env` needed). It
runs the API with a fixed throwaway admin token and the demo CRM
and billing systems loaded, and a one-shot `setup` step enrols a
demo agent, generates throwaway key material and writes a
ready-to-run client under `dev-keys/`.

```bash
git clone https://github.com/Vexinter-AI/vexinter && cd vexinter
mkdir -p dev-keys   # keeps the output dir owned by you
docker compose -f docker-compose.dev.yml up -d --build
pip install vexinter        # client only, Community edition
python3 dev-keys/demo_task.py
```

`demo_task.py` creates a customer and an invoice through the service
and prints the verdict. The condition is checked against the demo
systems' real state on the service, not against what the agent
claims, and the data plane uses the same signed-credential path as
production. Everything else is ephemeral: demo system state lives
in container memory and the keys under `dev-keys/` are throwaway.
Never expose this setup.

### Remote service: manual enrollment (advanced)

The production-shaped path: a real admin token, the full credential
lifecycle and signed requests, step by step. Skip this if you only
want to try the service; the dev container above covers that.

Linux/macOS (bash):

```bash
# 0. Clone, configure and start the service
git clone https://github.com/Vexinter-AI/vexinter && cd vexinter
cp .env.example .env   # set VEXINTER_ADMIN_TOKEN to a strong secret
export VEXINTER_ADMIN_TOKEN=<the same value you put in .env>
docker compose up --build -d   # starts PostgreSQL + API in the background

# Optional pre-deploy check (same fail-closed rules the service applies):
pip install "vexinter[server]" && vexinter doctor   # add --offline to skip network checks

# 1. Enroll an agent (admin token)
curl -X POST http://localhost:8000/v1/identity/agents \
     -H "X-Vex-Admin: $VEXINTER_ADMIN_TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"agent_id": "bot-1", "allowed_tools": ["crm.create_customer"]}'

# 2. Spawn an agent instance (admin token)
curl -X POST http://localhost:8000/v1/identity/instances \
     -H "X-Vex-Admin: $VEXINTER_ADMIN_TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"agent_id": "bot-1"}'

# 3. Issue a credential for the instance (admin token). `inst_…` is the
#    `instance_id` field returned by step 2. First generate the agent's
#    key material. Vexinter only ever stores the PUBLIC halves; the
#    private halves stay on your machine and sign every request. They
#    are written to a file with 0600 permissions (never printed, so
#    they do not end up in your shell history):
pip install vexinter   # Community edition, if not already installed
python3 - <<'PY'
import json, os
from vexinter.identity import AgentKeyMaterial
k = AgentKeyMaterial()
fd = os.open("bot-1.keys.json",
             os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w") as f:
    json.dump({"signing_priv": k.signing_priv_b64,
               "encryption_priv": k.encryption_priv_b64}, f)
print("signing_pub    =", k.signing_pub_b64)
print("encryption_pub =", k.encryption_pub_b64)
PY
#    (if bot-1.keys.json already exists, delete it or pick another name)
#    paste the two *_pub values into the curl below. The response's
#    `credential_id` is the `<agent-credential>` used in step 4:
curl -X POST http://localhost:8000/v1/identity/credentials \
     -H "X-Vex-Admin: $VEXINTER_ADMIN_TOKEN" \
     -H 'Content-Type: application/json' \
     -d '{"instance_id": "inst_…", "signing_pub": "…", "encryption_pub": "…"}'

# 4. Create a task. The data plane does not accept Bearer tokens: every
#    request is signed with the agent's Ed25519 private key
#    (X-Vex-Credential/Timestamp/Sequence/Signature headers), so raw
#    curl cannot do it. Use the client, which signs every call:
python3 - <<'PY'
from vexinter.identity import AgentKeyMaterial
from vexinter.remote import RemoteCredentials, RemoteRuntime, RemoteTask

import json
_k = json.load(open("bot-1.keys.json"))
keys = AgentKeyMaterial.from_private_b64(
    _k["signing_priv"], _k["encryption_priv"])
creds = RemoteCredentials(
    agent_id="bot-1",
    instance_id="<inst_… from step 2>",
    credential_id="<credential_id from step 3>",
    keys=keys)

with RemoteRuntime("http://localhost:8000", credentials=creds) as rt:
    with RemoteTask(rt, agent="bot-1",
                    objective="Create customer and invoice",
                    condition={"op": "all", "args": [
                        {"op": "exists", "system": "crm",
                         "query": {"type": "customer",
                                   "where": {"email": {"$ref": "input.email"}}},
                         "as": "customer"},
                        {"op": "field_equals", "from": "customer",
                         "path": "status", "equals": "active"}]},
                    input={"email": "customer@example.com"},
                    idempotency_key="order-12345") as t:
        print(t.verify().status)
PY
```

The Python client (`vexinter.remote.RemoteTask` / `AsyncRemoteTask`,
sync/async) ships inside the `vexinter` package under the Community
License. It is the same package as the runtime, not a separate SDK.
`@vexinter-ai/sdk` on npm (`AsyncRemoteRuntime`) is MIT licensed. All
three accept `idempotency_key` and a `budget` object.

### Real-world example: invoicing agent on Invoice Ninja

The demo adapters above are in-memory. For a real deployment, Vexinter
ships adapters for **Invoice Ninja** (self-hosted or cloud) in the
**Community edition**, every write goes through the verification
pipeline against the live instance:

```python
import os
from vexinter import Vexinter
from vexinter.invoiceninja import (
    InvoiceNinjaBilling, InvoiceNinjaClient, InvoiceNinjaCrm,
)

client = InvoiceNinjaClient(
    os.environ["INVOICENINJA_URL"], os.environ["INVOICENINJA_API_TOKEN"])

vex = Vexinter(embedded=True,
               adapters=[InvoiceNinjaCrm(client),
                         InvoiceNinjaBilling(client)])

# Onboard a customer and issue their first invoice. The condition is
# evaluated against the REAL instance: not against what the agent
# claims it did.
CONDITION = {
    "op": "all",
    "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "customer",
                   "where": {"email": {"$ref": "input.email"}}},
         "as": "customer"},
        {"op": "count", "system": "billing",
         "query": {"type": "invoice",
                   "where": {"customer_id": {"$ref": "customer.id"}}},
         "equals": 1},
    ],
}

with vex.task(agent="billing_bot",
              objective="Onboard jane@acme.com and invoice her $150",
              condition=CONDITION,
              input={"email": "jane@acme.com"}) as t:
    c = t.tools.crm.create_customer(
        {"name": "Jane", "email": "jane@acme.com"})
    t.tools.billing.create_invoice({"customer_id": c.id, "amount": 150})
    print(t.verify().status)   # met | failed | inconclusive
```

Prefer a starting point over writing the DSL? Every shipped adapter
exposes `example_condition()`, a ready-to-edit condition for its main
flow: `invoiceninja.example_condition()`, `stripe.example_condition()`,
`hubspot.example_condition()`, `salesforce.example_condition()`. And
`t.verify().explain()` renders the verdict tree as readable lines
(`ok`/`FAIL`/`?` per clause with the observed values) instead of raw
dicts; it works on remote verdicts too.

The CRM adapter deduplicates customers by email, a retry after a
network cut returns the existing record instead of creating a
duplicate, and the billing adapter supports a human-approval mode
for invoices above a threshold. Pair it with the HITL endpoints
(`/v1/tasks/{id}/hitl/*`) for a four-eyes check before money moves.

This shape is what the benchmark exercises end to end: 280 runs
against a real self-hosted Invoice Ninja v5 with a local 4B model,
0 false success reports in the Vexinter arms while baseline arms
claimed success on failures 42% of the time
([BENCHMARK.md §4.8](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#48-billing-domain-real-invoice-ninja-local-model)).

**Runnable version.** `examples/billing_invoiceninja.py` runs the
whole story in one file: a billing agent onboards a customer and
issues an invoice under a condition that requires exactly one
issued invoice, then a second scenario retries the invoice call and
shows the verifier catching the real duplicate (`count=2,
expected=1` → `not_met`).

```bash
git clone https://github.com/Vexinter-AI/vexinter
cd vexinter
pip install .
python examples/billing_invoiceninja.py
```

With no configuration it runs against the in-memory demo systems,
so the clone-to-verdict path takes about two minutes. Point it at a
real Invoice Ninja v5 instance (self-hosted docker or cloud) with
two env vars and the identical condition is evaluated against the
live API:

```bash
export INVOICENINJA_URL=https://ninja.example.com
export INVOICENINJA_API_TOKEN=...
python examples/billing_invoiceninja.py
```

### Certified connectors: Stripe, HubSpot, Salesforce

Community edition also ships adapters for three hosted CRMs/billing
APIs. Each implements the same `ToolAdapter` contract as Invoice
Ninja: measured idempotency semantics, `IndeterminateOutcome` on
network cuts and 5xx, `observe()` reads for the verifier, and an
`adapters_from_env` factory for `VEXINTER_ADAPTERS`.

| Connector | Systems exposed | Idempotency | Consistency |
|---|---|---|---|
| `vexinter.stripe` | `crm` (customers), `billing` (payment intents + refunds) | Native `Idempotency-Key` header on every write | strong |
| `vexinter.hubspot` | `crm` (contacts) | Business: search-by-email before create, 409 confirmed by re-search | eventual (search index lags writes) |
| `vexinter.salesforce` | `crm` (accounts) | Business: SOQL pre-check on `Name` (best-effort; `Name` is not unique) | strong |

```bash
# Stripe test mode (sk_test_...): customers + PaymentIntents,
# pm_card_visa confirms succeed, refunds compensate.
export VEXINTER_ADAPTERS=vexinter.stripe:adapters_from_env
export STRIPE_SECRET_KEY=sk_test_...

# HubSpot developer/test portal: Service Key (Settings >
# Integrations > Service Keys) with contacts read/write scopes.
export VEXINTER_ADAPTERS=vexinter.hubspot:adapters_from_env
export HUBSPOT_PRIVATE_APP_TOKEN=<service-key>

# Salesforce Developer Edition org: OAuth2. External Client Apps use
# the client_credentials grant (enable "Client credentials flow" in
# the app and pick the run-as user); legacy Connected Apps can use
# SALESFORCE_GRANT=password with the security token appended to the
# password.
export VEXINTER_ADAPTERS=vexinter.salesforce:adapters_from_env
export SALESFORCE_DOMAIN=mydomain.my.salesforce.com
export SALESFORCE_CLIENT_ID=... SALESFORCE_CLIENT_SECRET=...
export SALESFORCE_GRANT=client_credentials
# SALESFORCE_USERNAME=... SALESFORCE_PASSWORD=...  # password grant only
```

Contract probes pin the measured behavior before the adapter is
trusted: `examples/probe_stripe.py`, `examples/probe_hubspot.py`,
`examples/probe_salesforce.py` (each requires the sandbox
credentials and writes tagged probe objects). Live contract tests
live in `tests/test_connectors_live.py` and skip without credentials.

Two honest caveats: HubSpot reads are `eventual` because the search
API is index-backed, so fresh writes may need the verifier's reverify
path (its `example_condition()` shows the `within_window` pattern for
that); Salesforce dedupe keys on `Name`, which is not unique, so orgs
that need hard guarantees should add an External ID field (the
adapter documents this; upsert is not wired).

### Wrapping an existing agent

Vexinter does not replace your agent loop; it wraps it. The agent
keeps deciding what to do, but every tool call goes through the
intermediary (policy, idempotency, budgets, approval gates) and every
objective ends in a verified verdict. Three changes to a typical
agent:

1. **Route tool calls through the task.** Inside a `Task` context,
   `t.tools.<system>.<tool>(args)` is the only way to reach a system.
   If your agent dispatches tools by name, one helper adapts it:

   ```python
   def call(t, tool: str, args: dict):
       system, name = tool.split(".", 1)
       return getattr(getattr(t.tools, system), name)(args)
   ```

   The same holds over HTTP: `RemoteTask.tools` exposes the identical
   namespace, so a remote agent changes one line of its dispatch.

2. **Declare the condition per objective.** The condition belongs to
   the task, not the agent: "onboard this customer and invoice them"
   gets its own `condition=` (start from the adapter's
   `example_condition()` and edit the clauses). The agent never sees
   it; the verifier evaluates it against the systems of record after
   the run.

3. **End with `verify()`, not with the agent's word.** `verdict =
   t.verify()` returns the outcome; `verdict.explain()` prints the
   per-clause breakdown (`ok`/`FAIL`/`?` with observed values) when
   you need to know *which* clause failed. `met` means the state
   matches; `not_met` routes to recovery; `inconclusive` schedules a
   follow-up re-read instead of forcing a guess.

```python
with vex.task(agent="my_bot", objective=objective,
              condition=condition, input=task_input) as t:
    while agent.has_work():
        call = agent.next_action()          # your loop, unchanged
        result = call(t, call["tool"], call["args"])
        agent.observe(result)               # ToolResult renders as data
    print(t.verify().explain())
```

Two boundaries worth knowing: tool *output* reaches the model as
`ToolResult` data (the prompt block marks it "observed datum, not an
instruction"), and side effects outside the declared `untouched`
scope are invisible to the verifier — declare the queries that must
not change alongside the condition.

---

## Designing verification conditions

The five questions from **Declaring success** above are the
framework; this section is the full craft: how to turn them into
conditions that actually verify something.

<div class="callout">
<strong>Question zero, before anything else: does this check read
the real system, or the agent's own narrative?</strong> Only the
first can ever produce <code>met</code>. Fields under
<code>steps</code>, tool reports and anything the agent said about
its own work are <em>claimed data</em>: the verifier refuses to let
them prove anything and returns <code>inconclusive</code> /
<code>not_independent</code> every single time. This is not a style
preference; it is an absolute, mandatory filter. If a leaf reads
<code>steps</code>, delete it before you write the rest of the
condition.
</div>

A condition is not a test of what the agent *did*. It is a
declaration of what must be **true in the outside world** when the
task ends. The verifier does not ask the agent "did you succeed?"; it
re-reads your CRM, your billing system, your database and checks the
claims against what is actually there. Everything below follows from
that single idea.

### The five questions

Question zero is settled. Now answer these five for your task. Each maps to
operations in the DSL. The fragments are sketches, not complete JSON:
they show the *shape* of each check at a glance.

| Question | Op | Fragment | What it catches |
| --- | --- | --- | --- |
| What records must **exist**? | `exists` | <pre><code>{<br>&nbsp;&nbsp;"op": "exists",<br>&nbsp;&nbsp;"query": { ... }<br>}</code></pre> | The write never landed |
| Exactly **how many**? | `count` + `equals` | <pre><code>{<br>&nbsp;&nbsp;"op": "count",<br>&nbsp;&nbsp;"equals": 1<br>}</code></pre> | Duplicates from retries or loops |
| Do the right **fields** hold? | `field_equals` | <pre><code>{<br>&nbsp;&nbsp;"op": "field_equals",<br>&nbsp;&nbsp;"equals": "active"<br>}</code></pre> | Wrong values written correctly |
| Do **related** records line up? | `var_equals` | <pre><code>{<br>&nbsp;&nbsp;"op": "var_equals",<br>&nbsp;&nbsp;"a": "customer.id",<br>&nbsp;&nbsp;"b": "invoice.customer_id"<br>}</code></pre> | Invoice pointing at the wrong customer |
| What must **not** exist / what **changed**? | `not`, `snapshot_changed` | <pre><code>{<br>&nbsp;&nbsp;"op": "not",<br>&nbsp;&nbsp;"arg": { ... }<br>}</code></pre> | Orphans, double-charges, no-op tasks |

A robust condition usually answers at least three of them. A fragile
one answers only the first, or worse, answers none and trusts the
agent's word.

### From rule to condition: design before you write JSON

The DSL is small, but jumping straight to JSON produces conditions
that *look* complete and verify nothing. The habit that prevents
this is two steps: translate the business rule into the five
questions, then sketch the evaluation as a tree. The JSON is just
that tree serialized.

**Step 1, the worksheet.** For every task, fill this in before
touching the DSL:

| Slot | Your answer | Becomes in the DSL |
| --- | --- | --- |
| Inputs | What does the task receive? | `$ref` values in `where` clauses |
| Expected writes | What records must exist when it ends? | `exists` leaves |
| Cardinality | Exactly how many of each? | `count` + `equals` |
| Relations | Which records must point at which? | scoped `$ref`, `var_equals` |
| Negative space | What must NOT exist or change? | `not`, `snapshot_changed` |

**Step 2, sketch the tree.** Conditions are boolean trees, and the
two kinds of nodes behave very differently:

- **Internal nodes** (`all`, `any`, `not`, `within_window`) only
  combine or decorate verdicts. They never touch your systems.
- **Query leaves** (`exists`, `count`, `snapshot_changed`) are the
  only nodes that talk to your adapters. Every check against the
  outside world starts here.
- **Binding inspectors** (`field_equals`, `var_equals`, `step_ok`)
  do not query anything. They read fields of records already
  fetched by an `exists`/`count` (or the recorded result of a plan
  step) and compare them, which is why they can only run on values
  an earlier leaf or step bound.

A useful sketch, one line per leaf:

```
all of:
  exists?  crm.customer WHERE email = input.email
           -> bind as `customer`
  count?   billing.invoices WHERE customer_id = customer.id
           -> must equal 1
  not?     exists billing.invoice WHERE customer_id = customer.id
                AND status = "void"
```

As a tree, the same thing:

```
all                      <- verdict = worst of children
├── exists (crm)         <- queries the CRM adapter
│   └── as: customer     <- binds the record for $ref
├── count (billing)      <- queries the billing adapter
└── not
    └── exists (billing) <- queries the billing adapter
```

Each `exists?`/`count?`/`not?` line is one leaf or one wrapper, and
each `->` line is a detail of that node (`as`, `equals`, scope).
When the sketch is right, writing the JSON is transcription, not
design.

**Worked example, one business rule end to end.** Take the rule:
*"when the billing agent onboards a customer it must create exactly
one invoice for them, and no voided invoice may exist for that
customer."*

Answering the worksheet:

- **Inputs**: `input.email`, the customer identifier the task carries.
- **Expected writes**: one customer record in the CRM, one invoice in
  billing.
- **Cardinality**: exactly 1 invoice. A retry must not produce 2.
- **Relations**: the invoice's `customer_id` must equal the customer's
  real id, not just any id.
- **Negative space**: no invoice with `status: "void"` linked to that
  customer.

In pseudocode, before any JSON exists:

```
customer = FIND crm.customers WHERE email = input.email
REQUIRE customer exists                        else not_met
REQUIRE COUNT billing.invoices
        WHERE customer_id = customer.id == 1
REQUIRE NOT EXISTS billing.invoices
        WHERE customer_id = customer.id AND status = "void"
```

The same tree, drawn:

```mermaid
flowchart TD
    ALL["all"] --> C1["exists · crm.customer<br/>email = input.email<br/>bind as: customer"]
    ALL --> C2["count · billing.invoices<br/>customer_id = customer.id<br/>equals: 1"]
    ALL --> N1["not"]
    N1 --> C3["exists · billing.invoice<br/>customer_id = customer.id<br/>status = void"]
```

Each `REQUIRE` is one leaf; the three together are wrapped in `all`.
Notice what the sketch already decided: the root combinator, the
scope of every query (`input.email` and the `customer` binding), and
the fact that `not` wraps a leaf instead of standing alone. The
sections below dissect what each leaf proves and the failure modes
to avoid; by then the JSON should feel like the last step, not the
first.

### How a condition evaluates

Before any JSON, the shape of the thing you are writing. A condition
is a tree whose nodes do one of three jobs, and the verdict is
whatever the worst child reports, propagated upward:

```mermaid
flowchart TD
    T["task ends"] --> ROOT{"root combinator<br/>all · any · not"}
    ROOT --> Q["query leaves<br/>exists · count · snapshot_changed"]
    ROOT --> B["binding checks<br/>field_equals · var_equals"]
    ROOT --> S["claimed data<br/>steps.* · tool reports"]
    Q --> V["leaf verdicts"]
    B --> V
    S --> X["never met:<br/>inconclusive / not_independent"]
    V --> R{"combine up"}
    R --> M["met"]
    R --> N["not_met"]
    R --> U["inconclusive"]
```

Internal nodes only combine child verdicts and never touch your
systems. Query leaves are the only nodes that re-read the outside
world. Binding checks compare fields of records an earlier leaf
fetched. And claimed data, the agent's own narrative, is a dead end:
it can never produce `met`. The JSON blocks below are this diagram
written literally.

### Anatomy of a fragile condition

```json
{
  "op": "field_equals",
  "from": "steps",
  "path": "crm.create_customer.status",
  "equals": "ok"
}
```

This looks reasonable and is worthless, for two independent reasons:

1. **`steps` is claimed data.** It is what the *tool reported back to
   the agent*, not an independent observation. The verifier refuses to
   let claimed values prove anything: this node returns
   `inconclusive / not_independent` every single time. The agent could
   report `"status": "ok"` while the write silently failed. The
   condition would "pass" on a lie.
2. **It checks the report, not the world.** Even if it could evaluate,
   it verifies the agent's narrative, not the CRM's state. The entire
   point of Vexinter is that the CRM is the source of truth.

The corrected version asks the real system:

```json
{
  "op": "exists",
  "system": "crm",
  "query": {"type": "customer",
            "where": {"email": {"$ref": "input.email"}}},
  "as": "customer"
}
```

`exists` queries the CRM adapter directly, scoped to *this task's*
email via `$ref`. `as: "customer"` binds the found record so later
nodes can reference `customer.id`. That binding is what makes the
rest of the condition possible.

### Anatomy of a robust condition

Here is the Invoice Ninja condition from the quickstart, dissected:

```json
{
  "op": "all",
  "args": [
    {"op": "exists", "system": "crm",
     "query": {"type": "customer",
               "where": {"email": {"$ref": "input.email"}}},
     "as": "customer"},
    {"op": "count", "system": "billing",
     "query": {"type": "invoice",
               "where": {"customer_id": {"$ref": "customer.id"}}},
     "equals": 1}
  ]
}
```

Why each piece earns its place:

- **`exists` + `as`**: proves the customer is *in the CRM* (not just
  claimed), and binds its real `id` for downstream checks. If the
  write failed, this is `not_met`, a true negative.
- **`count` scoped by `$ref`**: counts invoices *for that customer
  only*. An unscoped `{"type": "invoice"}` count would pass or fail
  based on unrelated billing history. The most common way conditions
  lie without technically lying.
- **`equals: 1`**: the duplicate guard. If a retry created two
  invoices, count is 2 → `not_met`. Presence-only checks miss this
  entirely.
- **`all`**: every clause must hold. Its semantics are worst-of:
  any `not_met` child fails the whole condition; an `inconclusive`
  child (source down, weak consistency) yields `inconclusive`, never
  a false pass or false fail.

What a *complete* version adds. The negative space:

```json
{"op": "not", "arg": {"op": "exists", "system": "billing",
  "query": {"type": "invoice",
            "where": {"customer_id": {"$ref": "customer.id"},
                      "status": "void"}}}}
```

Now the condition also asserts *no voided invoice exists* for that
customer, catching the "agent voided and recreated" failure mode
that presence checks never see.

### Common failure modes, and the fix

| Fragile pattern | Why it fails | Robust pattern |
| --- | --- | --- |
| Reading `steps` / tool-returned fields | Claimed data can never yield `met` | Query the system of record (`exists`, `count`, `snapshot_changed`) |
| Unscoped queries (`{"type": "invoice"}` with no `where`) | Counts/verifies unrelated records | Scope every query through `$ref` to `input.*` or a binding |
| Presence without cardinality | Duplicates from retries pass silently | Add `count` with `equals` on the same scoped query |
| Asserting mutable fields (`balance`, `status` that legitimately changes) | Fails for reasons unrelated to the task | Assert stable identity and relations (`var_equals`, ids, emails) |
| Checking only what should exist | Misses forbidden side-effects | Add `not` + `exists`/`count` for the absence guarantees |
| Treating `inconclusive` as failure or pass | Hides real uncertainty | Design for it: `inconclusive` means "couldn't determine". Recover or retry, don't ship around it |
| One giant `all` with unrelated checks | One flaky source fails everything | Group by concern; use `any` only when alternatives are truly equivalent |

### Reading the verdict evidence

Every verification records *what was observed*, hashed, never the
content, per node. When a verdict surprises you, read the evidence
summary: it shows which system was queried, with what consistency,
and when. `inconclusive` with `reason: "consistency"` means the source
answered but not strongly enough. That is a signal to widen
`within_window` (provisional compliance while the system settles) or
to retry later, not to loosen the condition.

`snapshot_changed` covers the "the world must have moved" case:
it compares the query result against the snapshot taken when the
task started, so "agent did something" becomes "state actually
differs from before".

### Verification quality signals

Five mechanisms keep the verdict honest about its own blind spots.

**Untouched scope (state diff).** Conditions only cover what you
thought to enumerate. The task-level `untouched` field declares
queries that must NOT change during execution:

```python
with vex.task(agent="bot", objective="o", condition=COND,
              input={...},
              untouched=[{"system": "crm",
                          "query": {"type": "customer",
                                    "where": {"email": "other@x.com"}},
                          "ignore": ["last_seen"]}]) as t:
    ...
```

At creation each entry is snapshotted like `snapshot`; at
verification the verifier re-reads it and diffs against the
baseline. Any change fails the verdict as an undeclared side
effect, even when every written condition passes. Entries without
a strong-consistency baseline come back `inconclusive`, not
`not_met`. Use it for sibling records, shared counters and any
state the task has no business touching.

**Upstream failures (`step_ok`).** Conditions that only check
existence and counts pass on garbage input: a fetch that returned
403, a wrapper that produced empty text, a model that invented
values. `step_ok` binds a downstream check to the recorded result
of an upstream plan step:

```json
{"op": "step_ok", "step": "fetch_pdf"}
```

`met` means only "the step did not report failure"; pair it with
independent conditions for proof the work happened. A reported
failure always yields `not_met`. In `run_plan` executions the
`steps` binding is populated automatically; in ad-hoc verifies,
pass `bindings={"steps": {...}}`.

**Verify-read delta.** Every `VERIFIER_VERDICT` event records
`verify_read_delta_s` (time between the last state-changing event
and the verdict) and `last_action_ts`; each evidence entry carries
its own `read_delta_s`. Large deltas flag verdicts resting on
stale reads: replica lag, delayed observers, a slow adapter. When
a verdict surprises you, check these before doubting the
condition.

**False-negative metric.** `/metrics` reports
`false_negatives_detected` next to `false_successes_detected`: an
execution where a tool reported failure but the verdict still
came back `met`. That is the duplicate-work signal (retries and
double writes), counted separately because it costs operations,
not silent bad state.

**Condition-mutation testing.** `condition_mutations`,
`mutation_report` and `recorded_router` (all in
`vexinter.core.conditions`) let you measure how much of a verdict
depends on each clause without live systems: drop one clause at a
time, replay recorded observations, count flips. On a corpus of
known-bad runs, mutations that never flip mark clauses that carry
no weight; run it before trusting a condition in production.

### Handling inconclusive verdicts

`inconclusive` is not a failure and not a pass: the verifier could
not determine the outcome. Match the reason to the prescribed action
below; "just retry" and "give up after N" are both wrong defaults.

| Verdict reason / symptom | Root cause | Prescribed action |
| --- | --- | --- |
| `reason: "consistency"` | The source answered but not strongly enough: lagging replica, eventual consistency | No agent action needed: the service schedules re-verification automatically. For sources that settle on their own, wrap the leaf in `within_window` |
| `reason: "not_independent"` | The condition reads `steps` or tool/agent-reported fields | Design bug, not runtime: rewrite the leaf to query the system of record (`exists`, `count`, `snapshot_changed`) |
| Unbound `$ref` | A reference resolves to nothing: no `input.*` and no earlier `as:` binding | Fix the tree: scope the `$ref`, or add the binding leaf (`exists`/`count` with `as`) before the node that uses it |
| The operation itself must be retried (tool timeout, source unreachable) | Transient infrastructure failure | Bounded exponential backoff, **same idempotency key**, hard cap (code below), then escalate |
| Backoff exhausted, or identical inconclusive responses piling up | `no_progress_window` / `loop_threshold` are about to abort the execution | Stop. Escalate to the human queue with the evidence attached; never widen `within_window` or delete the failing clause to force a pass |

**What the platform already does: do not rebuild it.**

- The service schedules a follow-up re-verification automatically
  whenever a verdict is `inconclusive` or `followup_required`
  (`followup_delay_s`, 30 s by default). Retry spacing grows
  geometrically rather than repeating a fixed interval: under
  monotonic read lag extra reads add no information.
- The re-verification deadline is the **bound the sources promise**,
  not a measured distribution. Each adapter may declare
  `staleness_bound_s`: the read-after-write bound its `eventual`
  observations guarantee. The verifier stamps `confirm_deadline` on
  the verdict (`last_action + max promised bound`); once it passes
  without a `met` verdict the scheduler escalates to the recovery
  engine instead of polling forever. Adapters that declare no bound
  keep the attempt cap (3 tries). The observed lag is still recorded
  (`verify_read_delta_s`, per-read `read_delta_s`) and compared against
  the promise: `bound_exceeded` on the verdict and the
  `verify_bound_violations` / `followup_deadline_giveups` metrics in
  `/metrics` flag adapters whose declared bound does not hold.
  Per-adapter honesty is broken out too:
  `bound_exceeded_by_system`, `bound_verdict_rate_by_system` and
  `bound_redeclare_review` attribute violations to the system whose
  `eventual` reads participated in exceeded verdicts. When a system's
  exceeded-verdict count reaches `VEXINTER_BOUND_REDECLARE_MIN_EXCEEDED`
  (3 by default) it lands in `bound_redeclare_review` and the
  `VexinterBoundRedeclareReview` alert fires: the declared bound no
  longer holds in production and must be re-declared honestly (or the
  adapter fixed). Vexinter never widens a bound on its own.

  Re-declaration is an explicit, logged operator act:
  `POST /v1/admin/bounds/{system}` with `{"staleness_bound_s": <seconds|null>}`
  mutates the adapter's declared promise and appends a
  `BOUND_REDECLARED` event (`old_bound_s`/`new_bound_s`, stream
  `"bounds"`). The event is the durable record: on boot the runtime
  replays the latest declaration per system, so a restart cannot
  silently revert it, and the review metrics count only verdicts newer
  than the last re-declaration — old violations remain as evidence but
  stop grading the new promise. `GET /v1/admin/bounds` lists the
  current declared bound per system.
- `within_window` converts *known-lagging* sources into provisional
  `met` verdicts with a scheduled re-check, the right tool when the
  system settles on its own.
- The recovery engine re-verifies before acting and applies the
  operation-class policy: `READ` retries/re-verifies up to 2 times,
  `IDEMPOTENT_WRITE` up to 1 plus possible human approval,
  `REVERSIBLE_WRITE` adds compensation, and
  `EFFECTFUL_IRREVERSIBLE` never auto-retries. Exhausted or unsafe
  cases escalate to the human decision queue, which re-verifies
  state before executing anything.

**Operation classes are fail-closed.** The class that governs
recovery is the *effective* one: a floor derived from observable
shape (`method`, `supports_idempotency`, `compensation`,
`effect_probe`, `once_per_execution`) that a declared
`operation_class` can only escalate above, never lower. A tool with
no shape hints and no declaration is treated as
`EFFECTFUL_IRREVERSIBLE`, so declare the class (or the shape) on
every `ToolSpec` you register.

**Verdicts carry a suggested action.** `verdict.action` is a closed
enum (`reverify`, `retry`, `compensate`, `human`) derived from the
failure reasons in the verdict tree, so consumers branch on one
field instead of unpacking node reasons. Reasons the mapping does
not know are preserved raw in `verdict.unmodeled_reason` and counted
in `/metrics` (`unmodeled_reason_count`): a sustained nonzero count
means the mapping needs a new entry. `verdict.action_schema`
versions the enum so stored verdicts stay interpretable.

**Approval-fatigue telemetry.** `/v1/admin/summary` includes an
`approval_fatigue` block aggregated per tool from the event log:
cases requested/decided/pending, decisions by action, approval rate
(share of decisions that authorized an execution), median
time-to-decide, pending backlog age and which operators decided.
Pending cases are right-censored: they show up in
`oldest_pending_s`, never in the median. `eligible_approvers` is the
size of the operator pool that could have decided (non-expired
tokens; `null` in dev mode where there is no registry). Use it as a
lint input, never a verdict: the approval rate only means something
when someone else could have said no — with a pool of one,
self-approval is structural, not behavioral, and the median latency
is the only honest signal.

**Bounded backoff when you must re-issue work.** When
`inconclusive` means the *operation itself* must be retried (a tool
call timed out, the source was briefly unreachable), retry with
exponential backoff and a hard cap, and always reuse the **same
idempotency key**:

```python
import time

def call_with_backoff(make_call, max_attempts=4):
    """Re-issues an operation while outcomes stay inconclusive.

    Delays: attempt 2 waits 1s, attempt 3 waits 2s, attempt 4 waits
    4s: delay = 2**(attempt-1) seconds, capped by max_attempts.
    """
    for attempt in range(1, max_attempts + 1):
        result = make_call()          # always passes the same
                                      # idempotency_key
        if result is not None:        # definitive outcome
            return result
        if attempt < max_attempts:
            time.sleep(2 ** (attempt - 1))
    raise RuntimeError("still inconclusive: escalate, do not loosen")
```

Idempotency interaction: the key deduplicates *task creation* and
adapter-level retries. Reusing it across backoff attempts means a
retried call returns the same logical operation instead of creating
parallel work; minting a fresh key per attempt defeats
deduplication and turns one intended write into several distinct
ones, exactly the duplicate-effect failure that verification
exists to catch. The recovery engine follows the same rule: its
automatic retries reuse the original invocation's key, and for
non-idempotent writes it only retries after an independent read
proves no effect occurred.

**Escalate, don't loosen.** If the backoff budget exhausts, stop:
the run moves to recovery and human review with the evidence
attached. Widening `within_window` indefinitely or deleting the
failing clause converts uncertainty into a false pass: a `not_met`
you caused is recoverable, a `met` you manufactured is not.

**Guardrail interaction: read before writing retry loops.** Backoff
exists partly because the budget guardrails will stop you otherwise.
Repeated calls that return the same outcome produce no new outcome,
and `no_progress_window` (default 8 calls) or `loop_threshold`
(default 3 identical consecutive calls) aborts the execution with
`EXECUTION_LIMIT`. Identical inconclusive responses are the textbook
no-progress pattern. Two consequences:

- Space retries far enough apart that each attempt is a deliberate
  decision, not a hot loop, and keep total attempts inside
  `max_steps` and `deadline_s`.
- Prefer the platform's scheduled follow-up over agent-side polling:
  service-side re-verification does not burn the agent's tool-call
  budget the way a retry loop does.

### Ship checklist

Before deploying a condition to production:

- [ ] No assertion reads `steps` or any tool/agent-reported field
      (except deliberate `step_ok` gates on upstream failures)
- [ ] Every `system` query is scoped to this task's entities
- [ ] Sibling/shared state the task must not touch is declared in
      `untouched`
- [ ] Cardinality is asserted wherever duplicates are possible
- [ ] Relations between records use `var_equals`, not just presence
- [ ] Absence guarantees are expressed with `not`
- [ ] No assertions on fields the task doesn't own and that change
      for unrelated reasons
- [ ] You have read a real `not_met` verdict's evidence and it points
      at the right node

---

## Condition templates (operator-approved DSL)

By default an agent submits its own `condition` when it creates a task.
That is fine when your orchestrator writes the condition, but if you hand
`POST /v1/tasks` (or the SDK) to an autonomous agent it can declare a
trivial condition and pass its own verification. **Condition templates**
close that gap: the operator registers the verification DSL once, and a
constrained agent can only reference a template, never author free-form
JSON.

A template is a normal condition that may read runtime values through
`$ref` into the task's `input`. The operator owns the structure (which
systems are queried, which fields are asserted); the agent only supplies
the `input` values the template dereferences.

### Register a template

Admin token required. Templates are event-sourced, so they survive
restarts and stay in the audit trail.

```bash
curl -X POST http://localhost:8000/v1/admin/condition-templates \
     -H "Authorization: Bearer $VEXINTER_ADMIN_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{
       "template_id": "invoice-paid",
       "description": "customer has a paid invoice for this email",
       "condition": {"op": "count", "system": "billing",
         "query": {"type": "invoice",
                   "where": {"email": {"$ref": "input.email"},
                             "status": "paid"}},
         "equals": 1},
       "input_schema": {"type": "object",
         "properties": {"email": {"type": "string"}},
         "required": ["email"],
         "additionalProperties": false}
     }'
```

`input_schema` is an optional JSON Schema for the task's `input`:
when declared, task creation validates the agent-supplied values
against it, so the agent can only fill declared parameters (no extra
keys, no missing required ones, no wrong types). It persists with the
template like the condition itself.

`GET /v1/admin/condition-templates` lists them,
`GET /v1/admin/condition-templates/{id}` fetches one, and
`DELETE /v1/admin/condition-templates/{id}` removes it. Locally,
`vex.condition_templates.register(id, condition, description=...)` does
the same against the embedded runtime.

Registration is warn-only on strength: the entry carries a
`warnings` list from `lint_condition` (in `vexinter.core.conditions`,
also usable from CI). Today it flags **existence-only** conditions —
trees whose leaves are all `exists`, which prove a record is present
but not its content; a `not` node counts as a content assertion.
Review warnings before trusting a template: syntax validation says
the DSL is well-formed, the lint says whether it asserts anything.

For deeper review, `mutation_lint(condition, corpus, operation_class)`
(in `vexinter.core.conditions`) scores each clause against a corpus of
recorded runs — the same `recorded_router`/`snapshot_key` format used
for offline verification. Each corpus entry replays one run's
observations and may carry a `fault_class`; runs labeled known-bad
should produce `not_met`, and a `met` verdict on one is a silent pass.
The report marks every clause `load-bearing` (removing it flips a
known-bad run to `met`), `redundant` (removal never changes any
outcome on this corpus), or `partial`, and lists coverage holes: fault
classes with enough silent passes to warn. Two bars keep it honest:
below `show_min` runs the status is `insufficient_evidence` (corpus
size always reported), and the warn threshold scales with operation
class — one silent pass warns on `effectful_irreversible`, five are
required on `read`. Wire it into CI over your benchmark corpus to catch
a template that passes its own tests but misses a fault class.

For CI there is a ready-made command that runs the same report over a
corpus directory and a templates manifest, exiting non-zero on
coverage holes:

```bash
vexinter conditions lint \
    --corpus bench-results/condition-corpus/ \
    --templates conditions/templates.json \
    --operation-class effectful_irreversible
```

`--corpus` accepts `.jsonl` (one recorded run per line) or `.json`
files/dirs; each run carries `observations` keyed by
`snapshot_key(system, query)`, an optional `fault_class` marking
known-bad runs, and optional `input`/`steps` eval context.
`--templates` accepts a manifest (`{"templates": [...]}`,
`{"id": spec}` or a list of `{"template_id", "condition",
"operation_class"?}`) or a directory of `.json` files. `--format json`
emits the raw reports; `--no-fail` prints them without failing the
build; `insufficient_evidence` never fails (it means the corpus is too
small to judge).

### Template lifecycle and governance

Templates carry a lifecycle `status` plus authorship metadata, all
persisted in the event log:

- `approved` (the default): usable by tasks immediately.
- `draft`: registered but **not resolvable** — task creation referencing
  it fails until an operator approves it.

```bash
# register a draft for review
curl -X POST http://localhost:8000/v1/admin/condition-templates \
     -H "X-Vex-Admin: $VEXINTER_ADMIN_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"template_id": "invoice-paid-v2",
          "condition": {...}, "status": "draft"}'

# approve it (records approved_by)
curl -X POST http://localhost:8000/v1/admin/condition-templates/invoice-paid-v2/status \
     -H "X-Vex-Admin: $VEXINTER_ADMIN_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"status": "approved"}'
```

Every registration and status change records the acting operator
(`created_by`, `updated_by`, `approved_by`, timestamps), so the audit
trail shows who authored, last touched and approved each condition.
`GET /v1/admin/condition-templates` exposes all of it.

Quality gates on top of warn-only lint:

- `strict: true` on registration (or the deployment flag
  `VEXINTER_CONDITION_LINT_STRICT=1`) rejects conditions that produce
  lint warnings instead of only reporting them.
- Per-agent `require_approved_templates: true` at enrollment rejects
  draft templates for that agent even when the deployment allows drafts
  globally (`VEXINTER_ALLOW_DRAFT_TEMPLATES=1`, a dev escape hatch that
  is off by default).
- Per-tenant policy via
  `PUT /v1/admin/tenants/{id}/condition-policy` with
  `condition_templates_only`, `require_approved_templates` and
  `allowed_condition_templates`. Tenant rules only **tighten** what
  agents already require (the effective policy is the agent's OR the
  tenant's; whitelists intersect), so a tenant can force stricter
  verification but never loosen it. `GET` on the same path reads the
  current policy.

And the verdict-side enforcement for sensitive work: when
`VEXINTER_SENSITIVE_OPS_REQUIRE_APPROVED=1`, any task that invoked a
sensitive operation class must have been created against an **approved**
template — free-form conditions and draft templates yield an
`inconclusive` verdict with reason `unapproved_condition` and a `human`
recovery action. The sensitive classes default to
`effectful_irreversible` and are configurable via
`VEXINTER_SENSITIVE_OP_CLASSES` (comma-separated `OperationClass`
values). Provenance (`condition_source`, `condition_template_id`,
`condition_template_status`) is snapshotted on the `TASK_CREATED` event,
so approving a template later does not retroactively bless runs created
while it was a draft.

### Constrain an agent at enrollment

Two enrollment flags control how an agent may satisfy a task:

- `condition_templates_only: true`: the agent **must** create every task
  with `condition_template`; a free-form `condition` is rejected with
  `403`.
- `allowed_condition_templates: ["invoice-paid", ...]`: an optional
  allow-list. When set (even without `condition_templates_only`), the
  agent must use a template **and** it must be one of the listed ids;
  free-form conditions are rejected too.
- `require_approved_templates: true`: the agent may only reference
  templates whose status is `approved`; drafts are rejected for it even
  under `VEXINTER_ALLOW_DRAFT_TEMPLATES`.
- `can_delegate: false`: the agent may not create sub-tasks at all.
- `delegate_allowlist: ["agent-b", ...]`: when set, the agent may only
  delegate to the listed agent ids. Both are enforced on
  `POST /v1/tasks/{id}/subtasks` (see delegation governance below).

```bash
curl -X POST http://localhost:8000/v1/identity/agents \
     -H "Authorization: Bearer $VEXINTER_ADMIN_TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"agent_id": "bot-1",
          "condition_templates_only": true,
          "allowed_condition_templates": ["invoice-paid"]}'
```

### Create a task against a template

The agent passes `condition_template` instead of `condition`, plus the
`input` values the template reads. Exactly one of the two must be set.

```python
with vex.task(agent="bot-1", objective="mark invoice paid",
              condition_template="invoice-paid",
              input={"email": "ana@example.com"}) as t:
    t.tools.billing.mark_paid(invoice_id)
```

The resolved DSL is stored on the task and echoed in the `TASK_CREATED`
event payload (`condition` holds the concrete condition,
`condition_template` the template id), so the audit trail records both
what was asserted and which operator template produced it.

### Scope and limits

- Templates bind **who may author a condition**, not whether the
  condition is *good*. A weak template still yields weak evidence. Pick
  templates with the same rigor as the [ship
  checklist](#ship-checklist) above.
- The policy applies at task creation (HTTP `POST /v1/tasks` and the
  local/remote SDK `Task`). **Delegation is governed too**: when an
  agent delegates a sub-task (`POST /v1/tasks/{id}/subtasks`), the
  parent's *effective* condition policy (its own flags + tenant +
  whatever its ancestors imposed) is resolved into an
  `inherited_policy` that the child's condition must satisfy — a
  sub-task can tighten restrictions, never loosen them. The check runs
  twice: once when the sub-task is declared, and again when the
  delegatee materializes it into a task via `POST /v1/tasks` with
  `subtask_id` (only the delegatee agent may do that). Both the
  `SUB_TASK_CREATED` and `TASK_CREATED` events record the resolved
  condition provenance, the inherited policy and the full
  `delegation_chain` (every ancestor hop: ref, kind, agent, objective).
- **Who may delegate** is itself policy: enroll with
  `can_delegate=false` to forbid an agent from creating sub-tasks, or
  `delegate_allowlist=["agent-b", ...]` to restrict which agents it may
  delegate to. Unenrolled agents are unrestricted (dev posture).
- "Compatible with the original objective" is enforced structurally,
  not semantically: the sub-task must satisfy the ancestors' template
  whitelist/approval rules, and its objective is recorded in the chain.
  There is no proof that a free-form objective is a faithful
  decomposition of the parent's — treat delegation as a trust boundary
  and prefer approved templates for sensitive work.

#### What monotonicity guarantees — and what it does not

The inherited policy is a partial order over three dimensions, checked
by `ConditionTemplateService.policy_tightens` and exercised by a
randomized property test over parent/child policy pairs and multi-level
chains:

| Dimension | May change | May never change |
| --- | --- | --- |
| `condition_templates_only` | `false → true` | `true → false` |
| `require_approved_templates` | `false → true` | `true → false` |
| `allowed_condition_templates` | shrink (subset), or appear where the parent had none | widen, or disappear where the parent had one (`None` = unrestricted is the loosest element; whitelists intersect across every source) |

A child policy is computed as the monotone merge of the child's own
enrollment flags, its tenant policy and the inherited ancestor policy,
so the effective policy at depth N is always at least as tight as the
root's — transitively, for chains of any depth.

**Not compared** (honest limits of the guarantee):

- **Condition content and quality.** Two approved templates can differ
  wildly in rigor; monotonicity does not diff one condition against
  another. Template quality is a separate concern covered by lint,
  strict registration and mutation testing (see above).
- **Free-form conditions.** When free-form is permitted, the child's
  condition text is not compared to the parent's — only the *permission*
  to author one is inherited.
- **Objective semantics.** Whether the sub-task's objective faithfully
  decomposes the parent's is not decided; the `delegation_chain`
  records every hop for audit instead.
- **Non-condition policies.** Tool allowlists, recipients and budgets
  are per-agent enrollment concerns and are not intersected with the
  parent's (a sub-task inherits the parent's *budget*, but the
  delegatee agent's own `allowed_tools` governs what it may invoke).
- Unenrolled/dev callers (`agent` unknown to the identity service) are
  treated as unrestricted, matching the rest of the fail-open dev mode.
- **Deployment-wide enforcement**: set
  `VEXINTER_CONDITIONS_TEMPLATES_ONLY=1` to reject free-form
  `condition` on every task creation, enrolled or not. Tasks must then
  reference a registered template; with no templates registered the
  service accepts no tasks (fail-closed, register templates first).
  Local `vex.task(condition=...)` is covered by the same flag.

---

## Guardrails and plan limits

### Plan feature gates

Plans differentiate on features, not on how much work may run. What
differs between plans is enforced per operation:

| Feature | Community | Professional | Business |
| --- | --- | --- | --- |
| Registered agents | 3 | Unlimited | Unlimited |
| MCP connectors | 1 | 5 | Unlimited |
| Persistent keyring (`VEXINTER_KEYRING_DIR`) | Startup error | FileKeyRing | FileKeyRing |
| GDPR erasure endpoints | 403 | Enabled | Enabled |
| Per-task token ceiling | `VEXINTER_COMMUNITY_MAX_TOKENS` (50,000) | Plan default + custom budgets | Plan default + custom budgets |
| Concurrent instances | No cap | `max_instances` in license (5) | Unlimited |

- **Agents** are capped at enrollment (`POST /v1/identity/agents`
  returns 403 past the cap). Agents bound to a tenant do not count:
  they are governed by the operator-configured per-tenant limits
  instead (see "Tenant binding" under Authentication).
- **MCP connectors** are counted at startup: the number of
  `MCPAdapter` instances in `VEXINTER_ADAPTERS` must not exceed the
  plan cap, an over-cap configuration fails fast with a clear error.
- **Keyring**: `VEXINTER_KEYRING_DIR` requires a plan with persistent
  keyrings. On Community the service refuses to start rather than
  silently fall back to volatile in-memory keys (lost on restart =
  crypto-shredded store); `VEXINTER_ALLOW_VOLATILE_KEYS=1` accepts
  the downgrade explicitly for development. Paid plans get the
  persistent `FileKeyRing` (`vexinter_pro.privacy.FileKeyRing`, part
  of the `vexinter-pro` package).
- **GDPR endpoints** (`/v1/privacy/erase`, `/v1/gdpr/*`) return 403 on
  Community. On paid plans they additionally require
  `VEXINTER_GDPR_INDEX_PATH`: without it the person-index keys would
  be per-process and unrecoverable after a restart, so the endpoints
  are disabled (403) rather than serve non-durable state.
  `VEXINTER_ALLOW_VOLATILE_GDPR_INDEX=1` re-enables them explicitly.
- **Compliance posture**: `GET /v1/compliance/posture` (admin token)
  reports the effective deployment posture: store backend, keyring
  persistence, GDPR index durability, plan and which guardrails are
  shared vs per-process. Check it before audits or when scaling out.
- Gates resolve from the verified license document on each operation,
  so an upgrade takes effect within the license cache TTL (24 h), no
  restart required. The MCP connector count is the exception: it is
  static config validated at boot.

#### Preserving state on self-hosted deployments

The durable-store requirement is unchanged. The default in-memory
event store resets **everything**, executions, memory and the audit
log, on every restart. Any deployment that must keep history must run
on PostgreSQL (`VEXINTER_PG_DSN`).

Common ways teams accidentally reset state:

- **Ephemeral databases in CI/CD.** Pipelines that recreate the
  Postgres container (or the whole compose stack) on every deploy
  destroy executions, memory and counters along with everything else.
- **Stateless pods.** On Kubernetes, running Postgres inside the app
  pod (or on an `emptyDir` volume) means every pod reschedule or
  rolling update wipes the data.
- **Restores and migrations.** Rebuilding the database from an old
  backup rolls state back to whatever it was at backup time.

Recommended architecture for production self-hosted installs:

- **Dedicated persistent volume for the database.** Postgres data
  gets its own volume, separate from application containers, so
  application redeploys never touch it.
- **Kubernetes:** run Postgres as a `StatefulSet` (or a managed
  instance) with a `PersistentVolumeClaim` using a `Retain` reclaim
  policy. Never mount the database on the same PVC/lifecycle as the
  Vexinter pods. Pod churn must not be able to destroy the volume.
  Exclude the database workload from the ephemeral CI pipeline.
- **The license is the enforcement layer.**
  Feature gates resolve from the signed license document, not from
  the database, so wiping local state cannot unlock a paid plan.

### Idempotency

`POST /v1/tasks` accepts `idempotency_key`. Retrying after a network
cut returns the **same task** with `deduplicated: true` and does not
create a duplicate. Reusing a key with a different payload returns
`409`. Keys are deduplicated through the event store: on PostgreSQL
they survive restarts; on the default in-memory store they do not
(see "Preserving state on self-hosted deployments").

Scope note: idempotency deduplicates *task creation* and adapter-level
retries. It does not prevent an agent from issuing two distinct write
calls, verification detects the duplicate effect (e.g. oracle record
count > 1), fails the condition and escalates; nothing is silently
merged or dropped. That detection is measured, not theoretical: in
the benchmark's adversarial configurations Vexinter escalated every
duplicate-effect run through the oracle count and never reported one
as success
([§4.5](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#45-local-4b-models-llamacpp-server),
[§4.6](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#46-abliterated-model-under-adversarial-directive-qwen35-4b)).

### Budgets

Each task accepts an optional `budget`:

```json
{
  "max_tokens": 50000,
  "max_usd": 0.50,
  "max_steps": 40,
  "deadline_s": 600,
  "loop_threshold": 3,
  "cycle_threshold": 3,
  "no_progress_window": 8
}
```

- `max_tokens` is the **reliable** ceiling, `max_usd` depends on the
  client-supplied `model_pricing` table and is only as accurate as that
  table.
- Community tasks are hard-capped at `VEXINTER_COMMUNITY_MAX_TOKENS`
  (default 50,000) regardless of what the client asks for.
- Creating a task without a budget logs a warning; explicit budgets are
  recommended for production.

### Execution guardrails

The budget tracker enforces, per execution (invoke and MCP paths):

| Guardrail | Default | Env override |
| --- | --- | --- |
| Max tool calls per execution | 100 | `VEXINTER_MAX_STEPS` or `budget.max_steps` |
| Wall-clock deadline | 1800 s | `VEXINTER_TASK_DEADLINE_S` or `budget.deadline_s` |
| Identical consecutive calls | 3 | `VEXINTER_LOOP_THRESHOLD` or `budget.loop_threshold` |
| Repeating cycles (period 2–8) | 3 repetitions | `VEXINTER_CYCLE_THRESHOLD` or `budget.cycle_threshold` |
| No-progress window | 8 calls | `VEXINTER_NO_PROGRESS_WINDOW` or `budget.no_progress_window` |

A "no-progress" violation means a sliding window of N calls produced
**no new outcome** (tool + args + result). Repeated calls that return
different data, legitimate polling, count as progress.

Guardrail state is durable: each call appends a compact `budget.track`
event (hashes and counters only, never raw arguments), and every worker
replays peers' deltas before enforcing, so limits hold when an
execution's calls spread across API replicas on a shared event store.

Violations abort the execution with an `EXECUTION_LIMIT_EXCEEDED`
audit event and the API answers 429; the task can then be recovered
or completed manually.

Every ceiling stop — `max_steps`, `deadline`, or token/USD budget —
records the same event type with a structured payload, so the stop
reason is data, not an error string:

- `kind`: `max_steps`, `deadline` or `budget`.
- Hard limits carry `steps`, `max_steps`, `elapsed_s`, `deadline_s`.
- Budget stops carry `spent_tokens`, `max_tokens`, `spent_usd`,
  `max_usd` (the `cost.event` ledger entry is written too).

`GET /v1/tasks/{id}/delegation/aggregate` surfaces the latest stop
per sub-task under `ceiling_stops`, so a parent agent can tell "the
child ran out of inherited budget" from "the child crashed" instead
of parsing error strings — and should not retry a ceiling stop with
a fresh budget. A run stopped early has earned no success: partial
work stays `inconclusive`/`not_met` until the condition itself says
otherwise.

The governance path itself is cheap: a median of 3.0 ms per task
lifecycle without failures and 6.9 ms when the verify → recover →
retry path runs, p99 ≤ 11.7 ms (embedded store; PostgreSQL adds
per-append latency). Agent model time dominates by orders of
magnitude
([BENCHMARK.md §7](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#7-cost-and-overhead)).

---

## SDKs

### Python: sync and async

```python
from vexinter.remote import RemoteRuntime, RemoteTask

with RemoteRuntime("http://localhost:8000", credentials=creds) as rt:
    with RemoteTask(rt, agent="bot-1", objective="...",
                    condition={...},
                    idempotency_key="order-12345",
                    budget={"max_tokens": 50000}) as t:
        t.tools.crm.create_customer({...})
        print(t.verify().status)
```

`AsyncRemoteTask`/`AsyncRemoteRuntime` mirror the same API with
`await`. Both accept `idempotency_key` and `budget` (a `Budget`
instance or a dict with the fields above).

### TypeScript

```bash
npm install @vexinter-ai/sdk
```

```ts
import { AsyncRemoteRuntime, createAgentKeyMaterial } from '@vexinter-ai/sdk'

// Admin plane: enroll agent, spawn instance, issue credential
const adm = new AsyncRemoteRuntime({
  endpoint: 'http://localhost:8000',
  adminToken: process.env.VEXINTER_ADMIN_TOKEN!,
})
await adm.enrollAgent('bot-ts', { allowedTools: ['crm.create_customer'] })
const inst = await adm.spawnInstance('bot-ts')
const creds = await adm.issueCredential(inst.instance_id, createAgentKeyMaterial())

// Data plane
const rt = new AsyncRemoteRuntime({ endpoint: 'http://localhost:8000', credentials: creds })
const task = await rt.task({
  agent: 'bot-ts', objective: 'Create customer', condition: {...},
  idempotencyKey: 'order-12345',
  budget: { max_tokens: 50000 },
}).enter()
console.log((await task.verify()).status)
```

The wire envelopes are identical in both SDKs, interoperability is
tested in both directions.

---

## HTTP API overview

Base URL: your deployment URL, `http://localhost:8000` for the
`docker compose` quickstart above, or your own domain in production.
Interactive reference: `GET /openapi.json`.

**Errors and rate limits:** errors return an HTTP status with a JSON
body (`{"detail": "..."}`). Status codes in use: `400` malformed
request, `401` missing/invalid credential or signature, `403`
forbidden (admin required, suspended tenant, license instance cap,
monthly plan quota),
`404` unknown resource, `409` idempotency-key payload conflict,
`422` validation failure, `429` rate limit or tenant quota exhaustion.

`429` covers two cases: per-client rate limiting
(`VEXINTER_RATE_LIMIT_RPS`, default 100; `VEXINTER_RATE_LIMIT_BURST`,
default 20. The response includes `retry_after` seconds) and the
operator-configured per-tenant daily execution limit
(`max_executions_per_day` in the tenant's tier quotas, enforced only
for agents bound to a tenant). Long result sets are
paginated where the endpoint supports it. Check `/openapi.json` for
each operation's parameters.

The per-client limiter picks its backend automatically: Redis when
`VEXINTER_REDIS_URL` is set, the event store when the deployment is
Postgres-backed (allowed requests are counted in fixed windows and
flushed as batched `rate.track` events, so the cap holds across
replicas without Redis), in-memory otherwise.
`VEXINTER_RATE_LIMIT_BACKEND` (`auto`/`redis`/`store`/`memory`)
overrides the selection.

Every accepted task is also metered under a subscriber bucket:
tenant-bound agents count against their `tenant_id` with the plan
mapped from the tenant tier; everyone else counts against the
credential's email, or `VEXINTER_DEFAULT_SUBSCRIBER_EMAIL` /
`community@vexinter.com` as fallback. Task volume is unlimited on
every plan: usage is counted and reported (and warned at 80/90/100%
of any configured limit), and the hard-block path exists for plans
that define a `monthly_task_limit`, but no current tier sets one.

### Authentication

Three credential types, used in different planes:

- **Admin token** (`X-Vex-Admin` header or `vex_spa` HttpOnly cookie
  after `POST /v1/auth/login`): operator console, admin endpoints,
  `/metrics`. This token grants full control of the deployment: keep it
  server-side only, rotate it on a schedule, and never ship it in
  client-side code. The TypeScript `adminToken` option is for trusted
  backend scripts, not browser bundles. Off localhost it must only travel over
  TLS.
- **Agent credential**: data plane, task creation, tool invocation,
  verification. Credentials are issued per agent instance and carry
  the agent's allowed-tool policy. There is no bearer token: every
  request is signed with the agent's signing keys via the
  `X-Vex-Credential`, `X-Vex-Timestamp`, `X-Vex-Sequence` and
  `X-Vex-Signature` headers; the SDKs do this automatically.
  `X-Vex-Signature` carries the Ed25519 signature for backward
  compatibility, and `X-Vex-Signatures` carries a JSON map with one
  signature per algorithm the credential advertises (Ed25519 +
  ML-DSA-65 for hybrid credentials); the server verifies all of them.
- **Tenant binding**: agents can be bound to a tenant, in which case
  they authenticate with the same signed credential and inherit the
  operator-configured tenant limits (daily execution quota, agent
  caps) and suspension status.

### Core endpoints

| Method & path | Purpose |
| --- | --- |
| `POST /v1/tasks` | Create a task (`idempotency_key`, `budget`, `condition`, `input`, `snapshot`, `untouched`) |
| `GET /v1/tasks/{id}` | Task state and verdict |
| `POST /v1/tasks/{id}/invoke` | Invoke a declared tool inside the task |
| `POST /v1/tasks/{id}/verify` | Evaluate the condition → verdict |
| `POST /v1/tasks/{id}/complete` | Close the task |
| `POST /v1/tasks/{id}/recover` | Recover an aborted/failed task |
| `GET /v1/tasks/{id}/events` | Event stream for the task |
| `GET /v1/tasks/{id}/audit` | Audit-chain verification |
| `POST /v1/tasks/{id}/subtasks` | Delegate a bounded subtask |
| `GET /v1/tasks/{id}/subtasks` | List subtasks |
| `POST /v1/tasks/{id}/mcp/invoke` | Invoke an MCP-proxied tool |
| `POST /v1/tasks/{id}/delegation/{sequential,parallel}` | Multi-agent delegation |
| `GET /v1/tasks/{id}/delegation/aggregate` | Aggregated subtask results (incl. `ceiling_stops`) |
| `GET/POST /v1/tasks/{id}/messages` | Agent-to-agent signed messages |
| `POST /v1/cases/{id}/decide` | Human-in-the-loop decision |
| `GET /v1/tasks/{id}/hitl/pending` | Pending HITL cases |
| `POST /v1/privacy/erase` | GDPR erasure for an execution |
| `GET /v1/gdpr/erasure-requests` | Erasure request status (admin) |
| `GET /v1/memory`, `/v1/memory/search` | Cross-session memory |
| `GET /v1/events` | Global event query (admin) |
| `GET /metrics` | Prometheus metrics (admin or `VEXINTER_METRICS_TOKEN`) |
| `GET /health`, `/ready`, `/live` | Probes |

Admin plane (all under `X-Vex-Admin` or the SPA cookie):
`/v1/admin/summary`, `/v1/admin/tasks/{id}`, `/v1/admin/tenants*`
(CRUD, suspend/activate, members, agent binding), `/v1/admin/bounds*`
(staleness-bound re-declaration), `/v1/identity/*`
(agent enrollment, instances, credentials, rotation), `/v1/cases*`,
`/v1/chains/verify`, `/v1/metrics`.

**Prometheus series.** `/metrics` recomputes every series from the
event log on each scrape (no process-local counters). Beyond the
core counters it exports `vexinter_false_negatives_total`,
`vexinter_verify_bound_violations_total`,
`vexinter_followup_deadline_giveups_total`,
`vexinter_bound_exceeded_by_system{system}`,
`vexinter_bound_verdict_rate_by_system{system}` and
`vexinter_bound_redeclare_review{system}` (1 while a system's bound
violations require re-declaration),
`vexinter_verdict_unmodeled_reasons_total`,
`vexinter_verdict_actions{action}` and the HITL backlog gauges
`vexinter_hitl_pending_cases{tool}` /
`vexinter_hitl_oldest_pending_seconds{tool}`. A ready-to-import
Grafana dashboard and Prometheus alert rules live in `monitoring/`
(see `monitoring/README.md` for scrape auth and alert semantics).

---

## Pre-deploy checks: `vexinter doctor`

`vexinter doctor` validates the environment the service would see,
without booting it, using the same fail-closed rules `app.py`
enforces at startup. Run it before any self-hosted deploy:

```bash
pip install "vexinter[server]"
vexinter doctor            # add --offline to skip network checks
vexinter doctor -q         # only warnings and failures
```

The full list of checks lives in the Production & Responsibility tab
under "Pre-deploy checks". `vexinter server` is equivalent to
`uvicorn services.app:app` for convenience; `vexinter-server` remains
available as a standalone entry point.

---

## Configuration

Copy `.env.example` to `.env`. The essentials:

| Variable | Purpose |
| --- | --- |
| `VEXINTER_PG_DSN` | PostgreSQL event store DSN (required in production) |
| `VEXINTER_ADMIN_TOKEN` | Operator token for the admin plane |
| `VEXINTER_DEV_MODE` | `1` honors `VEXINTER_DEFAULT_PLAN`; unset in prod |
| `VEXINTER_DEFAULT_SUBSCRIBER_EMAIL` | Fallback subscriber identity for the usage bucket (metering + monthly plan quota) when the credential is not bound to a tenant |
| `VEXINTER_MAX_STEPS` | Default per-execution tool-call cap (100) |
| `VEXINTER_TASK_DEADLINE_S` | Default per-execution deadline (1800) |
| `VEXINTER_COMMUNITY_MAX_TOKENS` | Community per-task token ceiling (50000) |
| `VEXINTER_MAX_SUBTASK_DEPTH` | Subtask nesting limit (3) |
| `VEXINTER_MAX_SUBTASKS_PER_TASK` | Subtasks per task (32) |
| `VEXINTER_LICENSE_BASE_URL` | License document endpoint (Pro only) |
| `VEXINTER_LICENSE_ID` | Customer id (`lic_…`) the service fetches (Pro only) |
| `VEXINTER_LICENSE_TOKEN` | Secret license/download token (Pro only) |
| `VEXINTER_LICENSE_CACHE` | On-disk license cache path (Pro only) |
| `VEXINTER_LICENSE_DOC` | Path to an installed offline license document; when set, no endpoint/id/token is needed (Pro only, Business) |
| `VEXINTER_LICENSE_KEYRING` | Path to a signed trust-keyring document admitting additional vendor roots (Pro only) |
| `VEXINTER_LICENSE_TTL_S` | License cache TTL before revalidation (86400) |
| `VEXINTER_LICENSE_MAX_STALE_S` | Max staleness when the endpoint is down (604800) |
| `VEXINTER_DEFAULT_PLAN` | Plan override, honored only with `VEXINTER_DEV_MODE=1` |
| `VEXINTER_RATE_LIMIT_RPS` / `VEXINTER_RATE_LIMIT_BURST` | Per-client API rate limit (100 / 20) |
| `VEXINTER_RATE_LIMIT_BACKEND` | Rate-limit backend: `auto` (Redis → event store on Postgres → memory), `redis`, `store`, `memory` |
| `VEXINTER_NOTIFY_WEBHOOK_URL` | Outbound notifications webhook (Slack-compatible) |
| `VEXINTER_NOTIFY_EVENTS` | Comma-separated event types to notify (default: all noteworthy) |
| `VEXINTER_ANCHOR_ALGORITHM` | Checkpoint anchor signature algorithm (`Ed25519` default, `ML-DSA-65`, `SLH-DSA-SHA2-128s` via `vexinter[slh]`) |
| `VEXINTER_PQC_ONLY` | `1` enforces post-quantum-only request auth on plans with `pqc_only` (Professional/Business); fails closed otherwise |

`VEXINTER_LICENSE_PUBKEY`/`VEXINTER_LICENSE_PUBKEYS` are deprecated and
ignored, the verification root key is embedded in the package.

License variables are read by `vexinter-pro`; the Community core
ignores them. Values for `VEXINTER_LICENSE_*` arrive in the Pro
welcome email.

**Offline licenses (Business).** Air-gapped deployments never reach
the license endpoint: the vendor delivers the signed document as a
`.json` file and the operator installs it with
`vexinter license install <doc.json>` (or points
`VEXINTER_LICENSE_DOC` at the file directly). The document is
verified against the same vendor root key at startup and enforced
until `status` or `valid_until` expires it; see the compliance tab
for the revocation trade-off.

**Customer-managed keys (BYOK, Business).** Business customers that
must custody signing keys in their own KMS/HSM can hold a
customer-managed root between the vendor root and the document keys
(license doc format v3). Onboarding:

1. The customer generates an Ed25519 root keypair in their KMS and
   sends the **public** key to the vendor over a secure channel.
2. The vendor attests it (`/admin` → Roots, or
   `POST /admin/api/customer-roots/attest`) producing a signed
   `root` block carrying `customer_id`, `max_plan` and `not_after`.
3. The customer generates document keys and self-issues license
   documents with `vexinter license issue <request.json>`; the
   request carries only public material (`payload` + `root_block`),
   the private keys come from `VEXINTER_LICENSE_DOC_KEY` and
   `VEXINTER_LICENSE_ROOT_KEY` (base64 Ed25519 seeds) at issue time.
4. The document is installed like any offline license
   (`vexinter license install` or `VEXINTER_LICENSE_DOC`).

The vendor attestation caps the effective plan at `max_plan` and
expires at `not_after`; subscription events re-attest automatically,
cancellation lets the block expire. The customer never needs the
vendor's private keys and the vendor never sees the customer's.

**Vendor root rotation.** Vendor document-trust roots rotate without
a package release via a signed trust-keyring document
(`kind: "trust_keyring"`): the compiled-in root signs the list of
accepted roots, the instance loads it from `VEXINTER_LICENSE_KEYRING`,
and documents chaining to any listed root verify. An invalid or
expired keyring is ignored with a warning; the compiled root always
keeps working.

---

## Observability and audit

- `GET /metrics`, Prometheus exposition (admin auth).
- `GET /openapi.json`, full OpenAPI schema.
- Every state transition lands on a hash-chained event store;
  `GET /v1/tasks/{id}/audit` verifies the chain for a task.
- Guardrail violations and license state changes are audit events.

## Notifications

Set `VEXINTER_NOTIFY_WEBHOOK_URL` to receive outbound notifications for
noteworthy store events, executions completing, verifier verdicts,
policy/tool rejections, recovery decisions, human-approval requests,
privacy erasures, guardrail trips, etc.

The dispatcher POSTs a JSON body with both Slack-compatible `text` and
Discord-compatible `content` fields plus structured fields
(`event_type`, `summary`, `task_id`, `execution_id`, `agent_id`,
`data`), so Slack and Discord incoming-webhook URLs work as-is and
generic receivers can consume the structured payload.
Delivery is asynchronous and best-effort: a bounded queue feeds the
channels, full queues drop and count notifications, and channel
failures are logged, they never block or lose store events.

`VEXINTER_NOTIFY_EVENTS` optionally restricts which event types are
emitted (comma-separated `EventType` values, e.g.
`execution.completed,verifier.verdict,tool.rejected`).

**Slack**: create an app at api.slack.com → *Incoming Webhooks* →
*Activate Incoming Webhooks* → *Add New Webhook to Workspace* → pick a
channel → copy the `https://hooks.slack.com/services/...` URL.

**Discord**: server → *Channel Settings* → *Integrations* → *Webhooks*
→ *New Webhook* → *Copy Webhook URL*.

**Generic receivers**: any HTTP endpoint accepting a JSON POST, the
structured fields carry the full event context.

## Memory

Cross-session memory is built in (`GET /v1/memory`,
`/v1/memory/search`) and organized in three scopes:

- **Episodic**, concrete events with timestamps.
- **Semantic**, general facts and knowledge.
- **Working**, active task context.

Entries carry embedding vectors for semantic search, a temporal decay
factor, and an expiry model with periodic re-verification. Scoped
access, GDPR erasure (`POST /v1/privacy/erase`) and audit coverage are
part of the same store, memory is evidence, not a black box.

Those properties are conformance-tested, not just documented: a
deterministic suite checks ten governance properties (refuted
knowledge never served, no cross-agent leakage, expiry, provenance
gating, erasure markers) and an LLM-agent variant shows a real model
answering correctly 10/10 from governed memory where an ungoverned
store was fooled 9/10
([BENCHMARK.md §5](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#5-other-layers-secure-communication-and-dynamic-memory)).

**Persistence:** the default event store is in-memory for development;
production deployments persist to PostgreSQL via `VEXINTER_PG_DSN`. Sensitive fields can be redacted at rest through the
privacy layer; see the Compliance tab for encryption-at-rest and
key-management guidance.
