# LiftLab

A personal evidence engine for lifting and nutrition. The owner writes down claims they
believe (e.g. "N13: You don't need a bulk to build muscle"); an AI research pipeline finds
and summarizes the scientific evidence for each; the owner reviews and approves it.
Nothing AI-produced is treated as final until a human approves it.

## Stack
- Python ≥3.12, managed with `uv`. Deps kept minimal: `psycopg` (v3), `httpx`.
- Postgres 18 in Docker (`docker-compose.yml`), host port **5433**.
- Local LLM via Ollama (default model `qwen2.5:7b`).
- Paper sources: OpenAlex and PubMed E-utilities (free, no key).

## Layout
- `db/schema.sql`: the whole schema; idempotent, applied by `python -m liftlab init-db`.
  When a change can't be expressed idempotently, switch to numbered migrations.
- `data/claims.toml`: source of truth for claim *text*. `seed` upserts it but never
  touches `status` or pipeline output, which the DB owns.
- `liftlab/llm.py`: **the only module that talks to an LLM.** Everything else uses
  `get_client()` + `complete` / `complete_json`. To add a paid API, add a class there.
- `liftlab/sources.py`: OpenAlex/PubMed clients returning `Paper` records.
- `liftlab/search.py`: `search` command: LLM queries → fetch → dedupe → save → relevance.
- `liftlab/cli.py`: argparse entry point (`python -m liftlab <command>`).

## Data model
- `claims`: id `T#`/`N#`/`S#` (training/nutrition/supplements), statement, reasoning
  (owner's own words), initial_read (supported/mixed/unsupported/unclear), initial_note,
  status (draft → researching → in_review → approved, or archived).
- `papers`: deduped by DOI (case-insensitive unique), then PMID, then OpenAlex id.
- `claim_papers`: link + relevance (0–1) + reason, stance, extracted study fields,
  AI summary, review_status, and which `model` produced the AI fields.
- `search_runs`: queries used per search, for reproducibility and the future watcher.

## Roadmap
1. ✅ Schema, seed, docker.
2. ✅ Paper search + relevance screening (`python -m liftlab search <id>`).
3. Evidence extraction: stance, study design, sample size, trained/untrained, duration,
   main finding, summary per claim–paper link.
4. Human review flow (approve/reject links, approve claims).
5. Evidence scoring per claim.
6. Weekly watcher for new papers on existing claims.
7. Public website, one page per approved claim.

## Known issues
- qwen2.5:7b relevance scores cluster near rubric anchors and over-rate topical but
  off-question papers. A bigger model (via `llm.py`) should help; scores are for
  screening, not ranking precision.

## Conventions
- Run Postgres with `docker compose up -d --wait`; tests/dev assume the default
  `DATABASE_URL` in `liftlab/config.py` unless overridden.
- Keep LLM prompts and JSON schemas next to the code that uses them.
- Be polite to free APIs: NCBI ≤3 req/s; set `LIFTLAB_CONTACT_EMAIL` for both.
