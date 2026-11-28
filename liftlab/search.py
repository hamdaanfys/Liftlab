"""`liftlab search <claim>`: find candidate papers for a claim and screen them for relevance."""

import re
import resource
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import psycopg

from liftlab.db import connect
from liftlab.llm import LLMClient, complete_json, get_client
from liftlab.sources import (SOURCES, Paper, fetch_pubmed, lookup_openalex_doi, openalex_citing,
                             openalex_references, pubmed_ids_for_dois)

QUERY_SYSTEM = """You are a research librarian for exercise science and nutrition.
You plan literature searches in PubMed and OpenAlex that find the strongest studies on a claim.

First break the claim into the 2-4 distinct sub-questions a researcher would test separately.
Vary the conditions the claim depends on (e.g. different doses or levels of the intervention,
different populations such as trained vs. untrained), so that each sub-question would be answered
by a different set of studies. For each sub-question write two queries:
  - broad: 2-4 keywords, the general topic only (finds reviews and many studies)
  - specific: 5-9 keywords naming the exact comparison, population, or outcome
Use standard scientific terminology and spell it correctly. Standard terms in this field include:
energy deficit, energy surplus, energy balance, body recomposition, fat-free mass, lean body mass,
muscle protein synthesis, training volume, training frequency, proximity to failure, repetition
range, one-repetition maximum, rest interval, periodization, trained vs. untrained participants.
Queries are keyword phrases, not questions, using the terms researchers actually use.
Aim to surface evidence both FOR and AGAINST the claim.{context}

Example. Claim: "Training each muscle 3x/week beats 2x"
  sub-question: Does higher frequency increase hypertrophy when weekly volume is equal?
    broad: resistance training frequency hypertrophy
    specific: volume-equated resistance training frequency muscle hypertrophy meta-analysis
  sub-question: Does training frequency affect strength gains?
    broad: resistance training frequency strength
    specific: weekly training frequency maximal strength gains resistance-trained"""

LIFTING_CONTEXT = """
Every query must include resistance-training context: one of "resistance training",
"resistance-trained", "hypertrophy", "lean mass", or "strength training"."""

# Any of these in a query counts as resistance-training context.
CONTEXT_RE = re.compile(r"resistance[- ]?(training|trained|exercise)|hypertroph|lean (body )?mass|fat-free mass|"
                        r"strength training|weight training|weightlifting|powerlifting", re.I)

QUERY_SCHEMA = {
    "type": "object",
    "properties": {"subquestions": {
        "type": "array", "minItems": 2, "maxItems": 4,
        "items": {
            "type": "object",
            "properties": {"question": {"type": "string"}, "broad": {"type": "string"},
                           "specific": {"type": "string"}},
            "required": ["question", "broad", "specific"],
        },
    }},
    "required": ["subquestions"],
}

RELEVANCE_SYSTEM = """You screen scientific papers for an evidence review.
Score how useful a paper is as evidence about a specific claim, from 0 to 100.
A paper that CONTRADICTS the claim is just as relevant as one that supports it.
  90-100  directly tests the claim's exact question; meta-analyses/systematic reviews of it score highest
  65-89   tests a closely related question; findings clearly bear on the claim
  35-64   indirectly related (adjacent population, outcome, or intervention)
  10-34   same general topic, but says little about the claim
  0-9     unrelated
Use the full range and any integer, not just round numbers. First write a one-line reason
(max ~25 words) naming what the paper studied, then give the score."""

RELEVANCE_SCHEMA = {
    "type": "object",
    "properties": {"reason": {"type": "string"}, "score": {"type": "integer"}},
    "required": ["reason", "score"],
}


def generate_queries(llm: LLMClient, claim: dict, log=print) -> list[str]:
    system = QUERY_SYSTEM.format(context=LIFTING_CONTEXT if claim["lifting_context"] else "")
    prompt = f"Claim: {claim['statement']}\n"
    if claim.get("initial_note"):
        prompt += f"Background (a first-pass take, may be wrong): {claim['initial_note']}\n"
    prompt += "\nBreak it into sub-questions and write a broad and a specific query for each."
    subqs = complete_json(llm, prompt, QUERY_SCHEMA, system=system)["subquestions"]

    seen, out = set(), []
    log("Sub-questions:")
    for sq in subqs:
        log(f"  ? {sq['question']}")
        for q in (sq["broad"].strip(), sq["specific"].strip()):
            if claim["lifting_context"] and q and not CONTEXT_RE.search(q):
                q += " resistance training"  # the model doesn't always follow the rule
            if q and q.lower() not in seen:
                seen.add(q.lower())
                out.append(q)
    if len(out) < 3:
        raise RuntimeError(f"LLM returned too few queries: {subqs!r}")
    return out


# ── dedupe ──────────────────────────────────────────────────────────────────

def _title_key(title: str) -> str:
    return re.sub(r"[^a-z0-9]", "", title.lower())


def _merge(into: Paper, other: Paper) -> None:
    for f in ("doi", "pmid", "openalex_id", "year", "journal", "url"):
        if getattr(into, f) is None:
            setattr(into, f, getattr(other, f))
    if other.abstract and len(other.abstract) > len(into.abstract or ""):
        into.abstract = other.abstract
    if not into.authors:
        into.authors = other.authors


def dedupe(papers: list[Paper]) -> list[tuple[Paper, set[str]]]:
    """Merge records of the same paper (matched by DOI, then PMID, then title)."""
    merged: list[tuple[Paper, set[str]]] = []
    index: dict[str, int] = {}
    for p in papers:
        keys = [k for k in (p.doi and f"doi:{p.doi}", p.pmid and f"pmid:{p.pmid}",
                            f"title:{_title_key(p.title)}") if k]
        hit = next((index[k] for k in keys if k in index), None)
        if hit is None:
            hit = len(merged)
            merged.append((p, {p.source}))
        else:
            _merge(merged[hit][0], p)
            merged[hit][1].add(p.source)
        base = merged[hit][0]
        for k in (base.doi and f"doi:{base.doi}", base.pmid and f"pmid:{base.pmid}",
                  f"title:{_title_key(base.title)}"):
            if k:
                index[k] = hit
    return merged


def backfill_abstracts(papers: list[tuple[Paper, set[str]]], log=print) -> list[tuple[Paper, set[str]]]:
    """Fill missing abstracts from PubMed (by PMID, else DOI); drop papers with no abstract anywhere."""
    missing = [p for p, _ in papers if not p.abstract]
    if not missing:
        return papers
    pmids = {p.pmid for p in missing if p.pmid}
    try:
        pmids |= set(pubmed_ids_for_dois([p.doi for p in missing if p.doi and not p.pmid]))
        found = fetch_pubmed(sorted(pmids)) if pmids else []
    except Exception as e:
        log(f"  ! PubMed abstract backfill failed: {e}")
        found = []
    by_pmid = {f.pmid: f for f in found if f.abstract}
    by_doi = {f.doi: f for f in found if f.abstract and f.doi}
    filled = 0
    for p in missing:
        match = by_pmid.get(p.pmid) or by_doi.get(p.doi)
        if match:
            p.abstract, p.pmid = match.abstract, p.pmid or match.pmid
            filled += 1
    kept = [(p, srcs) for p, srcs in papers if p.abstract]
    log(f"  {len(missing)} without abstract: {filled} backfilled from PubMed, {len(papers) - len(kept)} dropped")
    return kept


# ── persistence ─────────────────────────────────────────────────────────────

def save_paper(conn: psycopg.Connection, p: Paper, sources: set[str]) -> int:
    existing = conn.execute(
        """SELECT id FROM papers
           WHERE (%(doi)s::text IS NOT NULL AND lower(doi) = %(doi)s)
              OR (%(pmid)s::text IS NOT NULL AND pmid = %(pmid)s)
              OR (%(oa)s::text IS NOT NULL AND openalex_id = %(oa)s)
           ORDER BY id LIMIT 1""",
        {"doi": p.doi, "pmid": p.pmid, "oa": p.openalex_id},
    ).fetchone()
    params = {
        "doi": p.doi, "pmid": p.pmid, "oa": p.openalex_id, "title": p.title, "year": p.year,
        "abstract": p.abstract, "journal": p.journal, "authors": p.authors or None,
        "url": p.url, "sources": sorted(sources),
    }
    if existing:
        conn.execute(
            """UPDATE papers SET
                   doi = COALESCE(doi, %(doi)s), pmid = COALESCE(pmid, %(pmid)s),
                   openalex_id = COALESCE(openalex_id, %(oa)s), year = COALESCE(year, %(year)s),
                   abstract = CASE WHEN length(coalesce(%(abstract)s, '')) > length(coalesce(abstract, ''))
                                   THEN %(abstract)s ELSE abstract END,
                   journal = COALESCE(journal, %(journal)s), authors = COALESCE(authors, %(authors)s),
                   url = COALESCE(url, %(url)s),
                   sources = ARRAY(SELECT DISTINCT unnest(sources || %(sources)s::text[]) ORDER BY 1)
               WHERE id = %(id)s""",
            {**params, "id": existing["id"]},
        )
        return existing["id"]
    return conn.execute(
        """INSERT INTO papers (doi, pmid, openalex_id, title, year, abstract, journal, authors, url, sources)
           VALUES (%(doi)s, %(pmid)s, %(oa)s, %(title)s, %(year)s, %(abstract)s, %(journal)s,
                   %(authors)s, %(url)s, %(sources)s)
           RETURNING id""",
        params,
    ).fetchone()["id"]


# ── relevance ───────────────────────────────────────────────────────────────

def rate_relevance(llm: LLMClient, claim: dict, paper: dict) -> tuple[float, str]:
    abstract = (paper["abstract"] or "(no abstract available; judge from the title)")[:4000]
    prompt = (
        f"Claim: {claim['statement']}\n\n"
        f"Paper title: {paper['title']}\n"
        f"Year: {paper['year'] or 'unknown'}\n"
        f"Abstract: {abstract}"
    )
    out = complete_json(llm, prompt, RELEVANCE_SCHEMA, system=RELEVANCE_SYSTEM)
    score = round(min(100, max(0, int(out["score"]))) / 100, 2)
    return score, out["reason"].strip()


# ── command ─────────────────────────────────────────────────────────────────

RATING_WORKERS = 4  # concurrent LLM requests; ~2x throughput on a local Ollama


def link_papers(conn: psycopg.Connection, claim_id: str, run_id: int,
                papers: list[tuple[Paper, set[str]]], log=print, found_via: str = "search") -> int:
    new_links = 0
    for p, srcs in papers:
        try:
            with conn.transaction():
                paper_id = save_paper(conn, p, srcs)
                cur = conn.execute(
                    """INSERT INTO claim_papers (claim_id, paper_id, search_run_id, found_via)
                       VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                    (claim_id, paper_id, run_id, found_via),
                )
                new_links += cur.rowcount
        except psycopg.errors.UniqueViolation as e:
            # Two existing rows hold this paper's DOI and PMID separately; skip rather than guess.
            log(f"  ! skipped {p.title[:60]!r}: {e.diag.message_primary}")
    conn.commit()
    return new_links


def rate_links(conn: psycopg.Connection, llm: LLMClient, claim: dict, rerate: bool = False, log=print) -> None:
    to_rate = conn.execute(
        f"""SELECT p.id, p.title, p.year, p.abstract FROM claim_papers cp
            JOIN papers p ON p.id = cp.paper_id
            WHERE cp.claim_id = %s {'' if rerate else 'AND cp.relevance IS NULL'}
            ORDER BY p.id""",
        (claim["id"],),
    ).fetchall()
    log(f"Rating relevance of {len(to_rate)} papers with {llm.model}…")
    # LLM calls run in threads; all DB writes stay on this thread.
    with ThreadPoolExecutor(RATING_WORKERS) as pool:
        futures = {pool.submit(rate_relevance, llm, claim, paper): paper for paper in to_rate}
        for i, fut in enumerate(as_completed(futures), 1):
            paper = futures[fut]
            try:
                score, reason = fut.result()
            except Exception as e:
                log(f"  ! could not rate paper {paper['id']}: {e}")
                continue
            conn.execute(
                """UPDATE claim_papers SET relevance = %s, relevance_reason = %s, model = %s
                   WHERE claim_id = %s AND paper_id = %s""",
                (score, reason, llm.model, claim["id"], paper["id"]),
            )
            conn.commit()
            if i % 25 == 0 or i == len(to_rate):
                log(f"  {i}/{len(to_rate)}")


CHAIN_MIN_RELEVANCE = 0.8
CHAIN_MAX_CITING = 50  # per seed; references are taken in full (up to 300)
REVIEW_RE = re.compile(r"meta-?analy|systematic(ally)? review|umbrella review|\breview\b|position stand", re.I)
OPENALEX_CONTEXT_SEARCH = ('"resistance training" OR "resistance trained" OR hypertrophy OR "lean mass" '
                           'OR "strength training"')


def chain_citations(conn: psycopg.Connection, claim: dict, run_id: int, log=print) -> None:
    """Add the references and citers of every highly relevant review found by the search."""
    candidates = conn.execute(
        """SELECT p.id, p.doi, p.openalex_id, p.title, p.abstract, cp.relevance
           FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
           WHERE cp.claim_id = %s AND cp.found_via = 'search' AND cp.relevance >= %s
           ORDER BY cp.relevance DESC""",
        (claim["id"], CHAIN_MIN_RELEVANCE),
    ).fetchall()
    seeds = []
    for c in candidates:
        oa_id, oa_type = c["openalex_id"], None
        if c["doi"]:
            try:
                info = lookup_openalex_doi(c["doi"])
                if info:
                    oa_id, oa_type = info["id"], info["type"]
            except Exception as e:
                log(f"  ! OpenAlex lookup failed for {c['doi']}: {e}")
        # OpenAlex types many reviews as plain "article", so also check the text.
        if oa_id and (oa_type == "review" or REVIEW_RE.search(f"{c['title']} {c['abstract'] or ''}")):
            seeds.append({**c, "openalex_id": oa_id})
    log(f"\nCitation chaining from {len(seeds)} reviews rated ≥ {CHAIN_MIN_RELEVANCE}:")

    linked = conn.execute(
        """SELECT lower(p.doi) AS doi, p.openalex_id FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
           WHERE cp.claim_id = %s""", (claim["id"],)).fetchall()
    known = {r["doi"] for r in linked if r["doi"]} | {r["openalex_id"] for r in linked if r["openalex_id"]}
    search = OPENALEX_CONTEXT_SEARCH if claim["lifting_context"] else None

    gathered: dict[str, list[Paper]] = {"references": [], "cited_by": []}
    for seed in seeds:
        try:
            refs = openalex_references(seed["openalex_id"])
            cites = openalex_citing(seed["openalex_id"], search=search, limit=CHAIN_MAX_CITING)
        except Exception as e:
            log(f"  ! chaining failed for {seed['title'][:60]!r}: {e}")
            continue
        log(f"  {len(refs):>3} refs, {len(cites):>3} citers · [{seed['relevance']:.2f}] {seed['title'][:70]}")
        gathered["references"] += refs
        gathered["cited_by"] += cites

    for via, raw in gathered.items():
        new = [p for p in raw if p.doi not in known and p.openalex_id not in known]
        papers = backfill_abstracts(dedupe(new), log)
        n = link_papers(conn, claim["id"], run_id, papers, log, found_via=via)
        log(f"  {via}: {len(raw)} records → {n} new papers linked")
        known |= {p.doi for p, _ in papers if p.doi} | {p.openalex_id for p, _ in papers if p.openalex_id}


def run_search(claim_id: str, per_query: int = 20, rerate: bool = False, fresh: bool = False,
               chain: bool = True, log=print) -> None:
    started = time.monotonic()
    llm = get_client()
    with connect() as conn:
        claim = conn.execute("SELECT * FROM claims WHERE id = %s", (claim_id,)).fetchone()
        if not claim:
            raise SystemExit(f"No claim with id {claim_id!r}. Did you run `python -m liftlab seed`?")
        log(f"{claim['id']}: {claim['statement']}\n")

        if fresh:
            n = conn.execute(
                "DELETE FROM claim_papers WHERE claim_id = %s AND review_status = 'pending'", (claim_id,)
            ).rowcount
            conn.commit()
            log(f"--fresh: removed {n} unreviewed links\n")

        queries = generate_queries(llm, claim, log)
        log("Queries:")
        for q in queries:
            log(f"  • {q}")

        raw: list[Paper] = []
        for q in queries:
            for name, search in SOURCES.items():
                try:
                    hits = search(q, per_query)
                except Exception as e:  # one flaky API shouldn't sink the run
                    log(f"  ! {name} failed for {q!r}: {e}")
                    continue
                raw.extend(hits)
        papers = dedupe(raw)
        log(f"\nFetched {len(raw)} records → {len(papers)} unique papers")
        papers = backfill_abstracts(papers, log)

        run_id = conn.execute(
            "INSERT INTO search_runs (claim_id, queries, model, per_query) VALUES (%s, %s, %s, %s) RETURNING id",
            (claim_id, queries, llm.model, per_query),
        ).fetchone()["id"]
        log(f"Linked {link_papers(conn, claim_id, run_id, papers, log)} new papers to {claim_id}\n")
        conn.execute(
            "UPDATE claims SET status = 'researching', updated_at = now() WHERE id = %s AND status = 'draft'",
            (claim_id,),
        )
        rate_links(conn, llm, claim, rerate, log)
        if chain:
            chain_citations(conn, claim, run_id, log)
            rate_links(conn, llm, claim, log=log)

        n_linked = conn.execute("SELECT count(*) AS n FROM claim_papers WHERE claim_id = %s",
                                (claim_id,)).fetchone()["n"]
        duration = time.monotonic() - started
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes on macOS, KiB on Linux
        peak_mb = rss / 2**20 if sys.platform == "darwin" else rss / 2**10
        conn.execute("UPDATE search_runs SET n_found = %s, duration_s = %s, peak_rss_mb = %s WHERE id = %s",
                     (n_linked, round(duration, 1), round(peak_mb), run_id))
        conn.commit()
        log(f"\nDone in {duration / 60:.1f} min · {n_linked} candidate papers linked to {claim_id}")


def top_papers(claim_id: str, limit: int = 10) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """SELECT cp.relevance, cp.relevance_reason, p.title, p.year, p.doi, p.journal, p.sources
               FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
               WHERE cp.claim_id = %s AND cp.relevance IS NOT NULL
               ORDER BY cp.relevance DESC, p.year DESC NULLS LAST
               LIMIT %s""",
            (claim_id, limit),
        ).fetchall()
