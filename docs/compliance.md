# Compliance & Security

Licensing, data protection, key management and the honest limits of
the verification model, for security, legal and ops reviewers.

---

## Plans and licensing

- **Community**, free, source-available under the Vexinter Community
  License (non-commercial; converts to MIT only if the project is
  abandoned). Sized as a complete development sandbox, not a trial.
- **Professional / Business**, commercial plans under the
  [Terms of Service](https://vexinter.com/terms). Pro capabilities
  ship as a separately signed package: plan validation is
  cryptographically bound to the software itself, so a valid plan can
  only come from a genuine signed license document, never from
  configuration or client-side changes.
- License documents are Ed25519-signed (v2: payload signed by a
  document key that is itself attested by a vendor **root key
  compiled into the Pro binaries** at build time; v3, Business BYOK:
  an optional customer-managed root sits between the vendor root and
  the document keys, vendor-attested with a plan ceiling and expiry
  so the customer can custody and rotate signing keys in their own
  KMS). This is the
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
indefinitely while the endpoint stays unreachable. For environments
that never contact the license endpoint at all, the Business plan
also supports **offline license delivery**: the signed document is
handed over as a `.json` file (admin download or secure channel) and
installed on the instance with `vexinter license install <doc.json>`
(or by pointing `VEXINTER_LICENSE_DOC` at the file). The offline
client verifies the document against the same vendor root trust
chain at startup and serves it until `status` or `valid_until`
degrades it; no base URL, customer id or token is configured. The
trade-off is deliberate: nothing can revoke an installed document
before its own expiry, so offline licenses are issued for the
subscription term and only where the operator controls both the
deployment and the subscription lifecycle.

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
    only produces a persistent `FileKeyRing` on paid plans; the class
    lives in the `vexinter-pro` package (`vexinter_pro.privacy`). On
    plans without persistent keyrings the service refuses to start
    rather than silently degrade to volatile keys; the downgrade is
    still possible explicitly via `VEXINTER_ALLOW_VOLATILE_KEYS=1`.
  - **GDPR erasure endpoints** (`/v1/privacy/erase`, `/v1/gdpr/*`):
    paid plans only, they return 403 on Community. The `/v1/gdpr/*`
    endpoints additionally require the `vexinter-pro` package to be
    installed on the server; without it they return 403 even on paid
    plans. They also require `VEXINTER_GDPR_INDEX_PATH`: without a
    shared index path the person-index keys would be per-process and
    could not be rebuilt after a restart, so the endpoints are
    disabled (403) rather than serve non-durable compliance state.
    `VEXINTER_ALLOW_VOLATILE_GDPR_INDEX=1` re-enables them explicitly
    for development.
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

<div class="callout">
<strong>Legal review required: read before relying on this
endpoint.</strong> The erasure endpoint performs cryptographic
destruction exactly as specified below, but whether retaining
encrypted residue satisfies an erasure request is a <em>legal</em>
determination, not a technical one. It depends on your
jurisdiction, your role under GDPR or equivalent regimes, and the
specifics of the request. That decision must be made by your
organization's legal counsel; this documentation cannot make it for
you. Vexinter provides the mechanism and documents precisely what
remains after erasure. Confirming that the residue is acceptable is
your compliance obligation.
</div>

Cryptographic erasure (crypto-shredding) is widely used and often
argued to satisfy erasure requests: destroying the only key that
renders data irrecoverable, provided the key cannot be reconstructed
from public values and backups do not retain it. Regulators have not
formally endorsed the technique as erasure, so whether it satisfies
your obligations is a legal determination for your counsel. Vexinter's
append-only audit trail documents each erasure event, so you can
evidence the destruction. Your operational obligations are keeping
the key directory outside database backups and retaining proof that
erasure ran. The [Privacy Policy](https://vexinter.com/privacy)
documents which data is retained and for how long.

`POST /v1/privacy/erase` performs per-person erasure: sensitive fields
are encrypted at rest (`PrivacyStore`, AES-256-GCM, one key per
execution) and erasure destroys the content keys, crypto-shredding,
while the ciphertext remains in the append-only log and the hash
chain stays verifiable (`store.verify_chain()` still passes).
`GET /v1/gdpr/erasure-requests` exposes erasure request status to
admins. Both endpoints are **paid-plan features** (Professional and
Business); on Community they return 403, matching the pricing page.
The `/v1/gdpr/*` endpoints are implemented in the private
`vexinter-pro` package: the server must have it installed and a paid
license active, otherwise they return 403.

The person index and the erasure-request audit log get the same
treatment: `gdpr_person_index` and `gdpr_erasure_request` events never
store raw `person_id` or execution ids. They carry an opaque HMAC
reference plus an AES-256-GCM blob sealed under a per-person key that
lives in the GDPR index file (`VEXINTER_GDPR_INDEX_PATH`), the mutable
deletable store. Erasure destroys that key, so every historical
person-to-execution link in the append-only log turns into ciphertext
nobody can open, including links written before the erasure. The log
still proves that erasure events happened (status, timestamps and
counts stay readable) without identifying whom they concern; completed
requests restore as `erased:<ref>` tombstones.

**Deployment requirement:** set `VEXINTER_GDPR_INDEX_PATH` on a path
shared by all workers. It holds the index *and* the per-person keys, so
treat it like `VEXINTER_KEYRING_DIR`: durable, access-controlled, and
excluded from backups (a backup of the index file restores the keys
and defeats erasure). It is mandatory, not optional: without it the
`/v1/gdpr/*` endpoints are disabled (403) because a per-process index
cannot be rebuilt after a restart or shared across workers.

**Erasure limitations (read before relying on this for compliance):**
erasure is crypto-shredding, ciphertext stays in the append-only
log, physical erasure is not guaranteed, and whether encrypted
records satisfy an erasure request is a jurisdiction-dependent legal
question. The shared-responsibility analysis lives in the Overview
tab under **A shared responsibility model**. The memory conformance
suite exercises this path and documents the residue it leaves
([BENCHMARK.md §5](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#5-other-layers-secure-communication-and-dynamic-memory)).

### Data at rest, keys and rotation

What Vexinter encrypts at the application layer, what remains in
cleartext, where the responsibility boundary sits, the disk-encryption
options (LUKS, cloud volume encryption, managed-Postgres CMK),
secrets placement and the full credential-rotation procedure are
consolidated in **Production architecture and responsibility**
(Deployment tab). That matrix is the canonical statement of who
secures what; this section exists so reviewers know where to look.

### Cryptographic posture and post-quantum readiness

Current primitives: Ed25519 for credential and envelope signatures,
X25519 ephemeral-static ECDH for message encryption, AES-256-GCM for
all symmetric payload encryption, HKDF/PBKDF2 for key derivation and
SHA-256 for the audit hash chain.

Hybrid post-quantum mode is implemented: `AgentKeyMaterial` generates
ML-DSA-65 and ML-KEM-768 keys alongside the classical pair by default
(`pqc=False` for classical-only). Credentials and key blobs are
self-describing versioned JSON carrying every advertised algorithm;
envelopes carry an ML-KEM-768 encapsulation ciphertext (`kem_ct`) and
an ML-DSA-65 signature (`pq_signature`) next to the classical fields.
Verification requires EVERY algorithm the credential advertises, so a
hybrid credential cannot be satisfied by a classical-only signature.
Classical credentials and envelopes remain fully interoperable: a
single raw base64 key decodes as the legacy algorithm, and a
classical-only recipient still receives classical KEM envelopes from
hybrid senders. The TypeScript SDK (`@vexinter-ai/sdk`) implements
the same hybrid mode on top of Node's OpenSSL 3.5 PQC primitives:
`createAgentKeyMaterial()` generates ML-DSA-65/ML-KEM-768 keys by
default (`{ pqc: false }` for classical-only on older runtimes),
produces identical key blobs and hybrid envelopes, and verifies every
advertised algorithm. Interop in both directions is covered by tests.

Request authentication is algorithm-tagged too: clients send
`X-Vex-Signatures`, a JSON map with one signature per algorithm the
credential advertises, alongside the legacy `X-Vex-Signature` Ed25519
header kept for older servers. When the map is present the server
verifies EVERY advertised algorithm; without it the request falls back
to the Ed25519-only path. Paid tiers can enforce post-quantum-only
request authentication: `VEXINTER_PQC_ONLY=1` on a plan whose tier
limits carry `pqc_only` (Professional/Business) makes credentials
without a non-classical signing algorithm fail at enrollment and
rotation, and rejects requests that carry only the legacy header. The
flag fails closed on plans without the feature, same rule as
`VEXINTER_KEYRING_DIR`.

External anchor signatures (`core/external_anchor.py`) accept
ML-DSA-65 and SLH-DSA-SHA2-128s next to Ed25519/RSA/ECDSA, with the
algorithm identifier carried in the anchor record. SLH-DSA is
hash-based (FIPS 205), the backup choice for signatures that must stay
verifiable decades from now; `cryptography` does not expose it yet, so
it ships through the optional `pqcrypto` package
(`pip install "vexinter[slh]"`).

Against a cryptographically relevant quantum computer (CRQC):

- **Symmetric primitives are unaffected in practice.** Grover's
  algorithm halves the effective security of AES-256 and SHA-256 to
  ~128 bits, still beyond reach. This covers `PrivacyStore` payloads,
  the GDPR person index and every event-log ciphertext.
- **Elliptic-curve keys are the exposed surface.** Shor's algorithm
  breaks Ed25519 and X25519. Two consequences: recorded signatures
  become forgeable, and ECDH shared secrets become recomputable.
- **Crypto-shredding stays effective for symmetric keys.** Erasure
  destroys random AES keys that are not derivable from public values;
  no quantum algorithm recovers them. It does **not** protect
  ECDH-derived message keys: the envelope transcript (ephemeral public
  key + ciphertext) suffices to recompute the shared secret once
  X25519 falls, so historical E2E message bodies remain exposed to a
  harvest-now-decrypt-later scenario regardless of later key
  destruction.

Migration posture: NIST's finalized standards (FIPS 203 ML-KEM for
key establishment, FIPS 204 ML-DSA for signatures, FIPS 205 SLH-DSA as
hash-based backup) are the targets, provided natively by the pinned
`cryptography` release (ML-KEM-768/1024, ML-DSA-44/65/87). The hybrid
layer above is the first step, and the previously classical-only
pinned formats now carry algorithm identifiers: request signatures
use the per-algorithm `X-Vex-Signatures` map and checkpoint anchors
accept ML-DSA-65 and SLH-DSA-SHA2-128s. Paid tiers can already enforce
post-quantum-only request authentication (`VEXINTER_PQC_ONLY=1`).
What remains
is retiring the classical algorithms themselves once the ecosystem
(TLS, libraries, HSM firmware) completes its own migration; SLH-DSA
for license documents additionally needs signing-runtime support in
the billing worker (vendor key management already exists: doc keys
are generated, rotated and retired from the admin panel).
TLS is outside this layer: it is the operator's reverse proxy or
hosting provider's edge, where hybrid PQC TLS is already rolling out.

Threat landscape update (2026-12): on December 5, 2026 OpenAI and
Anthropic published a [joint statement](https://openai.com/index/joint-statement-recent-advances-cryptography/)
([Anthropic's copy](https://www.anthropic.com/news/joint-statement-cryptography))
reporting that unreleased models had independently discovered
weaknesses in the underlying mathematics of part of the cryptography
protecting the internet. The companies state the weaknesses always
existed, do not affect the NIST post-quantum standards (which use
different mathematical principles), and are not an immediate threat
to the public; details remain restricted pending
government-coordinated disclosure. The US government referenced the discoveries in a
December 2 announcement urging accelerated migration to
post-quantum cryptography (the NSA has advised this migration for
several years) and noting that adversaries may already be harvesting
encrypted data for later decryption. For
Vexinter deployments this reinforces two priorities: the hybrid layer
already routes signatures and key establishment through the NIST PQC
standards the statement names as unaffected, and the previously
classical-only surfaces (request signatures, checkpoint anchors) now
carry algorithm identifiers and accept the NIST PQC signature schemes,
including hash-based SLH-DSA for anchors. It also strengthens the
case for SLH-DSA on long-lived signatures such as license documents
and anchors, where a future break would be unrecoverable.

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

Measured, not just specified: a deterministic suite built from the
service's own rejection reasons saw all 55 attack deliveries
rejected *and audited* (forged signatures, replays, revoked or
expired credentials, binding mismatches), where an encrypt-and-send
envelope accepted 35 of them. With a real model facing the inbox,
injected instructions executed 0/10 times through the governed
channel versus 8/10 unfiltered
([BENCHMARK.md §5](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#5-other-layers-secure-communication-and-dynamic-memory)).

---

## Verification caveats

Verification is only as good as the condition you write. The honest
boundaries of the model (authored conditions, evidence-not-absolution
verdicts, claimed-data rules, consistency semantics, cost) are
consolidated under **A shared responsibility model** in the Overview
tab. For the constructive counterpart, how to write conditions that
avoid these failure modes, see **Designing verification conditions**
in the Developers tab.

The benchmark publishes its own list of what is and is not claimed:
only models up to ~5B parameters were tested, all failures were
injected rather than natural, success conditions were authored by
the Vexinter team, and no claim is made that post-hoc verification
"at all" drives the result versus what Vexinter specifically adds
([§9](https://github.com/Vexinter-AI/vexinter/blob/HEAD/BENCHMARK.md#9-what-is-claimed-and-what-is-not)).
Read it as part of this threat model.

The platform ships signals for the known blind spots of that model:
`untouched` task queries diff declared-no-change state after
execution, `step_ok` binds downstream checks to recorded upstream
failures, verdict events carry verify-read deltas so stale reads are
measurable, `/metrics` counts false negatives separately from false
successes, and the condition helpers support mutation testing
against recorded observations. They reduce the surface; they do not
remove the requirement to author honest conditions.

---

## Deployment hardening notes

Transport, durability, scaling and secrets-placement requirements are
consolidated in **Production architecture and responsibility**
(Deployment tab). TLS termination, the single-scheduler rule,
Postgres persistence, multi-node messaging constraints and secret
handling each appear there as explicit matrix rows; that document is
the canonical checklist for production self-hosted deployments.

## Compliance posture endpoint

`GET /v1/compliance/posture` (admin token) reports the effective
posture of a running deployment: event-store backend, keyring
persistence (`persistent`/`volatile`/`none`), GDPR index durability
(`durable`/`volatile-index`/`disabled:missing-index-path`/
`unavailable`), resolved plan, and which guardrails (budget tracking,
tenant quotas, anti-replay sequence state) are shared via Postgres or
per-process. Compliance-relevant misconfigurations fail closed: the
service refuses to start or the affected endpoints return 403 rather
than silently serve non-durable state. The posture endpoint is the
machine-readable way to verify the effective state during audits and
after deploys.
