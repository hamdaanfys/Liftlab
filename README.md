# LiftLab

A personal evidence engine for lifting and nutrition claims. See `CLAUDE.md` for the
full picture and roadmap, and [`RESULTS.md`](RESULTS.md) for how the search pipeline
was evaluated and what each change did.

## Requirements
- Docker
- [uv](https://docs.astral.sh/uv/)
- [Ollama](https://ollama.com) running locally with the model pulled: `ollama pull qwen2.5:7b`

## Setup

```sh
uv sync                              # install Python deps
docker compose up -d --wait          # start Postgres on localhost:5433
uv run python -m liftlab init-db     # create tables (safe to re-run)
uv run python -m liftlab seed        # load claims from data/claims.toml (safe to re-run)
```

## Usage

```sh
uv run python -m liftlab search N13      # find papers, rate relevance, print top 10
uv run python -m liftlab top N13 -n 20   # show top papers again without searching
```

`search` options: `--per-query N` (results per query per source, default 10),
`--top N`, `--rerate` (re-score papers that already have a relevance score), `--fresh`
(drop unreviewed links first), `--no-chain`, `--resume` (finish an interrupted run: judge only
the papers not yet judged, without new queries or chaining).
A run on one claim takes ~40 minutes with qwen2.5:7b (two LLM calls for each of up to 150
papers); most of that is relevance rating.

## Measuring pipeline changes

```sh
caffeinate -i scripts/measure.sh N13 <tag> "<eval label>" [search args]   # fresh search + eval
caffeinate -i scripts/measure_resume.sh N13 <tag> "<eval label>"          # finish an interrupted run
uv run python -m liftlab eval history N13                                 # compare saved evals
uv run python -m liftlab eval label N13                                   # label new top-10 papers
```

Precision@10 needs every top-10 paper to be gold or labeled. `eval label` asks only about
unlabeled ones and saves answers to `evals/labels/<claim>.yaml`, so later runs reuse them.

Each run unloads the Ollama model first (its prompt cache grows across runs), records runtime
and the Ollama runner's peak memory, and writes logs to `evals/runs/` (git-ignored). Eval
results are saved to `evals/results/`.

## Configuration

Copy `.env.example` to `.env` (git-ignored) or set environment variables; real environment
variables take precedence over `.env`:

| variable | default |
|---|---|
| `DATABASE_URL` | `postgresql://liftlab:liftlab@localhost:5433/liftlab` |
| `LIFTLAB_DB_PORT` | `5433` (host port docker compose publishes) |
| `OLLAMA_URL` | `http://localhost:11434` |
| `LIFTLAB_LLM_MODEL` | `qwen2.5:7b` |
| `LIFTLAB_OPENALEX_API_KEY` | unset. Free OpenAlex key, sent as `api_key` on every OpenAlex request; required for citation chaining past 200 results |
| `LIFTLAB_CONTACT_EMAIL` | unset. Recommended: sent to OpenAlex/PubMed as a courtesy |

## Inspecting the data

```sh
docker compose exec db psql -U liftlab
```

To wipe everything and start over: `docker compose down -v`.
