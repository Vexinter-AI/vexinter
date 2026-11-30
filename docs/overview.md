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
commercial agreement, and [LICENSE-COMMUNITY.md](https://github.com/Vexinter-AI/vexinter/blob/public-release/LICENSE-COMMUNITY.md)
for the community license text.

## A shared responsibility model

Vexinter is designed around a deliberate division of labor. Some
properties are guaranteed by the software; others are properties of
the deployment you operate. This section states both sides
explicitly, because a system you can reason about is one you can
rely on. For the constructive counterpart, how to design around
these boundaries, see **Designing verification conditions** in the
Developers tab.

### What Vexinter is designed to provide

- **Verification is evidence, not absolution.** A `met` verdict
  certifies that the declared condition held against the recorded
  state at verification time. It does not certify that the condition
  itself was the right one, or that the agent behaved well. The
  quality of a verdict is bounded by the quality of the condition
  you authored.
- **Claimed data can never prove anything.** Fields under `steps` or
  tool-reported data are the agent's own narrative: they always
  evaluate to `inconclusive`/`not_independent`, never `met`. Only
  re-reads of external systems count as evidence.
- **Weak consistency yields `inconclusive`, not `not_met`.** If a
  source is down or a replica lags, the verifier reports uncertainty
  rather than a false failure.
- **Erasure is cryptographic by design, an approach built to
  support GDPR erasure.** Personal content is encrypted per record
  under keys held in the keyring. Erasure destroys the key, which
  renders every ciphertext it protected mathematically
  unrecoverable, while the append-only event log stays intact and
  verifiable. Physical deletion of rows would break the hash chain
  that makes the audit trail trustworthy; crypto-shredding achieves
  erasure without sacrificing auditability. This is why encrypted
  records remain in the log after erasure: the content is gone, the
  proof that the system behaved correctly is not.
- **Encryption has forward secrecy, with stated limits.** Message
  bodies use ephemeral-static ECDH: past messages stay safe if an
  ephemeral key is later disclosed, but not against compromise of
  the recipient's long-term private key. The relay sees metadata
  (sender, recipient, timestamps, sizes), never content.
- **Plan features are enforced by signed licenses, not by local
  counters.** Feature gates resolve from a license document signed
  by Vexinter's key; local state cannot unlock a paid plan.

### What your deployment is responsible for

- **Authoring correct conditions.** If a condition is incomplete or
  mis-specified, the verifier faithfully reports `met`. There is no
  formal guarantee that a declared condition captures what you
  actually meant; that judgment is yours.
- **Key material hygiene.** Keep the key directory on a separate
  volume excluded from backups, or front it with an HSM/KMS. Key
  rotation cannot undo past disclosures: if a long-term private key
  is compromised, every message ever encrypted to it becomes
  decryptable.
- **Disk and volume encryption.** Personal fields are ciphertext at
  the application layer, but event metadata, usage counters and
  license caches sit in cleartext Postgres. LUKS, cloud volume
  encryption or managed-Postgres CMK is your responsibility.
- **Durable storage.** The default in-memory store resets
  executions, memory and the audit log on every restart. Any
  deployment that must keep history has to run on PostgreSQL.
- **Network termination.** The container does not terminate TLS;
  put a reverse proxy in front and keep `VEXINTER_COOKIE_SECURE=1`
  behind HTTPS.
- **Scheduler placement.** Follow-up scheduling is not
  leader-elected; run `VEXINTER_SCHEDULER_INTERVAL_S` on exactly one
  replica.
- **Multi-node messaging.** Anti-replay sequence state is
  per-process; multi-node deployments must route a given agent pair
  through a single node or add a shared sequence store.
- **Agent lifecycle.** Agent instances are identities, not
  containers. Vexinter does not manage, scale or destroy the
  processes agents run on.
- **Legal interpretation.** Whether encrypted-but-intact records
  satisfy a given erasure request is a legal question that depends
  on jurisdiction. Have counsel validate the approach for your
  deployment.

### Cost and latency are yours to budget

Every verification re-reads state and evaluates a condition; agents
that need per-action certainty pay that cost on every step. Batch or
sample verification where the risk allows. Idempotency keys
deduplicate task *creation*, not intent: two distinct write calls
are two writes, and verification detects the duplicate effect
rather than silently merging it.

## Versioning

The current release line is **0.6.x**: until 1.0, minor releases can
include breaking changes, so pin your version and read the changelog
before upgrading. The changelog is the GitHub Releases page of the
repository.

## Support

- Security issues: see [SECURITY.md](https://github.com/Vexinter-AI/vexinter/blob/public-release/SECURITY.md).
- Questions: `support@vexinter.com`.
