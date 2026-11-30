"""`liftlab extract <claim>`: pull study facts out of each paper's abstract, with verbatim quotes.

Four small LLM calls per paper (design, population, comparison, findings + stance), run one at
a time. A field keeps its value only if the model quoted the abstract verbatim; otherwise it is
stored empty with the reason. The owner's reviewed values (`liftlab review`) live in
evals/extractions/<claim>.yaml and are what `liftlab eval extract` scores against.
"""

import hashlib
import json
import re
import time
import unicodedata
from pathlib import Path

import yaml

from liftlab.db import connect
from liftlab.llm import LLMClient, complete_json, get_client
from liftlab.sources import fetch_pubmed, normalize_doi, pubmed_ids_for_dois

PROMPT_VERSION = "extract-v1"  # bump on any change to a prompt or schema below

ROOT = Path(__file__).resolve().parent.parent
TRUTH_DIR = ROOT / "evals" / "extractions"

STUDY_DESIGNS = ["meta_analysis", "systematic_review", "narrative_review", "rct", "crossover",
                 "cohort", "cross_sectional", "case_control", "other"]
STANCES = ["supports", "contradicts", "mixed", "neutral"]

# name → (kind, allowed values for enums). Order is the review order (stance is asked first).
FIELDS: dict[str, tuple[str, list[str] | None]] = {
    "study_design": ("enum", STUDY_DESIGNS),
    "sample_size": ("int", None),
    "duration_weeks": ("number", None),
    "training_status": ("enum", ["trained", "untrained", "mixed"]),
    "sex": ("enum", ["male", "female", "mixed"]),
    "age_range": ("text", None),
    "conditions_compared": ("text", None),
    "outcome_measure": ("text", None),
    "main_finding": ("text", None),
    "stance": ("enum", STANCES),
}

SYSTEM = """You extract facts from the abstract of a research paper on exercise or nutrition.
Use only what the abstract states. For every field, first copy into <field>_quote the exact
words from the abstract that state it, character for character, then give the value.
If the abstract does not state it, leave both the quote and the value as "". Never guess."""

# Each call: the fields it fills, and one instruction line per field.
CALLS: dict[str, dict[str, str]] = {
    "design": {
        "study_design": (
            "how the study was done. meta_analysis: statistically pools results of several studies. "
            "systematic_review: systematic literature search, no pooling. narrative_review: a review "
            "without a systematic search. rct: participants randomly assigned to groups. crossover: the "
            "same participants do every condition in turn. cohort, cross_sectional, case_control: "
            "observational designs. other: anything else."),
        "sample_size": ("number of participants, as a whole number. For a review or meta-analysis, the "
                        "total participants across included studies, only if the abstract gives it."),
        "duration_weeks": ("length of the intervention in weeks, as a number (convert days or months to "
                           "weeks; 0 for a single session). Leave empty for reviews unless one length is stated."),
    },
    "population": {
        "training_status": ("trained (resistance-trained or experienced lifters), untrained (no recent "
                            "resistance training), or mixed (both)."),
        "sex": "male, female, or mixed.",
        "age_range": "participants' ages as stated, with units, e.g. \"18-30 years\" or \"mean 24 ± 4 years\".",
    },
    "comparison": {
        "conditions_compared": ("the groups or conditions compared, in a few words, e.g. \"creatine vs "
                                "placebo\"."),
        "outcome_measure": ("how muscle size or lean mass was measured, e.g. \"muscle thickness by "
                            "ultrasound\" or \"lean mass by DXA\"."),
    },
    "findings": {
        "main_finding": "the paper's main result about muscle size or lean mass, in one sentence of your own.",
        "stance": ("toward the claim: supports, contradicts, mixed (evidence both ways), or neutral (the "
                   "paper doesn't address the claim)."),
    },
}


def call_schema(fields: list[str]) -> dict:
    props = {}
    for f in fields:
        kind, allowed = FIELDS[f]
        props[f"{f}_quote"] = {"type": "string"}
        props[f] = {"type": "string", "enum": [*allowed, ""]} if kind == "enum" else {"type": "string"}
    return {"type": "object", "properties": props, "required": list(props)}


def call_prompt(call: str, paper: dict, claim: dict) -> str:
    lines = [f"Paper title: {paper['title']}", f"Abstract: {paper['abstract']}", ""]
    if call == "findings":
        lines += [f"Claim: {claim['statement']}", ""]
    lines.append("Fields:")
    lines += [f"- {f}: {instr}" for f, instr in CALLS[call].items()]
    return "\n".join(lines)


# ── quotes and values ────────────────────────────────────────────────────────

_CHAR_MAP = str.maketrans({"‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
                           "‘": "'", "’": "'", "“": '"', "”": '"'})


def _normalize(text: str) -> tuple[str, list[int]]:
    """Lowercased text with unified dashes/quotes and single spaces, plus each char's original index."""
    out, index = [], []
    for i, ch in enumerate(text):
        for c in unicodedata.normalize("NFKC", ch).translate(_CHAR_MAP).lower():
            if c.isspace():
                if not out or out[-1] == " ":
                    continue
                c = " "
            out.append(c)
            index.append(i)
    return "".join(out), index


def quote_spans(quote: str, abstract: str) -> list[tuple[int, int]] | None:
    """Where `quote` sits in `abstract` (original char offsets), or None if it isn't verbatim.

    Matching ignores case, whitespace and dash/quote styles. A quote may join pieces with "...";
    each piece must appear, in order.
    """
    norm_abs, index = _normalize(abstract)
    spans, pos = [], 0
    for piece in re.split(r"\.\.\.|…", quote):
        norm_piece = _normalize(piece)[0].strip(" .,;:\"'")
        if not norm_piece:
            continue
        found = norm_abs.find(norm_piece, pos)
        if found < 0:
            return None
        end = found + len(norm_piece)
        spans.append((index[found], index[end - 1] + 1))
        pos = end
    return spans or None


def parse_value(field: str, raw: str) -> str | None:
    """The canonical string for a field value, '' for not reported, or None if it's invalid."""
    kind, allowed = FIELDS[field]
    raw = (raw or "").strip()
    if not raw:
        return ""
    if kind == "enum":
        v = raw.lower().replace("-", "_").replace(" ", "_")
        return v if v in allowed else None
    if kind in ("int", "number"):
        nums = re.findall(r"\d+(?:\.\d+)?", raw.replace(",", ""))
        if len(nums) != 1:
            return None
        x = float(nums[0])
        if kind == "int":
            return str(int(x)) if x.is_integer() and x > 0 else None
        return f"{x:g}"
    return raw


def same_text(a: str, b: str) -> bool:
    """Free-text values match if equal up to case and whitespace."""
    return " ".join(a.lower().split()) == " ".join(b.lower().split())


def check_field(field: str, value: str, quote: str, abstract: str) -> tuple[str, str, str | None]:
    """(value, quote, dropped_reason): the value survives only with a verbatim quote."""
    parsed = parse_value(field, value)
    quote = (quote or "").strip()
    if parsed is None:
        return "", "", "invalid_value"
    if not parsed:
        return "", "", None
    if not quote:
        return "", "", "no_quote"
    if quote_spans(quote, abstract) is None:
        return "", "", "quote_not_verbatim"
    return parsed, quote, None


# ── abstracts ────────────────────────────────────────────────────────────────

def ensure_abstract(conn, paper: dict, log=print) -> str | None:
    """'stored' if the paper has an abstract; else fetch it from PubMed, save it and return 'pubmed'."""
    if paper["abstract"]:
        return "stored"
    pmids = [paper["pmid"]] if paper["pmid"] else (pubmed_ids_for_dois([paper["doi"]]) if paper["doi"] else [])
    found = [p for p in fetch_pubmed(pmids) if p.abstract] if pmids else []
    if not found:
        log(f"  ! no abstract in the database or PubMed: {paper['title'][:70]}")
        return None
    paper["abstract"] = found[0].abstract
    conn.execute("UPDATE papers SET abstract = %s, pmid = COALESCE(pmid, %s) WHERE id = %s",
                 (found[0].abstract, found[0].pmid, paper["id"]))
    return "pubmed"


# ── command ──────────────────────────────────────────────────────────────────

def extract_paper(llm: LLMClient, claim: dict, paper: dict) -> tuple[dict, dict]:
    """({field: (value, quote, dropped_reason)}, {call: raw model output}). One call at a time."""
    fields, raw = {}, {}
    for call, instructions in CALLS.items():
        out = complete_json(llm, call_prompt(call, paper, claim), call_schema(list(instructions)), system=SYSTEM)
        raw[call] = out
        for f in instructions:
            fields[f] = check_field(f, str(out.get(f, "")), str(out.get(f"{f}_quote", "")), paper["abstract"])
    return fields, raw


def select_papers(conn, claim_id: str, gold: bool, dois: list[str]) -> list[dict]:
    if gold:
        from liftlab.evals import load_gold

        dois = [g["doi"] for g in load_gold(claim_id)]
    dois = [normalize_doi(d) for d in dois]
    rows = conn.execute(
        """SELECT p.id, lower(p.doi) AS doi, p.pmid, p.title, p.year, p.abstract
           FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
           WHERE cp.claim_id = %s AND lower(p.doi) = ANY(%s)""",
        (claim_id, dois),
    ).fetchall()
    missing = set(dois) - {r["doi"] for r in rows}
    if missing:
        raise SystemExit(f"Not linked to {claim_id}: {', '.join(sorted(missing))}")
    order = {d: i for i, d in enumerate(dois)}
    return sorted(rows, key=lambda r: order[r["doi"]])


def run_extract(claim_id: str, gold: bool = False, dois: list[str] = (), force: bool = False, log=print) -> None:
    llm = get_client()
    with connect() as conn:
        claim = conn.execute("SELECT id, statement FROM claims WHERE id = %s", (claim_id,)).fetchone()
        if not claim:
            raise SystemExit(f"No claim with id {claim_id!r}")
        papers = select_papers(conn, claim_id, gold, list(dois))
        log(f"Extracting {len(papers)} papers for {claim_id} with {llm.model} ({PROMPT_VERSION}), "
            f"{len(CALLS)} calls each, one at a time…")
        start = time.monotonic()
        for i, paper in enumerate(papers, 1):
            log(f"\n[{i}/{len(papers)}] {paper['title'][:90]} ({paper['year'] or 'n.d.'})")
            done = conn.execute(
                "SELECT 1 FROM extractions WHERE claim_id = %s AND paper_id = %s AND model = %s "
                "AND prompt_version = %s", (claim_id, paper["id"], llm.model, PROMPT_VERSION)).fetchone()
            if done and not force:
                log("  already extracted with this model and prompt version (--force to redo)")
                continue
            source = ensure_abstract(conn, paper, log)
            if not source:
                continue
            t0 = time.monotonic()
            try:
                fields, raw = extract_paper(llm, claim, paper)
            except Exception as e:
                log(f"  ! extraction failed: {e}")
                continue
            with conn.transaction():
                ext_id = conn.execute(
                    """INSERT INTO extractions (claim_id, paper_id, model, prompt_version, abstract_source,
                                                abstract_sha, raw)
                       VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id""",
                    (claim_id, paper["id"], llm.model, PROMPT_VERSION, source,
                     hashlib.sha256(paper["abstract"].encode()).hexdigest(), json.dumps(raw)),
                ).fetchone()["id"]
                for f, (value, quote, dropped) in fields.items():
                    conn.execute(
                        "INSERT INTO extraction_fields (extraction_id, field, value, quote, dropped_reason) "
                        "VALUES (%s, %s, %s, %s, %s)", (ext_id, f, value, quote, dropped))
            for f, (value, _, dropped) in fields.items():
                log(f"  {f:<20} {value or '—'}{f'  (dropped: {dropped})' if dropped else ''}")
            log(f"  {time.monotonic() - t0:.0f} s")
        log(f"\nDone in {(time.monotonic() - start) / 60:.1f} min.")


def latest_extractions(conn, claim_id: str) -> list[dict]:
    """Each paper's most recent extraction for the claim, with its fields as {name: row}."""
    exts = conn.execute(
        """SELECT DISTINCT ON (e.paper_id) e.*, lower(p.doi) AS doi, p.title, p.year, p.abstract
           FROM extractions e JOIN papers p ON p.id = e.paper_id
           WHERE e.claim_id = %s ORDER BY e.paper_id, e.created_at DESC""",
        (claim_id,),
    ).fetchall()
    for e in exts:
        e["fields"] = {r["field"]: r for r in conn.execute(
            "SELECT field, value, quote, dropped_reason FROM extraction_fields WHERE extraction_id = %s",
            (e["id"],)).fetchall()}
    return sorted(exts, key=lambda e: e["paper_id"])


# ── the owner's truth file ───────────────────────────────────────────────────

def truth_path(claim_id: str) -> Path:
    return TRUTH_DIR / f"{claim_id}.yaml"


def load_truth(claim_id: str) -> dict:
    path = truth_path(claim_id)
    if not path.exists():
        raise SystemExit(f"No truth file {path.relative_to(ROOT)}: write the claim's stance rule there first")
    data = yaml.safe_load(path.read_text()) or {}
    data.setdefault("papers", {})
    data["papers"] = data["papers"] or {}
    return data


def save_truth(claim_id: str, data: dict) -> None:
    path = truth_path(claim_id)
    lines = path.read_text().splitlines()
    header = lines[:next((i for i, l in enumerate(lines) if not l.startswith("#")), len(lines))]
    body = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    path.write_text("\n".join(header) + "\n" + body)
