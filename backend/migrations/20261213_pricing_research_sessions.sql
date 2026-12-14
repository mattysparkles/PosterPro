-- Durable operator-assisted pricing research. Evidence defaults to unverified;
-- only a trusted source adapter may establish verified transaction status.
CREATE TABLE IF NOT EXISTS pricing_research_sessions (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    job_id INTEGER NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'READY',
    search_query VARCHAR(255) NOT NULL,
    search_url TEXT NOT NULL,
    source VARCHAR(64) NOT NULL DEFAULT 'ebay_sold_search',
    captured_at TIMESTAMP NULL,
    capture_metadata JSON NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_pricing_research_sessions_user_id ON pricing_research_sessions(user_id);
CREATE INDEX IF NOT EXISTS ix_pricing_research_sessions_listing_id ON pricing_research_sessions(listing_id);
CREATE INDEX IF NOT EXISTS ix_pricing_research_sessions_status ON pricing_research_sessions(status);

CREATE TABLE IF NOT EXISTS pricing_research_jobs (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    session_id INTEGER NULL REFERENCES pricing_research_sessions(id),
    status VARCHAR(32) NOT NULL DEFAULT 'READY_FOR_OPERATOR',
    attempt_count INTEGER NOT NULL DEFAULT 0,
    error_detail TEXT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS ix_pricing_research_jobs_user_id ON pricing_research_jobs(user_id);
CREATE INDEX IF NOT EXISTS ix_pricing_research_jobs_listing_id ON pricing_research_jobs(listing_id);
CREATE INDEX IF NOT EXISTS ix_pricing_research_jobs_session_id ON pricing_research_jobs(session_id);
CREATE INDEX IF NOT EXISTS ix_pricing_research_jobs_status ON pricing_research_jobs(status);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint
        WHERE conname = 'fk_pricing_research_sessions_job_id'
          AND conrelid = 'pricing_research_sessions'::regclass
    ) THEN
        ALTER TABLE pricing_research_sessions
            ADD CONSTRAINT fk_pricing_research_sessions_job_id
            FOREIGN KEY (job_id) REFERENCES pricing_research_jobs(id);
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS pricing_research_comparables (
    id SERIAL PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES pricing_research_sessions(id),
    listing_id INTEGER NOT NULL REFERENCES listings(id),
    source_record_id VARCHAR(255) NULL,
    title TEXT NOT NULL,
    price DOUBLE PRECISION NOT NULL,
    shipping_price DOUBLE PRECISION NULL,
    currency VARCHAR(8) NOT NULL DEFAULT 'USD',
    condition VARCHAR(80) NULL,
    sold_date TIMESTAMP NULL,
    product_identifiers JSON NOT NULL DEFAULT '{}',
    source_url TEXT NOT NULL,
    evidence_type VARCHAR(32) NOT NULL,
    verification_status VARCHAR(32) NOT NULL,
    match_confidence DOUBLE PRECISION NOT NULL DEFAULT 0,
    match_reason TEXT NOT NULL,
    evidence_provenance JSON NOT NULL DEFAULT '{}',
    acquired_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_pricing_comp_session_record UNIQUE (session_id, source_record_id)
);
CREATE INDEX IF NOT EXISTS ix_pricing_research_comparables_session_id ON pricing_research_comparables(session_id);
CREATE INDEX IF NOT EXISTS ix_pricing_research_comparables_listing_id ON pricing_research_comparables(listing_id);
CREATE INDEX IF NOT EXISTS ix_pricing_research_comparables_evidence_type ON pricing_research_comparables(evidence_type);
CREATE INDEX IF NOT EXISTS ix_pricing_research_comparables_verification_status ON pricing_research_comparables(verification_status);
