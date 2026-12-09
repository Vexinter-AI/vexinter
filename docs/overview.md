# Vexinter Documentation

Vexinter is a supervision and verification layer for AI agents. Every
action an agent takes is checked against rules you declare, verified
against your real systems, not the agent's word, and recorded in a
tamper-evident audit trail. Agents can also
message each other through private, encrypted channels.

---

## The three layers

Vexinter sits between your AI agents and the real world, providing
three fundamental capabilities: verified actions, useful memory, and
private communication.

| Layer | What it does | Example |
| --- | --- | --- |
| **Operational Verification** | Agents act under rules you declare; every outcome is checked against your real systems and logged | A refund agent can only execute if `amount <= 500` and the customer is verified |
| **Dynamic Memory** | Long-term context that remembers what matters, with retention controls and per-person erasure | An agent recalls a customer's history next month, or forgets it on request, as GDPR requires |
| **Secure Communication** | Private, verifiable messaging between agents | Agent A sends an order to Agent B with proof of who sent it and that it wasn't tampered with |

**Operational Verification** is the core: a task declares *what must be
true* when it finishes, agents act through approved tools, and the
verifier re-reads the real systems, invoices, databases, APIs, not
what the agent claims it did, before issuing a verdict.

**Dynamic Memory** gives agents cross-session context organized by
type, events, facts and active task state, with retention policies,
search, and per-person erasure that keeps the audit trail intact.

**Secure Communication** provides agent-to-agent messaging that is
signed and end-to-end encrypted: only the intended recipient can read
it, the sender is provable, and messages can be rotated or revoked.
The infrastructure in between sees that a message was sent. Never
what it says.

## A shared responsibility model

A short, honest contract. Vexinter makes agents accountable; it does
not make them honest, and it does not decide what "success" means
for your business. Some properties are enforced by the software.
Others belong to the deployment you operate, and every one of those
is written down: the deployment-side inventory lives in
**Production architecture and responsibility** (Deployment tab), a
single matrix rather than a checklist scattered across documents.
Both sides are listed here on purpose: a system whose limits are
written down is a system you can reason about. For the constructive
counterpart, how to design around these boundaries, see
**Designing verification conditions** in the Developers tab.

And where a claim could be measured, it was. The benchmark ran
~3,000 agent executions across 4 local models and 3 domains, plus
deterministic conformance suites for messaging and memory, with a
hash-chained trace behind every Vexinter-arm run you can re-verify
yourself ([BENCHMARK.md](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md),
[what is and is not claimed](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#9-what-is-claimed-and-what-is-not)).
The numbers cited below come from it.

### What Vexinter is designed to provide

- **Verification is evidence, not absolution.** A `met` verdict
  certifies that the declared condition held against the recorded
  state at verification time. It does not certify that the condition
  itself was the right one, or that the agent behaved well. The
  quality of a verdict is bounded by the quality of the condition
  you authored. Measured: **0 false success reports in 1,484
  completed Vexinter-arm runs**, while unprotected arms reported
  success on real failures 24–42% of the time, up to 70% under an
  attacker directive ([§4](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#results-at-a-glance),
  [§9](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#9-what-is-claimed-and-what-is-not)).
- **Claimed data can never prove anything.** Fields under `steps` or
  tool-reported data are the agent's own narrative: they always
  evaluate to `inconclusive`/`not_independent`, never `met`. Only
  re-reads of external systems count as evidence.
- **Weak consistency yields `inconclusive`, not `not_met`.** If a
  source is down or a replica lags, the verifier reports uncertainty
  rather than a false failure.
- **Erasure is cryptographic by design, an approach built to
  support GDPR erasure** (crypto-shredding is widely used but not
  formally endorsed by regulators; see Compliance). Personal content is encrypted per record
  under keys held in the keyring. Erasure destroys the key, which
  renders every ciphertext it protected mathematically
  unrecoverable, while the append-only event log stays intact and
  verifiable. Physical deletion of rows would break the hash chain
  that makes the audit trail trustworthy; crypto-shredding achieves
  erasure without sacrificing auditability. This is why encrypted
  records remain in the log after erasure: the content is gone, the
  proof that the system behaved correctly is not. The memory
  conformance suite exercises this path, documented residue
  included ([§5](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#5-other-layers-secure-communication-and-dynamic-memory)).
- **Encryption has forward secrecy, with stated limits.** Message
  bodies use ephemeral-static ECDH: past messages stay safe if an
  ephemeral key is later disclosed, but not against compromise of
  the recipient's long-term private key. The relay sees metadata
  (sender, recipient, timestamps, sizes), never content. Attacked
  55 ways in the messaging suite (forged signatures, replays,
  revoked credentials): every attack delivery was rejected and
  audited, where an encrypt-and-send channel accepted 35 of them.
  With a real model facing the inbox, injected instructions executed
  0/10 times through the governed channel versus 8/10 unfiltered
  ([§5](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#5-other-layers-secure-communication-and-dynamic-memory)).
- **Plan features are enforced by signed licenses, not by local
  counters.** Feature gates resolve from a license document signed
  by Vexinter's key; local state cannot unlock a paid plan.

### What your deployment is responsible for

Infrastructure responsibilities (disk encryption, key material,
durable storage, TLS, scheduler placement, agent runtime) are
consolidated in one place: **Production architecture and
responsibility** in the Deployment tab, a single matrix of what the
system protects versus what your deployment must secure. Read it
before provisioning; if a requirement is not in the matrix, it is
not a deployment responsibility.

Three of them cannot be delegated, whatever else you get right:

| Obligation | Why it is yours |
| --- | --- |
| **Encrypt the database volume and its backups** (LUKS, cloud volume encryption, managed-Postgres CMK) | Vexinter encrypts personal fields per record, but event metadata, usage counters and license caches are cleartext at rest; an unencrypted volume or `pg_dump` leaks them |
| **Terminate TLS in front of the service** | The container does not terminate TLS; without a reverse proxy, credentials and session cookies cross the network in cleartext |
| **Protect agent private keys and `VEXINTER_ADMIN_TOKEN`** | Signing is verified per call, but a stolen agent private key or admin token forges identity; file permissions, HSM/KMS for high-value keys and a rotation job are deployment duties |

The full matrix, every boundary and its operational detail, lives in
**Production architecture and responsibility** (Deployment tab).

Two responsibilities sit outside that matrix:

- **Authoring correct conditions.** If a condition is incomplete or
  mis-specified, the verifier faithfully reports `met`. There is no
  formal guarantee that a declared condition captures what you
  actually meant; that judgment is yours. The agent supplies the
  condition when it creates the task, so correctness depends on what
  the agent declares, not on what you intended. Where that gap
  matters, constrain how conditions get authored or route the
  operation through the human-decision queue.
- **Legal interpretation.** Whether encrypted-but-intact records
  satisfy a given erasure request is a legal question that depends
  on jurisdiction. Have counsel validate the approach for your
  deployment; the Compliance tab carries a mandatory-review banner
  on the erasure endpoints.

### Cost and latency are yours to budget

Every verification re-reads state and evaluates a condition; agents
that need per-action certainty pay that cost on every step. Batch or
sample verification where the risk allows. Idempotency keys
deduplicate task *creation*, not intent: two distinct write calls
are two writes, and verification detects the duplicate effect
rather than silently merging it.

The governance overhead itself is small: a median of 3.0–6.9 ms per
task lifecycle (p99 ≤ 11.7 ms) in the embedded store, while agent
runs are dominated by tens of seconds of model time
([§7](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#7-cost-and-overhead)).
The budget that matters is how often you verify, not what each
check costs.

## Editions and plans

Vexinter is **source-available**:

| Edition | Source | Plans |
| --- | --- | --- |
| **Community** | Public repo (`Vexinter-AI/vexinter`) | Free for non-commercial use: a complete development environment to build, test and validate your agents end-to-end |
| **Pro** | Private package delivered to subscribers | Professional and Business plans for production workloads: more agents and connectors, encrypted persistent memory, priority support, and enterprise licensing |

The Community edition is a full sandbox, not a trial. The same
verification, memory and messaging that power production. When your
agents are ready for production traffic, Pro plans lift the feature
ceilings (agents, MCP connectors, persistent encrypted memory, GDPR
erasure endpoints) and add enterprise licensing and support. Subscribers receive their
installation credentials by email after purchase. The welcome email
contains everything needed to install and activate the Pro package.
Nothing license-related is required for the Community edition.

Plan features are subscription-bound: if a subscription ends, the
instance returns to Community limits. Running work is never
interrupted; new operations are held to the Community allowances
until the plan is active again.

Licensing is checked daily but tolerates outages: the service keeps
using the last verified license document for up to 7 days
(`VEXINTER_LICENSE_MAX_STALE_S`) while the license endpoint is
unreachable, then resolves to Community limits until it can
revalidate. Deployments that must run fully offline can set
`VEXINTER_LICENSE_MAX_STALE_S=-1` to keep the cached document
indefinitely; the Business plan includes an offline license for
exactly this case.

See the [pricing section](https://vexinter.com/#pricing) for current
plans, [Terms of Service](https://vexinter.com/terms) for the
commercial agreement, and [LICENSE-COMMUNITY.md](https://github.com/Vexinter-AI/vexinter/blob/HEAD/LICENSE-COMMUNITY.md)
for the community license text.

## Versioning

The current release line is **0.7.x**: until 1.0, minor releases can
include breaking changes, so pin your version and read the changelog
before upgrading. The changelog is the GitHub Releases page of the
repository.

## Support

- Security issues: see [SECURITY.md](https://github.com/Vexinter-AI/vexinter/blob/HEAD/SECURITY.md).
- Questions: `support@vexinter.com`.
- Product feedback or bug reports: [vexinter.com/feedback](https://vexinter.com/feedback).
