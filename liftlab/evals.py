"""`liftlab eval search <claim>`: score a claim's existing search results against gold papers.

Uses whatever is already linked to the claim in the database; it never re-runs the search.
"""

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import yaml

from liftlab.db import connect
from liftlab.sources import OPENALEX_SEARCH_TYPES, lookup_openalex_doi, lookup_pubmed_doi, normalize_doi

ROOT = Path(__file__).resolve().parent.parent
GOLD_PATH = ROOT / "evals" / "gold_papers.yaml"
RESULTS_DIR = ROOT / "evals" / "results"
K_VALUES = (10, 20)


def load_gold(claim_id: str) -> list[dict]:
    gold = yaml.safe_load(GOLD_PATH.read_text()) or {}
    if claim_id not in gold:
        raise SystemExit(f"No gold papers for {claim_id} in {GOLD_PATH.relative_to(ROOT)}")
    return [{**g, "doi": normalize_doi(str(g["doi"]))} for g in gold[claim_id]]


def ranked_links(conn, claim_id: str) -> list[dict]:
    # Same ordering as `liftlab top`; unrated papers go last.
    return conn.execute(
        """SELECT p.id, lower(p.doi) AS doi, p.title, cp.relevance, cp.prefilter_score, cp.found_via
           FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
           WHERE cp.claim_id = %s
           ORDER BY cp.relevance DESC NULLS LAST, cp.prefilter_score DESC NULLS LAST,
                    p.year DESC NULLS LAST, p.id""",
        (claim_id,),
    ).fetchall()


def check_reachability(doi: str) -> dict:
    """Could our search have found this paper at all, given the sources and filters it uses?"""
    out: dict = {}
    try:
        oa = lookup_openalex_doi(doi)
        out["openalex"] = oa
    except Exception as e:
        oa, out["openalex_error"] = None, str(e)
    try:
        out["pubmed_pmid"] = lookup_pubmed_doi(doi)
    except Exception as e:
        out["pubmed_pmid"], out["pubmed_error"] = None, str(e)

    reasons = []
    if oa is None:
        reasons.append("not in OpenAlex" if "openalex_error" not in out else "OpenAlex lookup failed")
    else:
        if not oa["has_abstract"] and out["pubmed_pmid"] is None:
            reasons.append("no abstract in OpenAlex or PubMed (dropped after backfill)")
        if oa["type"] not in OPENALEX_SEARCH_TYPES:
            reasons.append(f"OpenAlex type is {oa['type']!r} (excluded by type filter)")
    if out["pubmed_pmid"] is None:
        reasons.append("not in PubMed" if "pubmed_error" not in out else "PubMed lookup failed")

    # Missing OpenAlex abstracts are backfilled from PubMed (approximation: PubMed has the paper).
    oa_ok = (oa is not None and oa["type"] in OPENALEX_SEARCH_TYPES
             and (oa["has_abstract"] or out["pubmed_pmid"] is not None))
    out["reachable_via"] = [s for s, ok in (("openalex", oa_ok), ("pubmed", out["pubmed_pmid"])) if ok]
    out["reachable"] = bool(out["reachable_via"])
    out["notes"] = reasons
    return out


def _git_state() -> dict:
    try:
        sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                             capture_output=True, text=True, check=True).stdout.strip()
        # Saved results don't count as code changes.
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", ".", ":!evals/results"], cwd=ROOT,
                                    capture_output=True, text=True, check=True).stdout.strip())
        return {"commit": sha, "dirty": dirty}
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "dirty": None}


def eval_search(claim_id: str, label: str | None = None) -> dict:
    gold = load_gold(claim_id)
    with connect() as conn:
        claim = conn.execute("SELECT id, statement FROM claims WHERE id = %s", (claim_id,)).fetchone()
        if not claim:
            raise SystemExit(f"No claim with id {claim_id!r}")
        links = ranked_links(conn, claim_id)
        last_run = conn.execute(
            "SELECT id, queries, model, per_query, n_found, duration_s, peak_rss_mb, run_at FROM search_runs WHERE claim_id = %s "
            "ORDER BY run_at DESC LIMIT 1",
            (claim_id,),
        ).fetchone()
        in_db = {r["doi"]: r["id"] for r in conn.execute(
            "SELECT lower(doi) AS doi, id FROM papers WHERE lower(doi) = ANY(%s)",
            ([g["doi"] for g in gold],),
        ).fetchall()}

    by_doi = {l["doi"]: (rank, l) for rank, l in enumerate(links, 1) if l["doi"]}
    results = []
    for g in gold:
        r = {"doi": g["doi"], "label": g.get("label")}
        if g["doi"] in by_doi:
            rank, link = by_doi[g["doi"]]
            r.update(found=True, rank=rank, title=link["title"], found_via=link["found_via"],
                     relevance=float(link["relevance"]) if link["relevance"] is not None else None)
            if link["relevance"] is not None:
                tied = [i for i, l in enumerate(links, 1)
                        if (l["relevance"], l["prefilter_score"]) == (link["relevance"], link["prefilter_score"])]
                r["tied_ranks"] = [tied[0], tied[-1]]
        else:
            r.update(found=False, in_db_other_claim=g["doi"] in in_db, **check_reachability(g["doi"]))
        results.append(r)

    n = len(gold)
    found = [r for r in results if r["found"]]
    report = {
        "eval": "search",
        "claim_id": claim_id,
        "claim": claim["statement"],
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git": _git_state(),
        "label": label,
        "search_run": {
            **last_run,
            "run_at": last_run["run_at"].isoformat(),
            "duration_s": float(last_run["duration_s"]) if last_run["duration_s"] is not None else None,
            "peak_rss_mb": float(last_run["peak_rss_mb"]) if last_run["peak_rss_mb"] is not None else None,
        } if last_run else None,
        "n_linked": len(links),
        "n_rated": sum(l["relevance"] is not None for l in links),
        "n_gold": n,
        "recall": len(found) / n,
        **{f"recall_at_{k}": sum(r["rank"] <= k for r in found) / n for k in K_VALUES},
        # Mean rank over the gold papers that were found (read together with recall).
        "mean_rank": round(sum(r["rank"] for r in found) / len(found), 1) if found else None,
        "n_missed_reachable": sum(not r["found"] and r["reachable"] for r in results),
        "gold": results,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = report["timestamp"].replace(":", "").replace("-", "").replace("+0000", "Z")
    path = RESULTS_DIR / f"search_{claim_id}_{stamp}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    report["path"] = str(path.relative_to(ROOT))
    return report


def print_report(rep: dict) -> None:
    print(f"Search eval: {rep['claim_id']}: {rep['claim']}")
    run = rep["search_run"]
    if run:
        runtime = f" · took {run['duration_s'] / 60:.1f} min" if run.get("duration_s") else ""
        print(f"{rep['n_linked']} papers linked ({rep['n_rated']} rated) · last search {run['run_at'][:16]} "
              f"· model {run['model']}{runtime}")
    print()
    for r in rep["gold"]:
        if r["found"]:
            tie = r.get("tied_ranks")
            tie_note = f", tied with ranks {tie[0]}–{tie[1]}" if tie and tie[0] != tie[1] else ""
            score = f"{r['relevance']:.2f}" if r["relevance"] is not None else "unrated"
            via = f", via {r['found_via']}" if r.get("found_via") else ""
            print(f"  ✓ rank {r['rank']:>3}  ({score}{tie_note}{via})  {r['label']}")
        else:
            where = "+".join(r["reachable_via"]) or "neither source"
            verdict = (f"MISSED: reachable via {where}" if r["reachable"]
                       else "UNREACHABLE: our sources/filters can't return it")
            print(f"  ✗ {verdict}  {r['label']}")
            for note in r["notes"]:
                print(f"        - {note}")
            if r["pubmed_pmid"]:
                print(f"        - PubMed PMID {r['pubmed_pmid']}")
            if r["in_db_other_claim"]:
                print("        - in papers table, but not linked to this claim")
    n = rep["n_gold"]
    found = sum(r["found"] for r in rep["gold"])
    print()
    print(f"  Recall     {found}/{n}  ({rep['recall']:.0%})")
    for k in K_VALUES:
        print(f"  Recall@{k:<3} {round(rep[f'recall_at_{k}'] * n)}/{n}  ({rep[f'recall_at_{k}']:.0%})")
    if rep["mean_rank"] is not None:
        print(f"  Mean rank  {rep['mean_rank']}  (of the {found} found)")
    print(f"\nSaved {rep['path']}")


def print_history(claim_id: str) -> None:
    rows = [json.loads(f.read_text()) for f in sorted(RESULTS_DIR.glob(f"search_{claim_id}_*.json"))]
    if not rows:
        raise SystemExit(f"No saved eval results for {claim_id}")
    head = (f"{'when (UTC)':<17} {'label':<26} {'commit':<8} {'recall':>6} {'@10':>5} {'@20':>5} "
            f"{'mean rk':>7} {'cands':>6} {'judged':>6} {'runtime':>8}")
    print(head)
    print("-" * len(head))
    for r in rows:
        run = r.get("search_run") or {}
        dur = run.get("duration_s")
        commit = (r["git"]["commit"] or "?") + ("*" if r["git"]["dirty"] else "")
        mean_rank = r.get("mean_rank")
        if mean_rank is None and r["gold"]:  # results saved before mean_rank existed
            ranks = [g["rank"] for g in r["gold"] if g["found"]]
            mean_rank = round(sum(ranks) / len(ranks), 1) if ranks else None
        print(f"{r['timestamp'][:16].replace('T', ' '):<17} {(r.get('label') or ''):<26} {commit:<8} "
              f"{r['recall']:>6.0%} {r['recall_at_10']:>5.0%} {r['recall_at_20']:>5.0%} "
              f"{(mean_rank if mean_rank is not None else '—'):>7} {r['n_linked']:>6} {r['n_rated']:>6} "
              f"{(f'{dur / 60:.1f} min' if dur else '—'):>8}")
