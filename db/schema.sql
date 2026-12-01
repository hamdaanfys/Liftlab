-- LiftLab schema. Idempotent: safe to re-run via `python -m liftlab init-db`.

CREATE TABLE IF NOT EXISTS claims (
    id            text PRIMARY KEY CHECK (id ~ '^[TNS][0-9]+$'),
    category      text NOT NULL CHECK (category IN ('training', 'nutrition', 'supplements')),
    statement     text NOT NULL,
    reasoning     text,             -- why I believe it (my own words)
    initial_read  text CHECK (initial_read IN ('supported', 'mixed', 'unsupported', 'unclear')),
    initial_note  text,             -- the first-pass assessment that came with the claim
    status        text NOT NULL DEFAULT 'draft'
                  CHECK (status IN ('draft', 'researching', 'in_review', 'approved', 'archived')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT category_matches_prefix CHECK (
        (category = 'training'    AND id LIKE 'T%') OR
        (category = 'nutrition'   AND id LIKE 'N%') OR
        (category = 'supplements' AND id LIKE 'S%')
    )
);

-- Searches for these claims must stay within resistance-training research.
ALTER TABLE claims ADD COLUMN IF NOT EXISTS lifting_context boolean NOT NULL DEFAULT false;
-- What a study must do to be direct evidence: [{name, question, terms[]}] (see data/claims.toml).
ALTER TABLE claims ADD COLUMN IF NOT EXISTS criteria jsonb;

CREATE TABLE IF NOT EXISTS papers (
    id           bigserial PRIMARY KEY,
    doi          text,              -- stored lowercase, without https://doi.org/
    pmid         text UNIQUE,
    openalex_id  text UNIQUE,
    title        text NOT NULL,
    year         int,
    abstract     text,
    journal      text,
    authors      text[],
    url          text,
    sources      text[] NOT NULL DEFAULT '{}',   -- where we found it: openalex, pubmed, manual
    created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS papers_doi_key ON papers (lower(doi));

-- One row per `liftlab search` run, so later steps (and the weekly watcher)
-- know which queries were used and when.
CREATE TABLE IF NOT EXISTS search_runs (
    id          bigserial PRIMARY KEY,
    claim_id    text NOT NULL REFERENCES claims (id) ON DELETE CASCADE,
    queries     text[] NOT NULL,
    model       text,
    n_found     int,              -- candidate papers linked to the claim after the run
    run_at      timestamptz NOT NULL DEFAULT now()
);
ALTER TABLE search_runs ADD COLUMN IF NOT EXISTS per_query int;
ALTER TABLE search_runs ADD COLUMN IF NOT EXISTS duration_s numeric;
ALTER TABLE search_runs ADD COLUMN IF NOT EXISTS peak_rss_mb numeric;
ALTER TABLE search_runs ADD COLUMN IF NOT EXISTS criteria jsonb;  -- criteria used (claim's or LLM-drafted)  -- this process only, not Ollama

CREATE TABLE IF NOT EXISTS claim_papers (
    claim_id          text   NOT NULL REFERENCES claims (id) ON DELETE CASCADE,
    paper_id          bigint NOT NULL REFERENCES papers (id) ON DELETE CASCADE,
    search_run_id     bigint REFERENCES search_runs (id) ON DELETE SET NULL,  -- run that first found it

    -- relevance screening (filled by `liftlab search`; derived from criteria_met + study_type)
    relevance         numeric(3, 2) CHECK (relevance BETWEEN 0 AND 1),
    relevance_reason  text,

    -- evidence extraction (filled by a later pipeline step)
    stance            text CHECK (stance IN ('supports', 'contradicts', 'neutral')),
    study_design      text CHECK (study_design IN (
                          'meta_analysis', 'systematic_review', 'rct', 'crossover',
                          'cohort', 'cross_sectional', 'case_control', 'narrative_review', 'other')),
    sample_size       int CHECK (sample_size > 0),
    participants      text CHECK (participants IN ('trained', 'untrained', 'mixed', 'not_reported')),
    duration_weeks    numeric CHECK (duration_weeks >= 0),   -- 0 = single session
    main_finding      text,
    summary           text,

    -- human review
    review_status     text NOT NULL DEFAULT 'pending'
                      CHECK (review_status IN ('pending', 'approved', 'rejected')),
    reviewed_at       timestamptz,
    model             text,             -- LLM that produced the AI-filled fields

    created_at        timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (claim_id, paper_id)
);
CREATE INDEX IF NOT EXISTS claim_papers_paper_idx ON claim_papers (paper_id);
-- How the link was made: 'search' (a query hit), 'references' (cited by a seed review),
-- or 'cited_by' (cites a seed review).
ALTER TABLE claim_papers ADD COLUMN IF NOT EXISTS found_via text NOT NULL DEFAULT 'search';
-- Structured judgment: {criterion name: bool} and the study type the LLM read from the abstract.
ALTER TABLE claim_papers ADD COLUMN IF NOT EXISTS criteria_met jsonb;
-- Stage-1 keyword score (criteria terms; title hits count double). Decides which papers the
-- LLM judges, and breaks ties in the ranking.
ALTER TABLE claim_papers ADD COLUMN IF NOT EXISTS prefilter_score int;
ALTER TABLE claim_papers ADD COLUMN IF NOT EXISTS study_type text
    CHECK (study_type IN ('meta_analysis', 'rct', 'review', 'other'));
-- The phrase from the title/abstract the model quoted to justify study_type.
ALTER TABLE claim_papers ADD COLUMN IF NOT EXISTS study_type_evidence text;

-- Evidence extraction (`liftlab extract`): one row per run of the extractor on a claim–paper link.
-- The owner's reviewed values live in evals/extractions/<claim>.yaml, not here.
CREATE TABLE IF NOT EXISTS extractions (
    id               bigserial PRIMARY KEY,
    claim_id         text   NOT NULL,
    paper_id         bigint NOT NULL,
    model            text   NOT NULL,
    prompt_version   text   NOT NULL,
    abstract_source  text   NOT NULL CHECK (abstract_source IN ('stored', 'pubmed')),
    abstract_sha     text   NOT NULL,   -- sha256 of the abstract the quotes were checked against
    raw              jsonb  NOT NULL,   -- each call's unedited output, keyed by call name
    created_at       timestamptz NOT NULL DEFAULT now(),
    FOREIGN KEY (claim_id, paper_id) REFERENCES claim_papers (claim_id, paper_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS extractions_link_idx ON extractions (claim_id, paper_id, created_at);

-- One row per extracted field. A value is kept only with a quote found verbatim in the abstract;
-- otherwise value is '' and dropped_reason says why (the model's value stays in extractions.raw).
CREATE TABLE IF NOT EXISTS extraction_fields (
    extraction_id   bigint NOT NULL REFERENCES extractions (id) ON DELETE CASCADE,
    field           text   NOT NULL,
    value           text   NOT NULL DEFAULT '',   -- '' = not reported
    quote           text   NOT NULL DEFAULT '',
    dropped_reason  text,   -- why a value was removed; allowed values: constraint below
    PRIMARY KEY (extraction_id, field)
);
-- Re-created on every init-db, so the allowed reasons can grow (extract-v3 added the last two).
ALTER TABLE extraction_fields DROP CONSTRAINT IF EXISTS extraction_fields_dropped_reason_check;
ALTER TABLE extraction_fields ADD CONSTRAINT extraction_fields_dropped_reason_check CHECK (dropped_reason IN (
    'no_quote', 'quote_not_verbatim', 'invalid_value', 'number_not_in_sentence', 'verifier_rejected'));
