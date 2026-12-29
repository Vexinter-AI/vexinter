-- Scheduler leader lease: one row per named background worker pool.
-- Replicas race on an atomic upsert; only the holder (or a claimant of
-- an expired lease) may run scheduled work, so follow-up verifications
-- are not duplicated across workers.
CREATE TABLE IF NOT EXISTS vex_scheduler_lease (
    name       TEXT PRIMARY KEY,
    owner      TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    renewed_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
