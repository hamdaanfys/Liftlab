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
- `liftlab/extract.py`: `extract` command: four small LLM calls per paper; a field keeps its value
  only if its quote is verbatim in the abstract. `PROMPT_VERSION` must be bumped on any prompt change.
- `liftlab/review.py`: `review` command; stance is asked blind (owner first, then the model's answer).
- `evals/extractions/<claim>.yaml`: the owner's reviewed extraction values (ground truth) and the
  claim's stance rule. `eval extract <claim...>` scores the latest extraction against it.
- `liftlab/score.py`: `score` command; a verdict per claim from the reviewed truth files (Beta model,
  no LLM). Every weight and threshold is in `data/scoring.toml`; bump its `version` on any change.
  Writes `site/data/claims/<claim>.json` for the website. `eval verdicts` compares the verdicts with
  the owner's expected ones in `evals/verdicts.yaml`.
- `data/paper_overrides.yaml`: manual paper-metadata fixes (title/year/journal) applied to claim output.
- `site/`: the public website (Next.js, static export; Vercel project with Root Directory = `site`).
  Reads `site/data/claims/*.json` (from `score`) and `site/data/diary/<ID>.md` (the owner's "My take")
  at build time. Methods-page numbers live in `site/content/results.ts`, copied from RESULTS.md: keep in sync.
  `cd site && npm run build` must pass before pushing site changes.
- `liftlab/cli.py`: argparse entry point (`python -m liftlab <command>`).

## Data model
- `claims`: id `T#`/`N#`/`S#` (training/nutrition/supplements), statement, reasoning
  (owner's own words), initial_read (supported/mixed/unsupported/unclear), initial_note,
  status (draft → researching → in_review → approved, or archived).
- `papers`: deduped by DOI (case-insensitive unique), then PMID, then OpenAlex id.
- `claim_papers`: link + relevance (0–1) + reason, stance, extracted study fields,
  AI summary, review_status, and which `model` produced the AI fields.
- `search_runs`: queries used per search, for reproducibility and the future watcher.
- `extractions` + `extraction_fields`: one row per extractor run per claim–paper link (model,
  prompt_version, abstract hash, raw output) and one per field (value, quote, dropped_reason).
  The older extraction columns on `claim_papers` are unused.

## Roadmap
1. ✅ Schema, seed, docker.
2. ✅ Paper search + relevance screening (`python -m liftlab search <id>`).
3. ✅ Evidence extraction (frozen at extract-v2; held-out test on T3 done): stance, study design, sample size,
   trained/untrained, duration, main finding per claim–paper link.
4. Human review flow (approve/reject links, approve claims).
5. (score-v1 on the gold papers) Evidence scoring per claim (`python -m liftlab score <id>`).
6. Weekly watcher for new papers on existing claims.
7. (first version in `site/`) Public website, one page per approved claim.

## Known issues
- qwen2.5:7b relevance scores cluster near rubric anchors and over-rate topical but
  off-question papers. A bigger model (via `llm.py`) should help; scores are for
  screening, not ranking precision.

## Search setup: frozen on N13 (2026-11-29)
N13 was the development claim for the search pipeline (changes 1–7, `eval history N13`).
The setup is now frozen at commit c04935b (change 7): qwen2.5:7b; change 5's criteria prompt
plus a separate study-type call; keyword pre-filter with `LLM_BUDGET` 150 / `SEARCH_BUDGET` 100;
citation chaining from reviews meeting all criteria; N13's four criteria in `data/claims.toml`.
Result: recall 5/5, @10 2/5, P@10 8/10, mean rank 33.0, ~40 min per run.
- No more tuning on N13: don't change the pipeline, N13's criteria or its gold/labels files
  to improve N13's numbers. Its results are now in-sample, so they no longer measure gains.
- Future search changes are developed and judged on other claims. Re-run N13 only as a
  regression check, and report its numbers without acting on them.

## Extraction: frozen at extract-v2 (tag `extract-frozen`, 2026-12-01)
The 10 gold papers of N13 and T2 are the extraction dev set (RESULTS.md). Extraction is frozen at
extract-v2 (sentence selection; two-step stance), chosen over v3 by a rule set before the v3 run.
- Don't change extraction prompts, the sentence splitter or the truth files before the held-out
  test. The held-out claim's stance rule and truth file must exist before its extraction runs.
- conditions_compared, outcome_measure and main_finding are not scored from v2 onward.

## Conventions
- Run Postgres with `docker compose up -d --wait`; tests/dev assume the default
  `DATABASE_URL` in `liftlab/config.py` unless overridden.
- Keep LLM prompts and JSON schemas next to the code that uses them.
- Be polite to free APIs: NCBI ≤3 req/s; set `LIFTLAB_CONTACT_EMAIL` for both.
