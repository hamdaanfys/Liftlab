"""`liftlab score <claim...>`: a verdict per claim from the owner's reviewed evidence.

No LLM calls. The evidence is the claim's truth file (evals/extractions/<claim>.yaml): each paper's
reviewed stance, study design, training status and sample size. Each paper gets a weight
(design × population × size). Supporting and contradicting weight become pseudo-counts on a flat
Beta prior, which gives P (the weighted share of the evidence on the claim's side), a credible
interval, a verdict and a confidence level. Every weight and threshold is in data/scoring.toml.
Output: site/data/claims/<claim>.json, for the website.
"""

import hashlib
import json
import math
import tomllib
from datetime import datetime, timezone

import yaml

from liftlab.db import connect
from liftlab.evals import ROOT, _git_state
from liftlab.extract import load_truth, truth_path

CONFIG_PATH = ROOT / "data" / "scoring.toml"
OUT_DIR = ROOT / "site" / "data" / "claims"
OVERRIDES_PATH = ROOT / "data" / "paper_overrides.yaml"  # manual metadata fixes (data, not scoring)
MODES = ("full", "equal", "design_only")


def load_config() -> dict:
    raw = CONFIG_PATH.read_bytes()
    cfg = tomllib.loads(raw.decode())
    cfg["sha"] = hashlib.sha256(raw).hexdigest()[:12]
    return cfg


def scored_claims() -> list[str]:
    """Claims that have a truth file."""
    return sorted(p.stem for p in truth_path("X").parent.glob("*.yaml"))


# --- Beta distribution (no scipy) ---

def _betacf(x: float, a: float, b: float) -> float:
    """Continued fraction for the incomplete beta (modified Lentz)."""
    tiny, eps = 1e-300, 1e-14
    c, d = 1.0, 1.0 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 500):
        for num in (m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)),
                    -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))):
            d = 1 + num * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + num / c
            c = c if abs(c) > tiny else tiny
            h *= d * c
        if abs(d * c - 1) < eps:
            break
    return h


def beta_cdf(x: float, a: float, b: float) -> float:
    """Regularized incomplete beta I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1) / (a + b + 2):
        return front * _betacf(x, a, b) / a
    return 1 - front * _betacf(1 - x, b, a) / b


def beta_quantile(q: float, a: float, b: float) -> float:
    lo, hi = 0.0, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if beta_cdf(mid, a, b) < q else (lo, mid)
    return (lo + hi) / 2


# --- Weights ---

def size_factor(n: str, cfg: dict) -> float:
    s = cfg["size"]
    if not n:
        return s["unknown"]
    f = s["base"] + s["per_log10"] * (math.log10(float(n)) - 1)
    return min(s["max"], max(s["min"], f))


def paper_weight(fields: dict, cfg: dict, mode: str = "full") -> dict:
    value = lambda f: (fields.get(f) or {}).get("value", "")
    if mode == "equal":
        return {"design": 1.0, "population": 1.0, "size": 1.0, "total": 1.0}
    design = cfg["design"].get(value("study_design") or "unknown", cfg["design"]["unknown"])
    if mode == "design_only":
        return {"design": design, "population": 1.0, "size": 1.0, "total": design}
    population = cfg["population"].get(value("training_status") or "unknown", cfg["population"]["unknown"])
    size = size_factor(value("sample_size"), cfg)
    return {"design": design, "population": population, "size": round(size, 4),
            "total": round(design * population * size, 4)}


def combine(papers: list[dict], cfg: dict, mode: str = "full") -> dict:
    """S, C, the Beta posterior, verdict and confidence for one weighting mode."""
    S = C = neutral = 0.0
    for p in papers:
        w = paper_weight(p["fields"], cfg, mode)["total"]
        to_s, to_c = cfg["stance"][p["stance"]]
        S, C = S + w * to_s, C + w * to_c
        neutral += w if p["stance"] == "neutral" else 0.0
    b = cfg["beta"]
    alpha, beta = b["prior"] + b["pseudo_count_per_weight"] * S, b["prior"] + b["pseudo_count_per_weight"] * C
    p = alpha / (alpha + beta)
    tail = (1 - b["interval"]) / 2
    lo, hi = beta_quantile(tail, alpha, beta), beta_quantile(1 - tail, alpha, beta)
    verdict = next(v["name"] for v in cfg["verdict"] if p >= v["min_p"])
    agreement = max(S, C) / (S + C) if S + C else 0.0
    if S + C == 0:
        confidence = "low"
    else:
        confidence = next(c["name"] for c in cfg["confidence"]
                          if hi - lo <= c["max_width"] and agreement >= c["min_agreement"])
    r = lambda x: round(x, 3)
    return {"verdict": verdict, "probability": r(p), "interval": [r(lo), r(hi)], "confidence": confidence,
            "agreement": r(agreement), "support_weight": r(S), "contradict_weight": r(C),
            "neutral_weight": r(neutral), "alpha": r(alpha), "beta": r(beta)}


# --- Claims ---

def paper_url(doi: str | None, pmid: str | None) -> str | None:
    if doi:
        return f"https://doi.org/{doi}"
    return f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/" if pmid else None


def load_overrides() -> dict:
    return (yaml.safe_load(OVERRIDES_PATH.read_text()) or {}) if OVERRIDES_PATH.exists() else {}


def load_evidence(conn, claim_id: str) -> list[dict]:
    """Reviewed papers with a stance, joined to their DB metadata (with data/paper_overrides.yaml applied)."""
    overrides = load_overrides()
    out = []
    for key, entry in load_truth(claim_id)["papers"].items():
        fields = entry.get("fields", {})
        stance = (fields.get("stance") or {}).get("value", "")
        if not stance:
            continue
        doi = None if key.startswith("pmid:") else key
        pmid = key.removeprefix("pmid:") if key.startswith("pmid:") else None
        meta = conn.execute(
            """SELECT p.title, p.year, p.journal, lower(p.doi) AS doi, p.pmid FROM papers p
               JOIN claim_papers cp ON cp.paper_id = p.id AND cp.claim_id = %s
               WHERE lower(p.doi) = %s OR p.pmid = %s LIMIT 1""", (claim_id, doi, pmid)).fetchone() or {}
        fixed = {k: v for k, v in (overrides.get(key) or {}).items() if k in ("title", "year", "journal")}
        meta = {**meta, **fixed}
        out.append({"key": key, "stance": stance, "fields": fields, "title": meta.get("title") or entry.get("title"),
                    "year": meta.get("year"), "journal": meta.get("journal"),
                    "url": paper_url(meta.get("doi") or doi, meta.get("pmid") or pmid),
                    "metadata_corrected": sorted(fixed)})
    return out


def score_claim(conn, claim_id: str, cfg: dict, write: bool = True) -> dict:
    claim = conn.execute("SELECT statement FROM claims WHERE id = %s", (claim_id,)).fetchone()
    papers = load_evidence(conn, claim_id)
    results = {mode: combine(papers, cfg, mode) for mode in MODES}
    main = results["full"]
    value = lambda p, f: (p["fields"].get(f) or {}).get("value", "")
    evidence = [{
        "key": p["key"], "title": p["title"], "year": p["year"], "journal": p["journal"], "url": p["url"],
        "study_design": value(p, "study_design"), "sample_size": int(value(p, "sample_size")) if value(p, "sample_size") else None,
        "training_status": value(p, "training_status"), "stance": p["stance"],
        "stance_quote": (p["fields"].get("stance") or {}).get("quote", ""),
        "weight": paper_weight(p["fields"], cfg),
        **({"metadata_corrected": p["metadata_corrected"]} if p["metadata_corrected"] else {}),
    } for p in papers]
    evidence.sort(key=lambda e: -e["weight"]["total"])
    sens = {m: {k: results[m][k] for k in ("verdict", "probability", "interval")} for m in cfg["sensitivity"]["modes"]}
    out = {
        "claim_id": claim_id, "statement": claim["statement"] if claim else None,
        **{k: main[k] for k in ("verdict", "probability")}, "interval_90": main["interval"],
        **{k: main[k] for k in ("confidence", "agreement", "support_weight", "contradict_weight", "neutral_weight")},
        "n_papers": len(evidence),
        "sensitivity": {**sens, "verdict_changes": any(s["verdict"] != main["verdict"] for s in sens.values())},
        "evidence": evidence,
        "method": {"scoring_version": cfg["version"], "config_sha": cfg["sha"],
                   "beta": {"alpha": main["alpha"], "beta": main["beta"], "prior": cfg["beta"]["prior"]},
                   "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "git": _git_state()},
    }
    if write:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        path = OUT_DIR / f"{claim_id}.json"
        path.write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n")
        out["path"] = str(path.relative_to(ROOT))
    return out


def score_claims(claim_ids: list[str], write: bool = True) -> list[dict]:
    cfg = load_config()
    with connect() as conn:
        return [score_claim(conn, c, cfg, write) for c in claim_ids]


def print_score(s: dict) -> None:
    lo, hi = s["interval_90"]
    print(f"{s['claim_id']}: {s['statement']}")
    print(f"  verdict {s['verdict']} · P = {s['probability']:.2f} (90% interval {lo:.2f}–{hi:.2f}) · "
          f"confidence {s['confidence']} · agreement {s['agreement']:.2f}")
    print(f"  weight: supports {s['support_weight']:.2f} · contradicts {s['contradict_weight']:.2f} · "
          f"neutral {s['neutral_weight']:.2f} · {s['n_papers']} papers")
    for e in s["evidence"]:
        w = e["weight"]
        print(f"    {e['stance']:12} w={w['total']:.2f} ({w['design']:g}×{w['population']:g}×{w['size']:.2f})  "
              f"{e['study_design'] or '?':17} n={e['sample_size'] or '?':<5} {e['training_status'] or '?':9} "
              f"{(e['title'] or '')[:55]}")
    for mode in ("equal", "design_only"):
        m = s["sensitivity"].get(mode)
        if m:
            flag = "  ← verdict changes" if m["verdict"] != s["verdict"] else ""
            print(f"  sensitivity {mode:12} {m['verdict']:21} P = {m['probability']:.2f}{flag}")
    print(f"  → {s['path']}\n" if "path" in s else "")
