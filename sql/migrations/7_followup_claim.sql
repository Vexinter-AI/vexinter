-- Per-attempt claims for scheduled follow-ups. The scheduler leader
-- lease decides who runs the loop; this table is the mutual exclusion
-- per unit of work so a split-brain window cannot execute the same
-- follow-up attempt twice. Completion is recorded by the
-- FOLLOWUP_EXECUTED event, not by this row.
CREATE TABLE IF NOT EXISTS vex_followup_claim (
    execution_id TEXT NOT NULL,
    attempt      INT  NOT NULL,
    owner        TEXT NOT NULL,
    claimed_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (execution_id, attempt)
);
