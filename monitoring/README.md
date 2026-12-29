# Vexinter monitoring

Dashboards and alert rules for the `/metrics` Prometheus endpoint.

## What `/metrics` exposes

The endpoint serves the Prometheus text exposition format. Every series
is **recomputed from the hash-chained event log on each scrape** — there
are no process-local counters, so the numbers survive restarts and are
identical on every replica.

Two consequences worth knowing before writing queries:

- The "`_total`" series are **cumulative counts over the log**, not
  per-process rates. `rate()`/`increase()` work, but the scan is capped
  (`_METRICS_SCAN_LIMIT`, 100k events): past that, totals can drop and
  `increase()` sees a reset. For long-retention deployments prefer
  `increase()` over short windows or graph the raw cumulative values.
- Label values are truncated and escaped server-side; reasons are cut
  at the first `:` to bound cardinality.

## Authentication

`/metrics` requires the admin token (`X-Vex-Admin`) or a dedicated
metrics token (`Authorization: Bearer`, `VEXINTER_METRICS_TOKEN`,
minimum 12 characters). In `VEXINTER_DEV_MODE=1` it is open.

## Prometheus scrape config

```yaml
scrape_configs:
  - job_name: vexinter
    metrics_path: /metrics
    scheme: https
    bearer_token: <VEXINTER_METRICS_TOKEN or admin token>
    static_configs:
      - targets: ["vexinter.example.com"]
```

## Grafana

1. **Dashboard**: import `grafana/vexinter-dashboard.json` via
   *Dashboards → New → Import* and pick your Prometheus datasource.
2. **Alerts**: `prometheus/alert-rules.yaml` is a Prometheus
   alerting-rules file. Load it via `rule_files` in Prometheus (works
   with Alertmanager), or paste the expressions into Grafana-managed
   alert rules. Grafana's own provisioning format is also supported —
   see `grafana/` if you prefer UI-managed rules.

## Alert semantics

- `VexinterFalseSuccess` / `VexinterFalseNegative` — the verifier
  caught the agent misreporting the outcome. Warning, not critical:
  detection working is the product doing its job, but a sustained
  rate means agents are systematically wrong.
- `VexinterIntegrityFailure` — bad signature or ciphertext tampering
  on the message channel. Critical: treat as an attack until proven
  otherwise.
- `VexinterAuthFailureSpike` — invalid/revoked credentials. Warning;
  can be an expired keyring after rotation or probing.
- `VexinterMessageRejectionSpike` — any rejection reason over
  threshold, including `replay` and `stale_timestamp` (clock-skew or
  capture-and-replay signals).
- `VexinterHITLBacklog` — oldest pending human decision older than 1h.
  The "telemetry without an owner" failure mode.
- `VexinterVerifyBoundViolation` — a verify read exceeded the
  staleness bound its source promised; an adapter contract is broken.
- `VexinterUnmodeledVerdictReason` — verdict reasons falling through
  the action mapping; the reason→action enum needs widening.
