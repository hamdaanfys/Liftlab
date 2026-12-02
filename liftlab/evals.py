"""`liftlab eval search <claim>`: score a claim's existing search results against gold papers.

Uses whatever is already linked to the claim in the database; it never re-runs the search.
Precision@10 uses the owner's relevance labels in evals/labels/<claim>.yaml (`eval label`).
"""

import json
import subprocess
import textwrap
from datetime import date, datetime, timezone
from pathlib import Path

import yaml

from liftlab.db import connect
from liftlab.sources import OPENALEX_SEARCH_TYPES, lookup_openalex_doi, lookup_pubmed_doi, normalize_doi

ROOT = Path(__file__).resolve().parent.parent
GOLD_PATH = ROOT / "evals" / "gold_papers.yaml"
RESULTS_DIR = ROOT / "evals" / "results"
LABELS_DIR = ROOT / "evals" / "labels"
K_VALUES = (10, 20)
PRECISION_K = 10


def load_gold(claim_id: str) -> list[dict]:
    """Gold papers, each with doi and/or pmid, and `key`: the DOI, or "pmid:<id>" for a paper
    without one (matched by PMID instead)."""
    gold = yaml.safe_load(GOLD_PATH.read_text()) or {}
    if claim_id not in gold:
        raise SystemExit(f"No gold papers for {claim_id} in {GOLD_PATH.relative_to(ROOT)}")
    out = []
    for g in gold[claim_id]:
        doi = normalize_doi(str(g["doi"])) if g.get("doi") else None
        pmid = str(g["pmid"]) if g.get("pmid") else None
        if not doi and not pmid:
            raise SystemExit(f"Gold paper for {claim_id} needs a doi or pmid: {g}")
        out.append({**g, "doi": doi, "pmid": pmid, "key": doi or f"pmid:{pmid}"})
    return out


def is_gold(link: dict, g: dict) -> bool:
    return bool((g["doi"] and link["doi"] == g["doi"]) or (g["pmid"] and link.get("pmid") == g["pmid"]))


def ranked_links(conn, claim_id: str) -> list[dict]:
    # Same ordering as `liftlab top`; unrated papers go last.
    return conn.execute(
        """SELECT p.id, lower(p.doi) AS doi, p.pmid, p.openalex_id, p.title, p.year, p.journal,
                  cp.relevance, cp.relevance_reason, cp.prefilter_score, cp.found_via
           FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
           WHERE cp.claim_id = %s
           ORDER BY cp.relevance DESC NULLS LAST, cp.prefilter_score DESC NULLS LAST,
                    p.year DESC NULLS LAST, p.id""",
        (claim_id,),
    ).fetchall()


# ── relevance labels (for precision@k) ──────────────────────────────────────

def paper_key(link: dict) -> str:
    """Stable key for a paper across runs: DOI, else OpenAlex id, else our paper id."""
    if link["doi"]:
        return link["doi"]
    return f"openalex:{link['openalex_id']}" if link.get("openalex_id") else f"paper:{link['id']}"


def _labels_path(claim_id: str) -> Path:
    return LABELS_DIR / f"{claim_id}.yaml"


def load_labels(claim_id: str) -> dict[str, dict]:
    path = _labels_path(claim_id)
    if not path.exists():
        return {}
    return (yaml.safe_load(path.read_text()) or {}).get("labels") or {}


def _label_comments(claim_id: str) -> list[str]:
    """The labels file's leading comment block (where the claim's labeling rule lives)."""
    path = _labels_path(claim_id)
    lines = path.read_text().splitlines() if path.exists() else []
    return [l for l in lines[:next((i for i, l in enumerate(lines) if not l.startswith("#")), len(lines))]]


def save_labels(claim_id: str, labels: dict[str, dict]) -> None:
    LABELS_DIR.mkdir(parents=True, exist_ok=True)
    # Keep the existing comment block (it holds the labeling rule); write a default for new files.
    header = "\n".join(_label_comments(claim_id)) + "\n" if _label_comments(claim_id) else (
        f"# The owner's relevance labels for {claim_id}'s top-ranked papers, keyed by DOI (or\n"
        f"# openalex:/paper: id). `eval search` uses them for precision@{PRECISION_K};\n"
        f"# `eval label {claim_id}` asks only about top papers not labeled yet.\n"
        "# Gold papers (evals/gold_papers.yaml) count as relevant without a label.\n"
        "#\n"
        "# Rule: (write the claim's relevance rule here, so future labels stay consistent)\n")
    body = yaml.safe_dump({"claim": claim_id, "labels": labels}, sort_keys=False, allow_unicode=True, width=100)
    _labels_path(claim_id).write_text(header + body)


def top_relevance(links: list[dict], gold: list[dict], labels: dict[str, dict],
                  k: int = PRECISION_K) -> list[dict]:
    """The top-k papers, each marked relevant (True/False) or unlabeled (None)."""
    top = []
    for rank, link in enumerate(links[:k], 1):
        key = paper_key(link)
        if any(is_gold(link, g) for g in gold):
            relevant, source = True, "gold"
        elif key in labels:
            relevant, source = bool(labels[key]["relevant"]), "label"
        else:
            relevant, source = None, None
        top.append({"rank": rank, "key": key, "title": link["title"], "relevant": relevant, "source": source,
                    "relevance": float(link["relevance"]) if link["relevance"] is not None else None})
    return top


def label_top(claim_id: str, yes: list[str] = (), no: list[str] = (), k: int = PRECISION_K) -> None:
    """Record relevance labels: from --yes/--no keys, or by asking about unlabeled top-k papers."""
    labels = load_labels(claim_id)
    gold = load_gold(claim_id)
    with connect() as conn:
        links = ranked_links(conn, claim_id)
    by_key = {paper_key(l): l for l in links}
    today = date.today().isoformat()

    def record(key: str, relevant: bool) -> None:
        title = by_key[key]["title"] if key in by_key else labels.get(key, {}).get("title")
        labels[key] = {"relevant": relevant, "title": title, "labeled": today}

    given = [(x if x.startswith(("openalex:", "paper:")) else normalize_doi(x), True) for x in yes]
    given += [(x if x.startswith(("openalex:", "paper:")) else normalize_doi(x), False) for x in no]
    if given:
        unknown = [key for key, _ in given if key not in by_key and key not in labels]
        if unknown:
            raise SystemExit(f"Not linked to {claim_id}: {', '.join(unknown)}")
        for key, relevant in given:
            record(key, relevant)
        save_labels(claim_id, labels)
        print(f"Saved {len(given)} label(s) to {_labels_path(claim_id).relative_to(ROOT)}")
        return

    todo = [l for l in links[:k] if not any(is_gold(l, g) for g in gold) and paper_key(l) not in labels]
    if not todo:
        print(f"All of {claim_id}'s top {k} papers are gold or already labeled.")
        return
    print(f"{len(todo)} of {claim_id}'s top {k} papers need a label. Relevant to the claim?")
    rule = [l.lstrip("# ") for l in _label_comments(claim_id)]
    if (start := next((i for i, l in enumerate(rule) if l.lower().startswith("rule")), None)) is not None:
        print("\n".join(["", *rule[start:]]).rstrip())
    print()
    for i, link in enumerate(todo, 1):
        print(f"[{i}/{len(todo)}] {link['title']} ({link['year'] or 'n.d.'})")
        print("    " + " · ".join(x for x in (link["journal"], link["doi"] and f"doi:{link['doi']}") if x))
        if link["relevance_reason"]:
            print(textwrap.fill(link["relevance_reason"], width=96, initial_indent="    → ",
                                subsequent_indent="      "))
        while (answer := input("    relevant? [y/n, s=skip, q=quit] ").strip().lower()) not in {"y", "n", "s", "q"}:
            pass
        if answer == "q":
            break
        if answer in {"y", "n"}:
            record(paper_key(link), answer == "y")
            save_labels(claim_id, labels)  # after each answer, so quitting loses nothing
        print()
    print(f"Labels in {_labels_path(claim_id).relative_to(ROOT)}")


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
        # Saved results and generated site data don't count as code changes.
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", ".", ":!evals/results", ":!site/data"], cwd=ROOT,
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
        in_db = conn.execute(
            "SELECT lower(doi) AS doi, pmid, id FROM papers WHERE lower(doi) = ANY(%s) OR pmid = ANY(%s)",
            ([g["doi"] for g in gold if g["doi"]], [g["pmid"] for g in gold if g["pmid"]]),
        ).fetchall()

    results = []
    for g in gold:
        r = {"doi": g["doi"], "label": g.get("label"), **({"pmid": g["pmid"]} if g["pmid"] else {})}
        hit = next(((rank, l) for rank, l in enumerate(links, 1) if is_gold(l, g)), None)
        if hit:
            rank, link = hit
            r.update(found=True, rank=rank, title=link["title"], found_via=link["found_via"],
                     relevance=float(link["relevance"]) if link["relevance"] is not None else None)
            if link["relevance"] is not None:
                tied = [i for i, l in enumerate(links, 1)
                        if (l["relevance"], l["prefilter_score"]) == (link["relevance"], link["prefilter_score"])]
                r["tied_ranks"] = [tied[0], tied[-1]]
        else:
            reach = check_reachability(g["doi"]) if g["doi"] else {
                # No DOI to look up; PubMed has it by definition (the PMID is how we know it).
                "pubmed_pmid": g["pmid"], "reachable_via": ["pubmed"], "reachable": True,
                "notes": ["no DOI; matched by PMID"]}
            r.update(found=False, in_db_other_claim=any(is_gold(row, g) for row in in_db), **reach)
        results.append(r)

    n = len(gold)
    found = [r for r in results if r["found"]]
    top = top_relevance(links, gold, load_labels(claim_id))
    n_relevant = sum(t["relevant"] is True for t in top)
    n_unlabeled = sum(t["relevant"] is None for t in top)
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
        # None until every top paper is gold or labeled (`eval label`).
        f"precision_at_{PRECISION_K}": n_relevant / len(top) if top and not n_unlabeled else None,
        f"relevant_at_{PRECISION_K}": n_relevant,
        f"unlabeled_at_{PRECISION_K}": n_unlabeled,
        "gold": results,
        "top": top,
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

    k = PRECISION_K
    top = rep["top"]
    print(f"\n  Top {k}:")
    for t in top:
        mark = {True: "✓", False: "✗", None: "?"}[t["relevant"]]
        note = " (gold)" if t["source"] == "gold" else ""
        print(f"    {mark} {t['rank']:>2}. {t['title'][:90]}{note}")
    if rep[f"precision_at_{k}"] is not None:
        print(f"\n  Precision@{k} {rep[f'relevant_at_{k}']}/{len(top)}  ({rep[f'precision_at_{k}']:.0%})")
    else:
        unl = rep[f"unlabeled_at_{k}"]
        print(f"\n  Precision@{k} unknown: {unl} unlabeled (≥ {rep[f'relevant_at_{k}']}/{len(top)}). "
              f"Label them with `python -m liftlab eval label {rep['claim_id']}`, then re-run the eval.")
    print(f"\nSaved {rep['path']}")


def print_history(claim_id: str) -> None:
    rows = [json.loads(f.read_text()) for f in sorted(RESULTS_DIR.glob(f"search_{claim_id}_*.json"))]
    if not rows:
        raise SystemExit(f"No saved eval results for {claim_id}")
    head = (f"{'when (UTC)':<17} {'label':<26} {'commit':<8} {'recall':>6} {'@10':>5} {'@20':>5} "
            f"{'mean rk':>7} {'P@10':>5} {'cands':>6} {'judged':>6} {'runtime':>8}")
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
        p10 = r.get("precision_at_10")
        print(f"{r['timestamp'][:16].replace('T', ' '):<17} {(r.get('label') or ''):<26} {commit:<8} "
              f"{r['recall']:>6.0%} {r['recall_at_10']:>5.0%} {r['recall_at_20']:>5.0%} "
              f"{(mean_rank if mean_rank is not None else '—'):>7} {(f'{p10:.0%}' if p10 is not None else '—'):>5} "
              f"{r['n_linked']:>6} {r['n_rated']:>6} "
              f"{(f'{dur / 60:.1f} min' if dur else '—'):>8}")


# ── extraction eval ─────────────────────────────────────────────────────────

OUTCOMES = ("correct", "wrong", "missed", "invented", "unscored")


def score_field(field: str, model_value: str, truth: dict) -> str:
    """correct / wrong / missed (empty, truth has a value) / invented (value, truth is empty) /
    unscored (free text worded differently from the reviewed value; `liftlab review` asks)."""
    from liftlab.extract import FIELDS, same_text

    t = truth["value"]
    if not t or not model_value:
        return "correct" if t == model_value else ("missed" if t else "invented")
    if FIELDS[field][0] != "text":
        return "correct" if model_value == t else "wrong"
    if same_text(model_value, t) or any(same_text(model_value, v) for v in truth.get("accepted", [])):
        return "correct"
    return "wrong" if any(same_text(model_value, v) for v in truth.get("rejected", [])) else "unscored"


def eval_extract(claim_ids: list[str], prompt_version: str | None = None) -> dict:
    """Score each paper's latest extraction (of `prompt_version`, if given) against the owner's
    truth files, pooled over claims."""
    from liftlab.extract import DROP_REASONS, FIELDS, NOT_SCORED_FROM_V2, NOT_SCORED_NOTE, STANCES, \
        latest_extractions, load_truth, parse_value
    from liftlab.review import model_answer

    per_field = {f: {**{o: 0 for o in OUTCOMES}, "unreviewed": 0, "not_scored": 0, "given": 0,
                     "quote_dropped": 0, "removed": {r: {"n": 0, "right": 0} for r in DROP_REASONS}}
                 for f in FIELDS}
    labels = [*STANCES, ""]
    confusion = {t: {m: 0 for m in labels} for t in labels}
    papers, runs = [], set()
    with connect() as conn:
        for claim_id in claim_ids:
            truth_papers = load_truth(claim_id)["papers"]
            for ext in latest_extractions(conn, claim_id, prompt_version):
                runs.add((ext["model"], ext["prompt_version"]))
                truth = (truth_papers.get(ext["key"]) or {}).get("fields", {})
                outcomes = {}
                for f in FIELDS:
                    value, _, dropped, raw = model_answer(ext, f)
                    stats = per_field[f]
                    if value or dropped in ("no_quote", "quote_not_verbatim"):
                        stats["given"] += 1
                        stats["quote_dropped"] += bool(dropped)
                    if f in NOT_SCORED_FROM_V2 and ext["prompt_version"] != "extract-v1":
                        stats["not_scored"] += 1
                        continue
                    if f not in truth:
                        stats["unreviewed"] += 1
                        continue
                    outcomes[f] = score_field(f, value, truth[f])
                    stats[outcomes[f]] += 1
                    if dropped in DROP_REASONS:
                        # A removal was wrong ("right" here) if the value it removed matched the owner's.
                        raw_value = parse_value(f, raw)
                        stats["removed"][dropped]["n"] += 1
                        stats["removed"][dropped]["right"] += bool(raw_value) and score_field(
                            f, raw_value, truth[f]) == "correct"
                    if f == "stance":
                        confusion[truth[f]["value"]][value] += 1
                papers.append({"claim_id": claim_id, "doi": ext["key"], "title": ext["title"],
                               "extraction_id": ext["id"], "prompt_version": ext["prompt_version"],
                               "outcomes": outcomes})

    for stats in per_field.values():
        scored = sum(stats[o] for o in OUTCOMES if o != "unscored")
        stats["accuracy"] = stats["correct"] / scored if scored else None
    report = {
        "eval": "extract",
        "claim_ids": claim_ids,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git": _git_state(),
        "prompt_version_filter": prompt_version,
        "runs": [{"model": m, "prompt_version": v} for m, v in sorted(runs)],
        "n_papers": len(papers),
        "not_scored_note": {f: NOT_SCORED_NOTE for f in NOT_SCORED_FROM_V2 if per_field[f]["not_scored"]},
        "fields": per_field,
        "stance_accuracy": per_field["stance"]["accuracy"],
        "stance_confusion": confusion,
        "papers": papers,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = report["timestamp"].replace(":", "").replace("-", "").replace("+0000", "Z")
    tag = f"_{prompt_version}" if prompt_version else ""
    path = RESULTS_DIR / f"extract_{'_'.join(claim_ids)}{tag}_{stamp}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    report["path"] = str(path.relative_to(ROOT))
    return report


def print_extract_report(rep: dict) -> None:
    runs = ", ".join(f"{r['model']} {r['prompt_version']}" for r in rep["runs"]) or "none"
    print(f"Extraction eval: {' + '.join(rep['claim_ids'])} · {rep['n_papers']} papers · {runs}\n")
    head = (f"  {'field':<20} {'accuracy':>9} {'correct':>8} {'wrong':>6} {'missed':>7} {'invented':>9} "
            f"{'unscored':>9} {'unreviewed':>11} {'quotes ok':>10}")
    print(head)
    print("  " + "-" * (len(head) - 2))
    for f, s in rep["fields"].items():
        if s["not_scored"] and f in rep.get("not_scored_note", {}):
            print(f"  {f:<20} {rep['not_scored_note'][f]}")
            continue
        scored = s["correct"] + s["wrong"] + s["missed"] + s["invented"]
        acc = f"{s['correct']}/{scored}" if scored else "—"
        quotes = f"{s['given'] - s['quote_dropped']}/{s['given']}" if s["given"] else "—"
        print(f"  {f:<20} {acc:>9} {s['correct']:>8} {s['wrong']:>6} {s['missed']:>7} {s['invented']:>9} "
              f"{s['unscored']:>9} {s['unreviewed']:>11} {quotes:>10}")
    print("\n  quotes ok: values whose quote was found verbatim, of values the model gave.")

    reasons = [r for r in next(iter(rep["fields"].values()))["removed"]
               if any(s["removed"][r]["n"] for s in rep["fields"].values())]
    if reasons:
        print("\n  Values removed (removed · of which the removed value was right):")
        print("  " + f"{'field':<20}" + "".join(f"{r:>26}" for r in reasons))
        for f, s in rep["fields"].items():
            if any(s["removed"][r]["n"] for r in reasons):
                print("  " + f"{f:<20}" + "".join(
                    f"{(str(s['removed'][r]['n']) + ' · ' + str(s['removed'][r]['right'])) if s['removed'][r]['n'] else '—':>26}"
                    for r in reasons))

    conf = rep["stance_confusion"]
    labels = list(conf)
    name = lambda l: l or "(empty)"
    print("\n  Stance (rows: owner, columns: model)")
    print("  " + " " * 12 + "".join(f"{name(m):>12}" for m in labels))
    for t in labels:
        if any(conf[t].values()):
            print(f"  {name(t):<12}" + "".join(f"{conf[t][m]:>12}" for m in labels))
    s = rep["fields"]["stance"]
    scored = s["correct"] + s["wrong"] + s["missed"] + s["invented"]
    print(f"\n  Stance accuracy {s['correct']}/{scored}" if scored else "\n  Stance: nothing reviewed yet")
    print(f"\nSaved {rep['path']}")


# --- Claim verdicts (`eval verdicts`) ---

VERDICTS_PATH = ROOT / "evals" / "verdicts.yaml"
DIRECTION = {"supported": "supports", "leaning_supported": "supports", "mixed": "mixed",
             "leaning_contradicted": "contradicts", "contradicted": "contradicts"}


def eval_verdicts(claim_ids: list[str] = ()) -> dict:
    """The scorer's verdicts vs. the owner's expected ones in evals/verdicts.yaml: exact match,
    and direction match (supported/leaning supported vs. contradicted/leaning contradicted)."""
    from liftlab.score import load_config, score_claims, scored_claims

    expected = yaml.safe_load(VERDICTS_PATH.read_text()) or {}
    claim_ids = list(claim_ids) or [c for c in scored_claims() if c in expected]
    rows = []
    for s in score_claims(claim_ids, write=False):
        want = (expected.get(s["claim_id"]) or {}).get("verdict")
        rows.append({"claim_id": s["claim_id"], "expected": want, "verdict": s["verdict"],
                     "probability": s["probability"], "interval_90": s["interval_90"], "confidence": s["confidence"],
                     "exact": s["verdict"] == want,
                     "direction": want is not None and DIRECTION[s["verdict"]] == DIRECTION.get(want),
                     "sensitivity": {m: v["verdict"] for m, v in s["sensitivity"].items() if m != "verdict_changes"},
                     "verdict_changes": s["sensitivity"]["verdict_changes"]})
    cfg = load_config()
    report = {
        "eval": "verdicts", "claim_ids": claim_ids,
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"), "git": _git_state(),
        "scoring_version": cfg["version"], "config_sha": cfg["sha"],
        "exact": sum(r["exact"] for r in rows), "direction": sum(r["direction"] for r in rows), "n": len(rows),
        "claims": rows,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = report["timestamp"].replace(":", "").replace("-", "").replace("+0000", "Z")
    path = RESULTS_DIR / f"verdicts_{'_'.join(claim_ids)}_{stamp}.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    report["path"] = str(path.relative_to(ROOT))
    return report


def print_verdicts_report(rep: dict) -> None:
    print(f"Verdict eval · {rep['scoring_version']} (config {rep['config_sha']})\n")
    print(f"  {'claim':6} {'expected':21} {'computed':21} {'P':>5}  {'90% interval':12} {'confidence':10} "
          f"{'exact':5} {'direction':9} sensitivity")
    for r in rep["claims"]:
        lo, hi = r["interval_90"]
        sens = ", ".join(f"{m}: {v}" for m, v in r["sensitivity"].items())
        print(f"  {r['claim_id']:6} {r['expected'] or '—':21} {r['verdict']:21} {r['probability']:5.2f}  "
              f"{lo:.2f}–{hi:.2f}    {r['confidence']:10} {'yes' if r['exact'] else 'no':5} "
              f"{'yes' if r['direction'] else 'no':9} {sens}{'  ← changes' if r['verdict_changes'] else ''}")
    print(f"\n  Exact {rep['exact']}/{rep['n']} · direction {rep['direction']}/{rep['n']}")
    print(f"\nSaved {rep['path']}")
