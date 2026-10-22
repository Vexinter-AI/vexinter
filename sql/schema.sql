CREATE TABLE IF NOT EXISTS vex_event (
    id           TEXT PRIMARY KEY,
    stream       TEXT        NOT NULL,
    seq          BIGINT      NOT NULL,
    ts           TIMESTAMPTZ NOT NULL,
    type         TEXT        NOT NULL,
    task_id      TEXT,
    execution_id TEXT,
    agent_id     TEXT,
    operation_id TEXT,
    caused_by    TEXT,
    depends_on   JSONB NOT NULL DEFAULT '[]'::jsonb,
    compensates  TEXT,
    payload      JSONB,
    payload_ref  TEXT,
    payload_hash TEXT NOT NULL,
    prev_hash    TEXT NOT NULL,
    this_hash    TEXT NOT NULL,
    signature    TEXT,
    UNIQUE (stream, seq)                 
);
CREATE INDEX IF NOT EXISTS idx_vex_event_task   ON vex_event (task_id);
CREATE INDEX IF NOT EXISTS idx_vex_event_exec  ON vex_event (execution_id);
CREATE INDEX IF NOT EXISTS idx_vex_event_type  ON vex_event (type, ts);
CREATE INDEX IF NOT EXISTS idx_vex_event_stream ON vex_event (stream, seq);

CREATE TABLE IF NOT EXISTS vex_stream_head (
    stream    TEXT PRIMARY KEY,
    seq       BIGINT NOT NULL,
    head_hash TEXT  NOT NULL
);

CREATE TABLE IF NOT EXISTS vex_checkpoint (
    id        TEXT PRIMARY KEY,
    ts        TIMESTAMPTZ NOT NULL,
    heads     JSONB NOT NULL,
    head_hash TEXT  NOT NULL,
    signature TEXT,
    signer    TEXT
);


CREATE TABLE IF NOT EXISTS vex_api_seq (
    k        TEXT PRIMARY KEY,
    last_seq BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS vex_api_nonce (
    k       TEXT        NOT NULL,
    seq     BIGINT      NOT NULL,
    seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (k, seq)
);
CREATE INDEX IF NOT EXISTS idx_vex_api_nonce_seen ON vex_api_nonce (seen_at);