-- RD gate platform schema (PostgreSQL 16 + pgvector).
-- Every statement is idempotent so reruns are safe.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS controlled_docs (
    doc_id TEXT PRIMARY KEY,
    target_component TEXT NOT NULL,
    doc_category TEXT NOT NULL
        CHECK (doc_category IN ('datasheet', 'errata', 'dvt_spec', 'sop')),
    rev_version TEXT NOT NULL,
    effective_status TEXT NOT NULL
        CHECK (effective_status IN ('active', 'superseded')),
    source_url TEXT NOT NULL,
    license_note TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_controlled_docs_scope
    ON controlled_docs (target_component, rev_version, effective_status);

CREATE TABLE IF NOT EXISTS doc_chunks (
    chunk_id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES controlled_docs (doc_id) ON DELETE CASCADE,
    target_component TEXT NOT NULL,
    rev_version TEXT NOT NULL,
    doc_category TEXT NOT NULL
        CHECK (doc_category IN ('datasheet', 'errata', 'dvt_spec', 'sop')),
    page_num INTEGER NOT NULL CHECK (page_num > 0),
    section_ref TEXT NOT NULL,
    content TEXT NOT NULL,
    embedding vector(384) NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_doc_chunks_scope
    ON doc_chunks (target_component, rev_version, doc_category);

CREATE TABLE IF NOT EXISTS diagnose_jobs (
    job_id UUID PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    job_type TEXT NOT NULL
        CHECK (job_type IN ('esp32_panic', 'smps_dvt_release')),
    target_component TEXT NOT NULL,
    rev_version TEXT NOT NULL,
    input_payload JSONB NOT NULL,
    current_state TEXT NOT NULL DEFAULT 'INIT'
        CHECK (current_state IN (
            'INIT', 'PARSE_INPUT', 'FAST_RULE_CHECK', 'DOC_RETRIEVE',
            'SYNTHESIZE', 'GATE_DECIDE', 'COMPLETED', 'FAILED'
        )),
    gate_decision TEXT NOT NULL DEFAULT 'PENDING'
        CHECK (gate_decision IN ('PENDING', 'PASS', 'NEEDS_REVIEW', 'FALLBACK')),
    final_human_decision TEXT
        CHECK (final_human_decision IN ('APPROVED', 'REJECTED', 'PATCHED')),
    result_payload JSONB,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_diagnose_jobs_state
    ON diagnose_jobs (current_state);

CREATE TABLE IF NOT EXISTS job_events (
    event_id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES diagnose_jobs (job_id) ON DELETE CASCADE,
    step_name TEXT NOT NULL,
    event_type TEXT NOT NULL
        CHECK (event_type IN (
            'state_changed', 'rule_hit', 'tool_called',
            'gate_decided', 'review_recorded', 'error'
        )),
    payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_job_events_job
    ON job_events (job_id, event_id);

CREATE TABLE IF NOT EXISTS review_decisions (
    review_id UUID PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES diagnose_jobs (job_id) ON DELETE CASCADE,
    reviewer TEXT NOT NULL,
    decision TEXT NOT NULL
        CHECK (decision IN ('APPROVED', 'REJECTED', 'PATCHED')),
    correction_notes TEXT,
    promoted_to_golden BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS golden_cases (
    case_id UUID PRIMARY KEY,
    source_job_id UUID REFERENCES diagnose_jobs (job_id) ON DELETE SET NULL,
    scenario_type TEXT NOT NULL
        CHECK (scenario_type IN (
            'errata_hit', 'version_mismatch', 'dvt_redline',
            'incomplete_panic', 'hallucination_trap'
        )),
    input_payload JSONB NOT NULL,
    expected_decision TEXT NOT NULL
        CHECK (expected_decision IN ('PASS', 'NEEDS_REVIEW', 'FALLBACK')),
    expected_citations JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
