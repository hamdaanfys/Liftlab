"""`liftlab search <claim>`: find candidate papers for a claim and screen them for relevance."""

import json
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
You write search queries for PubMed and OpenAlex that find the strongest studies on a claim.
Queries are short keyword phrases (3-8 words) using the terms researchers actually use
(e.g. "resistance training", "hypertrophy", "energy deficit", "lean mass"), not questions.
Cover different angles of the claim and aim to surface evidence both FOR and AGAINST it.
Favor wording that will find meta-analyses, systematic reviews, and controlled trials.

Translate casual gym language into research vocabulary: a cut or calorie deficit is an
"energy deficit"; a bulk or calorie surplus is an "energy surplus"; eating at maintenance is
"energy balance"; experienced lifters are "resistance-trained" individuals; a recomp is
"body recomposition"; muscle growth is "hypertrophy" or "lean mass" gain.{context}"""

LIFTING_CONTEXT = """
Every query must include resistance-training context: one of "resistance training",
"resistance-trained", "hypertrophy", "lean mass", or "strength training"."""

# Any of these in a query counts as resistance-training context.
CONTEXT_RE = re.compile(r"resistance[- ]?(training|trained|exercise)|hypertroph|lean (body )?mass|fat-free mass|"
                        r"strength training|weight training|weightlifting|powerlifting", re.I)

QUERY_SCHEMA = {
    "type": "object",
    "properties": {"queries": {"type": "array", "items": {"type": "string"}, "minItems": 3, "maxItems": 5}},
    "required": ["queries"],
}

# Casual ↔ research wording: (casual pattern, research term, casual phrase for the reverse twin).
# A query using either side also gets a twin using the other, so we match papers written
# either way; entries without a casual phrase only translate casual → research.
TERM_TWINS = [
    (r"\bcalori(e|c) deficit", "energy deficit", "calorie deficit"),
    (r"\bcalori(e|c) surplus", "energy surplus", "calorie surplus"),
    (r"\bcalori(e|c) (balance|maintenance)|\bmaintenance calories", "energy balance", None),
    (r"\bbulk(ing)?\b", "energy surplus", None),
    (r"\bcut(ting)?\b", "energy deficit", None),
    (r"\brecomp\b", "body recomposition", None),
    (r"\b(trained|experienced) lifters\b", "resistance-trained individuals", None),
]


def add_term_twins(queries: list[str]) -> list[str]:
    out = list(queries)
    for q in queries:
        for casual, research, casual_phrase in TERM_TWINS:
            if re.search(casual, q, re.I):
                out.append(re.sub(casual, research, q, flags=re.I))
            elif casual_phrase and research in q.lower():
                out.append(re.sub(research, casual_phrase, q, flags=re.I))
    return out


def generate_queries(llm: LLMClient, claim: dict, log=print) -> list[str]:
    system = QUERY_SYSTEM.format(context=LIFTING_CONTEXT if claim["lifting_context"] else "")
    prompt = f"Claim: {claim['statement']}\n"
    if claim.get("initial_note"):
        prompt += f"Background (a first-pass take, may be wrong): {claim['initial_note']}\n"
    prompt += "\nWrite 3 to 5 search queries."
    queries = complete_json(llm, prompt, QUERY_SCHEMA, system=system)["queries"][:5]
    seen, out = set(), []
    for q in add_term_twins([q.strip() for q in queries if q.strip()]):
        if claim["lifting_context"] and not CONTEXT_RE.search(q):
            q += " resistance training"  # the model doesn't always follow the rule
        if q.lower() not in seen:
            seen.add(q.lower())
            out.append(q)
    if len(out) < 3:
        raise RuntimeError(f"LLM returned too few queries: {queries!r}")
    return out


# ── criteria + structured judgment ───────────────────────────────────────────

CRITERIA_SYSTEM = """You plan an evidence review in exercise science and nutrition.
List the 2-4 conditions a study must meet to be direct evidence on the claim. Each is a
yes/no question about what the study does (population/intervention, exposure, outcome),
with 5-12 short keywords or word prefixes that would appear in such a study's title."""

CRITERIA_SCHEMA = {
    "type": "object",
    "properties": {"criteria": {
        "type": "array", "minItems": 2, "maxItems": 4,
        "items": {"type": "object",
                  "properties": {"name": {"type": "string"}, "question": {"type": "string"},
                                 "terms": {"type": "array", "items": {"type": "string"}}},
                  "required": ["name", "question", "terms"]},
    }},
    "required": ["criteria"],
}

# The criteria call is change 5's prompt unchanged. Its study_type is only a fallback: the
# separate study-type call below decides it. Adding the study-type instructions to this prompt
# made the 7B model stricter on the criteria (change 6), so they live in their own call.
JUDGE_SYSTEM = """You screen scientific papers for an evidence review. Answer from the title and
abstract only. Answer yes to a question only if the paper itself does it; a review or
meta-analysis counts if the studies it synthesizes do. When the abstract doesn't say, answer no.
Study type: meta_analysis (incl. systematic reviews with meta-analysis), rct (randomized or
controlled trial, incl. crossover), review (narrative or systematic review without meta-analysis),
other (observational, cross-sectional, commentary, protocol, ...).
First write a one-line reason (max ~25 words) naming what the paper studied."""

STUDY_TYPE_SYSTEM = """You classify the design of a scientific paper from its title and abstract.
First, in design_quote, copy word for word the sentence from the abstract (or the title) that
best shows the design; then choose the study_type that sentence supports. Read the methods, not
just the title: most trials say they were randomized only in the abstract.
- meta_analysis: statistically pools results from several studies ("meta-analysis",
  "meta-regression", "pooled", "random-effects model"), incl. systematic reviews that do so.
- rct: an intervention study in which participants were randomly assigned to groups or
  conditions ("randomized", "randomised", "randomly assigned", "randomly allocated",
  "randomized crossover"), whatever the title says.
- review: summarizes other studies without pooling them (narrative review, systematic review
  without meta-analysis, scoping review, position stand, "this review").
- other: everything else, e.g. original research without random assignment (observational,
  cohort, cross-sectional, single-group or non-randomized trials, acute lab studies, modeling
  studies), commentaries and protocols.
Examples:
- "Forty adults were randomly assigned to a high- or low-protein diet for 12 weeks" -> rct
- "Participants were randomised to training or a control condition" -> rct
- "Data from 25 trials were pooled using a random-effects model" -> meta_analysis
- "This narrative review summarizes the evidence on" -> review
- "We searched PubMed and describe the findings of 12 studies" (no pooling) -> review
- "We followed 300 adults for five years" -> other
- "Fifteen older adults completed a 10-week exercise program" (one group) -> other"""

STUDY_TYPES = ["meta_analysis", "rct", "review", "other"]


def claim_criteria(llm: LLMClient, claim: dict, log=print) -> list[dict]:
    if claim.get("criteria"):
        return claim["criteria"]
    prompt = f"Claim: {claim['statement']}\n"
    if claim.get("initial_note"):
        prompt += f"Background (a first-pass take, may be wrong): {claim['initial_note']}\n"
    criteria = complete_json(llm, prompt, CRITERIA_SCHEMA, system=CRITERIA_SYSTEM)["criteria"]
    for c in criteria:
        c["name"] = re.sub(r"\W+", "_", c["name"].lower()).strip("_") or "criterion"
    log("Drafted criteria (add `criteria` to data/claims.toml to fix them):")
    for c in criteria:
        log(f"  ? {c['question']}")
    return criteria


def judge_schema(criteria: list[dict]) -> dict:
    return {
        "type": "object",
        "properties": {
            "reason": {"type": "string"},
            **{c["name"]: {"type": "boolean"} for c in criteria},
            "study_type": {"type": "string", "enum": STUDY_TYPES},
        },
        "required": ["reason", *(c["name"] for c in criteria), "study_type"],
    }


STUDY_TYPE_SCHEMA = {
    "type": "object",
    "properties": {
        "design_quote": {"type": "string"},
        "study_type": {"type": "string", "enum": STUDY_TYPES},
    },
    "required": ["design_quote", "study_type"],
}


def judge_study_type(llm: LLMClient, paper: dict) -> dict:
    """{'study_type': str | None, 'type_evidence': str}; None if the answer isn't a known type."""
    abstract = (paper["abstract"] or "(no abstract available; judge from the title)")[:4000]
    prompt = (
        f"Paper title: {paper['title']}\n"
        f"Year: {paper['year'] or 'unknown'}\n"
        f"Abstract: {abstract}\n\n"
        "design_quote: copy the abstract's sentence that says how participants were assigned to "
        "groups, or how studies were combined. Not a label: the sentence itself."
    )
    out = complete_json(llm, prompt, STUDY_TYPE_SCHEMA, system=STUDY_TYPE_SYSTEM)
    return {"study_type": out.get("study_type") if out.get("study_type") in STUDY_TYPES else None,
            "type_evidence": out.get("design_quote", "").strip()}


def judge_paper(llm: LLMClient, claim: dict, criteria: list[dict], paper: dict) -> dict:
    """{'met': {criterion: bool}, 'study_type': str, 'type_evidence': str, 'reason': str}"""
    abstract = (paper["abstract"] or "(no abstract available; judge from the title)")[:4000]
    questions = "\n".join(f"- {c['name']}: {c['question']}" for c in criteria)
    prompt = (
        f"Claim under review: {claim['statement']}\n\n"
        f"Questions (answer each true/false):\n{questions}\n\n"
        f"Paper title: {paper['title']}\n"
        f"Year: {paper['year'] or 'unknown'}\n"
        f"Abstract: {abstract}"
    )
    out = complete_json(llm, prompt, judge_schema(criteria), system=JUDGE_SYSTEM)
    typed = judge_study_type(llm, paper)
    fallback = out.get("study_type") if out.get("study_type") in STUDY_TYPES else "other"
    return {"met": {c["name"]: bool(out.get(c["name"])) for c in criteria},
            "study_type": typed["study_type"] or fallback, "type_evidence": typed["type_evidence"],
            "reason": out["reason"].strip()}


# Ranking: papers meeting every criterion first (0.85-1.0), ordered by study type; partial
# matches below (< 0.8 for up to 4 criteria), ordered by how many criteria they meet.
TYPE_WEIGHT = {"meta_analysis": 3, "rct": 2, "review": 1, "other": 0}


def judgment_score(judgment: dict) -> float:
    met = judgment["met"]
    frac = sum(met.values()) / len(met) if met else 0
    return round(0.85 * frac + 0.15 * TYPE_WEIGHT[judgment["study_type"]] / 3, 2)


def title_matches(criteria: list[dict], title: str) -> int:
    """How many criteria have at least one keyword in the title."""
    t = title.lower()
    return sum(any(re.search(rf"\b{re.escape(term.lower())}", t) for term in c["terms"]) for c in criteria)


def prefilter_score(criteria: list[dict], title: str, abstract: str | None) -> int:
    """Cheap stage-1 relevance: criteria matched in the title (x2) plus in the abstract."""
    return 2 * title_matches(criteria, title) + title_matches(criteria, abstract or "")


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

# ── command ─────────────────────────────────────────────────────────────────

RATING_WORKERS = 4  # concurrent LLM requests; ~2x throughput on a local Ollama
LLM_BUDGET = 150     # papers judged by the LLM per run, chosen by the keyword pre-filter
SEARCH_BUDGET = 100  # of which at most this many from the search hits, leaving room for chaining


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


def rate_links(conn: psycopg.Connection, llm: LLMClient, claim: dict, criteria: list[dict],
               rerate: bool = False, limit: int | None = None, log=print) -> int:
    """Pre-filter unjudged links by keyword score, then judge the top `limit` with the LLM.

    Relevance is derived from the judgment. Returns how many papers were sent to the LLM.
    """
    candidates = conn.execute(
        f"""SELECT p.id, p.title, p.year, p.abstract FROM claim_papers cp
            JOIN papers p ON p.id = cp.paper_id
            WHERE cp.claim_id = %s {'' if rerate else 'AND cp.relevance IS NULL'}
            ORDER BY p.id""",
        (claim["id"],),
    ).fetchall()
    for c in candidates:
        c["prefilter"] = prefilter_score(criteria, c["title"], c["abstract"])
        conn.execute("UPDATE claim_papers SET prefilter_score = %s WHERE claim_id = %s AND paper_id = %s",
                     (c["prefilter"], claim["id"], c["id"]))
    conn.commit()
    candidates.sort(key=lambda c: (c["prefilter"], c["year"] or 0), reverse=True)
    to_rate = candidates if limit is None else candidates[:max(0, limit)]
    log(f"Pre-filter: judging the top {len(to_rate)} of {len(candidates)} unjudged papers "
        f"against {len(criteria)} criteria with {llm.model}…")
    # LLM calls run in threads; all DB writes stay on this thread.
    with ThreadPoolExecutor(RATING_WORKERS) as pool:
        futures = {pool.submit(judge_paper, llm, claim, criteria, paper): paper for paper in to_rate}
        for i, fut in enumerate(as_completed(futures), 1):
            paper = futures[fut]
            try:
                j = fut.result()
            except Exception as e:
                log(f"  ! could not judge paper {paper['id']}: {e}")
                continue
            conn.execute(
                """UPDATE claim_papers SET relevance = %s, relevance_reason = %s, criteria_met = %s,
                          study_type = %s, study_type_evidence = %s, model = %s
                   WHERE claim_id = %s AND paper_id = %s""",
                (judgment_score(j), j["reason"], json.dumps(j["met"]), j["study_type"], j["type_evidence"],
                 llm.model,
                 claim["id"], paper["id"]),
            )
            conn.commit()
            if i % 25 == 0 or i == len(to_rate):
                log(f"  {i}/{len(to_rate)}")
    return len(to_rate)


CHAIN_MIN_RELEVANCE = 0.8
CHAIN_PER_SEED = 50    # chained papers kept per seed, after the title pre-filter
CHAIN_MAX_CITING = 200  # citing papers fetched per seed before filtering
REVIEW_RE = re.compile(r"meta-?analy|systematic(ally)? review|umbrella review|\breview\b|position stand", re.I)
OPENALEX_CONTEXT_SEARCH = ('"resistance training" OR "resistance trained" OR hypertrophy OR "lean mass" '
                           'OR "strength training"')


def chain_citations(conn: psycopg.Connection, llm: LLMClient, claim: dict, criteria: list[dict],
                    run_id: int, log=print) -> None:
    """Add references and citers of highly relevant reviews that pass every criterion."""
    candidates = conn.execute(
        """SELECT p.id, p.doi, p.openalex_id, p.title, p.year, p.abstract, cp.relevance,
                  cp.criteria_met, cp.study_type
           FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
           WHERE cp.claim_id = %s AND cp.found_via = 'search' AND cp.relevance >= %s
           ORDER BY cp.relevance DESC""",
        (claim["id"], CHAIN_MIN_RELEVANCE),
    ).fetchall()
    seeds = []
    for c in candidates:
        if c["criteria_met"] is None:  # not judged yet: run the structured check now
            try:
                j = judge_paper(llm, claim, criteria, c)
            except Exception as e:
                log(f"  ! could not judge seed candidate {c['id']}: {e}")
                continue
            c["criteria_met"], c["study_type"] = j["met"], j["study_type"]
            conn.execute("UPDATE claim_papers SET criteria_met = %s, study_type = %s, study_type_evidence = %s "
                         "WHERE claim_id = %s AND paper_id = %s",
                         (json.dumps(j["met"]), j["study_type"], j["type_evidence"], claim["id"], c["id"]))
        is_review = c["study_type"] in ("meta_analysis", "review") or REVIEW_RE.search(
            f"{c['title']} {c['abstract'] or ''}")
        if not (is_review and all(c["criteria_met"].get(k["name"]) for k in criteria)):
            continue
        oa_id = c["openalex_id"]
        if c["doi"]:
            try:
                info = lookup_openalex_doi(c["doi"])
                oa_id = info["id"] if info else oa_id
            except Exception as e:
                log(f"  ! OpenAlex lookup failed for {c['doi']}: {e}")
        if oa_id:
            seeds.append({**c, "openalex_id": oa_id})
    conn.commit()
    log(f"\nCitation chaining from {len(seeds)} of {len(candidates)} candidates "
        f"(reviews rated ≥ {CHAIN_MIN_RELEVANCE} meeting all {len(criteria)} criteria):")

    linked = conn.execute(
        """SELECT lower(p.doi) AS doi, p.openalex_id FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
           WHERE cp.claim_id = %s""", (claim["id"],)).fetchall()
    known = {r["doi"] for r in linked if r["doi"]} | {r["openalex_id"] for r in linked if r["openalex_id"]}
    search = OPENALEX_CONTEXT_SEARCH if claim["lifting_context"] else None

    for seed in seeds:
        try:
            pool = [(p, "references") for p in openalex_references(seed["openalex_id"])]
            pool += [(p, "cited_by") for p in openalex_citing(seed["openalex_id"], search=search,
                                                              limit=CHAIN_MAX_CITING)]
        except Exception as e:
            log(f"  ! chaining failed for {seed['title'][:60]!r}: {e}")
            continue
        scored = []
        for p, via in pool:
            if p.doi in known or p.openalex_id in known:
                continue
            hits = title_matches(criteria, p.title)
            if hits:
                scored.append((hits, p.cited_by_count or 0, p, via))
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        kept, seen = [], set()
        for _, _, p, via in scored:
            key = p.doi or p.openalex_id
            if key not in seen:
                seen.add(key)
                kept.append((p, via))
            if len(kept) == CHAIN_PER_SEED:
                break
        added = 0
        for via in ("references", "cited_by"):
            papers = backfill_abstracts(dedupe([p for p, v in kept if v == via]), log=lambda *_: None)
            added += link_papers(conn, claim["id"], run_id, papers, log, found_via=via)
            known |= {p.doi for p, _ in papers if p.doi} | {p.openalex_id for p, _ in papers if p.openalex_id}
        log(f"  {len(pool):>3} cited/citing → {len(scored):>3} pass title filter → {added:>2} added · "
            f"{seed['title'][:60]}")


def run_search(claim_id: str, per_query: int = 10, rerate: bool = False, fresh: bool = False,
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
        criteria = claim_criteria(llm, claim, log)
        conn.execute("UPDATE search_runs SET criteria = %s WHERE id = %s", (json.dumps(criteria), run_id))
        judged = rate_links(conn, llm, claim, criteria, rerate, limit=SEARCH_BUDGET, log=log)
        if chain:
            chain_citations(conn, llm, claim, criteria, run_id, log)
            rate_links(conn, llm, claim, criteria, limit=LLM_BUDGET - judged, log=log)

        finish_run(conn, claim_id, run_id, time.monotonic() - started, log)


def finish_run(conn: psycopg.Connection, claim_id: str, run_id: int, elapsed: float, log=print) -> None:
    """Record the run's stats. n_found stays NULL until a run finishes, marking it resumable.

    Duration and peak memory add to any already stored from before a pause.
    """
    n_linked = conn.execute("SELECT count(*) AS n FROM claim_papers WHERE claim_id = %s",
                            (claim_id,)).fetchone()["n"]
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss  # bytes on macOS, KiB on Linux
    peak_mb = rss / 2**20 if sys.platform == "darwin" else rss / 2**10
    duration = conn.execute(
        """UPDATE search_runs SET n_found = %s, duration_s = round(coalesce(duration_s, 0) + %s::numeric, 1),
                  peak_rss_mb = greatest(peak_rss_mb, %s)
           WHERE id = %s RETURNING duration_s""",
        (n_linked, elapsed, round(peak_mb), run_id),
    ).fetchone()["duration_s"]
    conn.commit()
    log(f"\nDone in {float(duration) / 60:.1f} min · {n_linked} candidate papers linked to {claim_id}")


def resume_search(claim_id: str, log=print) -> None:
    """Finish an interrupted search run: judge the links still unjudged, then record stats.

    No new queries, fetching or chaining, so the candidate set stays what the run built.
    Assumes the run was interrupted after chaining (i.e. while judging). Stays within the
    run's LLM budget.
    """
    started = time.monotonic()
    llm = get_client()
    with connect() as conn:
        claim = conn.execute("SELECT * FROM claims WHERE id = %s", (claim_id,)).fetchone()
        run = conn.execute("SELECT * FROM search_runs WHERE claim_id = %s ORDER BY id DESC LIMIT 1",
                           (claim_id,)).fetchone()
        if not claim or not run or run["n_found"] is not None:
            raise SystemExit(f"No unfinished search run for {claim_id!r} to resume.")
        if run["model"] != llm.model:
            raise SystemExit(f"Run {run['id']} used {run['model']}, but the configured model is {llm.model}.")
        counts = conn.execute(
            """SELECT count(*) AS total, count(relevance) AS judged FROM claim_papers
               WHERE claim_id = %s""", (claim_id,)).fetchone()
        log(f"{claim['id']}: resuming search run {run['id']} · {counts['judged']}/{counts['total']} "
            f"papers already judged\n")
        rate_links(conn, llm, claim, run["criteria"], limit=LLM_BUDGET - counts["judged"], log=log)
        finish_run(conn, claim_id, run["id"], time.monotonic() - started, log)


def top_papers(claim_id: str, limit: int = 10) -> list[dict]:
    with connect() as conn:
        return conn.execute(
            """SELECT cp.relevance, cp.relevance_reason, cp.criteria_met, cp.study_type, cp.found_via,
                      p.title, p.year, p.doi, p.journal, p.sources
               FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
               WHERE cp.claim_id = %s AND cp.relevance IS NOT NULL
               ORDER BY cp.relevance DESC, cp.prefilter_score DESC NULLS LAST, p.year DESC NULLS LAST
               LIMIT %s""",
            (claim_id, limit),
        ).fetchall()
