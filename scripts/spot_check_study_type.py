"""Re-judge the hand-verified papers in evals/spot_checks/<claim>_study_type.yaml and report
study-type accuracy.

usage: uv run python scripts/spot_check_study_type.py N13 [--rev GIT_REV]

--rev runs the judge from an older commit's liftlab/search.py (prompt and schema), as a
control. Uses the claim's current criteria either way. Results are saved to
evals/results/study_type_<claim>_<stamp>.json.
"""

import argparse
import importlib.util
import json
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import yaml

from liftlab import search
from liftlab.db import connect
from liftlab.llm import get_client

ROOT = Path(__file__).resolve().parent.parent


def judge_module(rev: str | None):
    if rev is None:
        return search
    src = subprocess.run(["git", "show", f"{rev}:liftlab/search.py"], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    path = Path(tempfile.mkdtemp()) / "search_rev.py"
    path.write_text(src)
    spec = importlib.util.spec_from_file_location("liftlab._search_rev", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("claim_id")
    parser.add_argument("--rev", help="judge with liftlab/search.py from this git revision")
    args = parser.parse_args()
    claim_id = args.claim_id.upper()

    check = yaml.safe_load((ROOT / "evals" / "spot_checks" / f"{claim_id}_study_type.yaml").read_text())
    items = [{**p, "set": "main"} for p in check["papers"]] + [{**p, "set": "extra"} for p in check.get("extra", [])]
    mod = judge_module(args.rev)
    llm = get_client()
    with connect() as conn:
        claim = conn.execute("SELECT * FROM claims WHERE id = %s", (claim_id,)).fetchone()
        papers = {r["id"]: r for r in conn.execute(
            "SELECT id, title, year, abstract FROM papers WHERE id = ANY(%s)", ([p["id"] for p in items],))}
    criteria = claim["criteria"]

    with ThreadPoolExecutor(mod.RATING_WORKERS) as pool:
        judged = list(pool.map(lambda p: mod.judge_paper(llm, claim, criteria, papers[p["id"]]), items))

    rows = []
    for p, j in zip(items, judged):
        ok = j["study_type"] == p["actual"]
        rows.append({"id": p["id"], "set": p["set"], "actual": p["actual"], "predicted": j["study_type"],
                     "correct": ok, "evidence": j.get("type_evidence")})
        print(f"{'✓' if ok else '✗'} {p['id']:>5} {p['set']:<5} actual {p['actual']:<13} got {j['study_type']:<13} "
              f"{(j.get('type_evidence') or '')[:70]}")
    summary = {s: {"n": sum(r["set"] == s for r in rows), "wrong": sum(r["set"] == s and not r["correct"] for r in rows)}
               for s in ("main", "extra")}
    print()
    for s, v in summary.items():
        print(f"{s:<5} {v['wrong']}/{v['n']} wrong")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    out = ROOT / "evals" / "results" / f"study_type_{claim_id}_{stamp}.json"
    out.write_text(json.dumps({"claim_id": claim_id, "timestamp": stamp, "model": llm.model,
                               "judge_from": args.rev or f"{sha} (working tree)", "summary": summary,
                               "papers": rows}, indent=2, ensure_ascii=False) + "\n")
    print(f"\nSaved {out.relative_to(ROOT)}")


if __name__ == "__main__":
    sys.exit(main())
