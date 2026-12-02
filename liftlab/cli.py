import argparse
import textwrap


def main() -> None:
    parser = argparse.ArgumentParser(prog="liftlab", description="LiftLab evidence engine")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init-db", help="create or update the database schema")
    sub.add_parser("seed", help="load claims from data/claims.toml")

    s = sub.add_parser("search", help="find and relevance-screen papers for a claim")
    s.add_argument("claim_id")
    s.add_argument("--per-query", type=int, default=10, help="results per query per source (default 10)")
    s.add_argument("--top", type=int, default=10, help="how many top papers to print (default 10)")
    s.add_argument("--rerate", action="store_true", help="re-rate papers that already have a score")
    s.add_argument("--fresh", action="store_true",
                   help="first remove this claim's unreviewed links, so results reflect this run only")
    s.add_argument("--no-chain", action="store_true",
                   help="skip citation chaining from highly relevant reviews")
    s.add_argument("--resume", action="store_true",
                   help="finish this claim's interrupted run: judge only papers not yet judged")

    x = sub.add_parser("extract", help="extract study facts, with verbatim quotes, from a claim's papers")
    x.add_argument("claim_id")
    xs = x.add_mutually_exclusive_group(required=True)
    xs.add_argument("--gold", action="store_true", help="the claim's gold papers (evals/gold_papers.yaml)")
    xs.add_argument("--paper", nargs="+", metavar="DOI", help="these linked papers (DOI, or pmid:<id>)")
    x.add_argument("--force", action="store_true", help="redo papers already extracted with this model and prompt")

    r = sub.add_parser("review", help="approve or correct a claim's extractions (writes evals/extractions/)")
    r.add_argument("claim_id")
    r.add_argument("--paper", nargs="+", metavar="DOI", help="only these papers (DOI, or pmid:<id>)")

    t = sub.add_parser("top", help="show the highest-relevance papers for a claim")
    t.add_argument("claim_id")
    t.add_argument("-n", type=int, default=10)

    sc = sub.add_parser("score", help="verdict per claim from the reviewed evidence (writes site/data/claims/)")
    sc.add_argument("claim_ids", nargs="*", metavar="claim_id")
    sc.add_argument("--all", action="store_true", help="every claim with a truth file in evals/extractions/")

    e = sub.add_parser("eval", help="evaluate pipeline output against gold data in evals/")
    esub = e.add_subparsers(dest="eval_command", required=True)
    es = esub.add_parser("search", help="recall of a claim's linked papers vs. evals/gold_papers.yaml")
    es.add_argument("claim_id")
    es.add_argument("--label", help="tag this run in the saved results, e.g. 'baseline'")
    ex = esub.add_parser("extract", help="per-field extraction accuracy vs. the owner's reviewed values")
    ex.add_argument("claim_ids", nargs="+", metavar="claim_id")
    ex.add_argument("--prompt-version", help="score this prompt version's extractions (default: the latest)")
    eh = esub.add_parser("history", help="table of saved search eval results for a claim")
    eh.add_argument("claim_id")
    ev = esub.add_parser("verdicts", help="computed claim verdicts vs. evals/verdicts.yaml")
    ev.add_argument("claim_ids", nargs="*", metavar="claim_id")
    el = esub.add_parser("label", help="label a claim's top papers relevant or not (for precision@10)")
    el.add_argument("claim_id")
    el.add_argument("--yes", nargs="+", default=[], metavar="DOI", help="mark these papers relevant")
    el.add_argument("--no", nargs="+", default=[], metavar="DOI", help="mark these papers not relevant")

    args = parser.parse_args()

    if args.command == "init-db":
        from liftlab.db import init_db

        init_db()
        print("Schema applied.")
    elif args.command == "seed":
        from liftlab.seed import seed_claims

        print(f"Seeded {seed_claims()} claims.")
    elif args.command == "search":
        from liftlab.search import resume_search, run_search

        claim_id = args.claim_id.upper()
        if args.resume:
            if args.fresh or args.rerate:
                raise SystemExit("--resume can't be combined with --fresh or --rerate")
            resume_search(claim_id)
        else:
            run_search(claim_id, per_query=args.per_query, rerate=args.rerate, fresh=args.fresh,
                       chain=not args.no_chain)
        print_top(claim_id, args.top)
    elif args.command == "extract":
        from liftlab.extract import run_extract

        run_extract(args.claim_id.upper(), gold=args.gold, dois=args.paper or [], force=args.force)
    elif args.command == "review":
        from liftlab.review import review

        review(args.claim_id.upper(), dois=args.paper or [])
    elif args.command == "top":
        print_top(args.claim_id.upper(), args.n)
    elif args.command == "score":
        from liftlab.score import print_score, score_claims, scored_claims

        claim_ids = scored_claims() if args.all else [c.upper() for c in args.claim_ids]
        if not claim_ids:
            raise SystemExit("give claim ids or --all")
        for s in score_claims(claim_ids):
            print_score(s)
    elif args.command == "eval" and args.eval_command == "verdicts":
        from liftlab.evals import eval_verdicts, print_verdicts_report

        print_verdicts_report(eval_verdicts([c.upper() for c in args.claim_ids]))
    elif args.command == "eval" and args.eval_command == "search":
        from liftlab.evals import eval_search, print_report

        print_report(eval_search(args.claim_id.upper(), label=args.label))
    elif args.command == "eval" and args.eval_command == "extract":
        from liftlab.evals import eval_extract, print_extract_report

        print_extract_report(eval_extract([c.upper() for c in args.claim_ids], args.prompt_version))
    elif args.command == "eval" and args.eval_command == "history":
        from liftlab.evals import print_history

        print_history(args.claim_id.upper())
    elif args.command == "eval" and args.eval_command == "label":
        from liftlab.evals import label_top

        label_top(args.claim_id.upper(), yes=args.yes, no=args.no)


def print_top(claim_id: str, n: int) -> None:
    from liftlab.search import top_papers

    rows = top_papers(claim_id, n)
    print(f"\nTop {len(rows)} papers for {claim_id}:\n")
    for i, r in enumerate(rows, 1):
        print(f"{i:>2}. [{r['relevance']:.2f}] {r['title']} ({r['year'] or 'n.d.'})")
        met = r["criteria_met"] or {}
        judged = (f"{sum(met.values())}/{len(met)} criteria ({', '.join(k for k, v in met.items() if v) or 'none'})"
                  f" · {r['study_type']}") if met else None
        meta = " · ".join(x for x in (judged, r["journal"], r["doi"] and f"doi:{r['doi']}",
                                      f"via {r['found_via']}") if x)
        print(textwrap.indent(meta, "    "))
        print(textwrap.fill(r["relevance_reason"], width=96, initial_indent="    → ", subsequent_indent="      "))
        print()
