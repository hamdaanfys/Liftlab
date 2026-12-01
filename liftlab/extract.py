"""`liftlab extract <claim>`: pull study facts out of each paper's abstract, with verbatim quotes.

The abstract is split into numbered sentences. Each field answer names the sentence(s) that
state it, and the quote is filled in from those sentences, so it is always verbatim; a value
with no valid sentence is stored empty with the reason. Small LLM calls, run one at a time:
design, population, comparison and main finding, then stance in two steps (pick the result
sentences; label them with the claim's stance rule). The owner's reviewed values (`liftlab
review`) live in evals/extractions/<claim>.yaml and are what `liftlab eval extract` scores against.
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

PROMPT_VERSION = "extract-v2"  # bump on any change to a prompt, schema or the sentence splitter

ROOT = Path(__file__).resolve().parent.parent
TRUTH_DIR = ROOT / "evals" / "extractions"

STUDY_DESIGNS = ["meta_analysis", "systematic_review", "narrative_review", "rct", "crossover",
                 "cohort", "cross_sectional", "case_control", "other"]
STANCES = ["supports", "contradicts", "mixed", "neutral"]

# Why a value was removed; the eval reports how often each removal was right or wrong.
# (number_not_in_sentence and verifier_rejected come from extract-v3, kept in git but not frozen.)
DROP_REASONS = ("no_quote", "quote_not_verbatim", "number_not_in_sentence", "verifier_rejected")
# Free-text fields whose v2+ wording the owner did not review; the eval reports them as not scored.
NOT_SCORED_FROM_V2 = ("conditions_compared", "outcome_measure", "main_finding")
NOT_SCORED_NOTE = "not scored from v2 onward (free-text wording; not human-reviewed)"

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
The abstract is given as numbered sentences. Use only what the abstract states. For every
field, first list in <field>_sentences the number(s) of the sentence(s) that state it, then
give the value. If the abstract does not state it, give [] and "". Never guess."""

# Each call: the fields it fills, and one instruction line per field. Stance has its own two calls.
CALLS: dict[str, dict[str, str]] = {
    "design": {
        "study_design": (
            "how the study was done. meta_analysis: pools data from several studies statistically, or "
            "runs a meta-regression, even if it is also called a systematic review. systematic_review: "
            "systematic literature search, with no pooling or meta-regression. narrative_review: a review "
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
    "finding": {
        "main_finding": "the paper's main result about muscle size or lean mass, in one sentence of your own.",
    },
}

STANCE_SENTENCES_SYSTEM = """You read the abstract of a research paper on exercise or nutrition,
given as numbered sentences, and find the sentences that state its main result."""

STANCE_SENTENCES_SCHEMA = {
    "type": "object",
    "properties": {"result_sentences": {"type": "array", "items": {"type": "integer"}, "minItems": 1}},
    "required": ["result_sentences"],
}

STANCE_LABEL_SYSTEM = """You judge where a paper's result stands on a claim, using the definitions
given. Judge only from the sentences given."""

STANCE_LABEL_SCHEMA = {
    "type": "object",
    "properties": {"stance": {"type": "string", "enum": STANCES}},
    "required": ["stance"],
}


def call_schema(fields: list[str]) -> dict:
    props = {}
    for f in fields:
        kind, allowed = FIELDS[f]
        props[f"{f}_sentences"] = {"type": "array", "items": {"type": "integer"}}
        props[f] = {"type": "string", "enum": [*allowed, ""]} if kind == "enum" else {"type": "string"}
    return {"type": "object", "properties": props, "required": list(props)}


def numbered(sentences: list[str]) -> str:
    return "\n".join(f"[{i}] {s}" for i, s in enumerate(sentences, 1))


def call_prompt(call: str, paper: dict, claim: dict, sentences: list[str]) -> str:
    lines = [f"Paper title: {paper['title']}", f"Abstract:\n{numbered(sentences)}", ""]
    if call == "finding":
        lines += [f"Claim: {claim['statement']}", ""]
    lines.append("Fields:")
    lines += [f"- {f}: {instr}" for f, instr in CALLS[call].items()]
    return "\n".join(lines)


def stance_sentences_prompt(paper: dict, rule: dict, sentences: list[str]) -> str:
    return (f"Claim: {rule['claim']}\n\n"
            f"Paper title: {paper['title']}\n"
            f"Abstract:\n{numbered(sentences)}\n\n"
            "result_sentences: the number(s) of the sentence(s) that state the paper's main result on "
            "the claim's question, usually 1-3 sentences.")


def stance_label_prompt(rule: dict, result: list[str]) -> str:
    definitions = "\n".join(f"- {s}: {rule[s]}" for s in STANCES)
    return (f"Claim: {rule['claim']}\n\n"
            f"Definitions:\n{definitions}\n\n"
            "The paper's main result:\n" + "\n".join(result) + "\n\n"
            "stance: the definition that fits this result.")


# ── sentences ────────────────────────────────────────────────────────────────

_ABBREV = re.compile(r"\b(?:e\.g|i\.e|vs|et al|approx|cf|ca|Fig|ref)\.$", re.I)
_BOUNDARY = re.compile(r"(?<=[.!?])[\"')\]]?\s+(?=[A-Z0-9(\[\"'])")


def split_sentences(abstract: str) -> list[str]:
    """The abstract's sentences, in order. Breaks after . ! ? before a capital, digit or bracket,
    except after abbreviations like "e.g." or "vs."; each line (PubMed section) starts a new one."""
    out = []
    for para in abstract.splitlines():
        pos, pieces = 0, []
        for m in _BOUNDARY.finditer(para):
            pieces.append(para[pos:m.end()].strip())
            pos = m.end()
        pieces.append(para[pos:].strip())
        for i, piece in enumerate(p for p in pieces if p):
            if i and _ABBREV.search(out[-1]):
                out[-1] += " " + piece
            else:
                out.append(piece)
    return out


def sentences_quote(numbers: list, sentences: list[str]) -> str:
    """The chosen sentences as one quote: adjacent ones joined by a space, gaps by " ... "."""
    valid = sorted({n for n in numbers if isinstance(n, int) and 1 <= n <= len(sentences)})
    quote, prev = "", None
    for n in valid:
        quote += ("" if prev is None else " " if n == prev + 1 else " ... ") + sentences[n - 1]
        prev = n
    return quote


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

def extract_paper(llm: LLMClient, claim: dict, rule: dict, paper: dict) -> tuple[dict, dict]:
    """({field: (value, quote, dropped_reason)}, {call: raw model output}). One call at a time."""
    sentences = split_sentences(paper["abstract"])
    fields, raw = {}, {"sentences": sentences}
    for call, instructions in CALLS.items():
        out = complete_json(llm, call_prompt(call, paper, claim, sentences), call_schema(list(instructions)),
                            system=SYSTEM)
        raw[call] = out
        for f in instructions:
            quote = sentences_quote(out.get(f"{f}_sentences") or [], sentences)
            fields[f] = check_field(f, str(out.get(f, "")), quote, paper["abstract"])

    # Stance in two steps: pick the result sentences, then label only those with the stance rule.
    picked = complete_json(llm, stance_sentences_prompt(paper, rule, sentences), STANCE_SENTENCES_SCHEMA,
                           system=STANCE_SENTENCES_SYSTEM)
    raw["stance_sentences"] = picked
    numbers = sorted({n for n in picked.get("result_sentences") or []
                      if isinstance(n, int) and 1 <= n <= len(sentences)})
    if not numbers:
        raw["stance"], fields["stance"] = {}, ("", "", "no_quote")
        return fields, raw
    label = complete_json(llm, stance_label_prompt(rule, [sentences[n - 1] for n in numbers]),
                          STANCE_LABEL_SCHEMA, system=STANCE_LABEL_SYSTEM)
    raw["stance"] = label
    fields["stance"] = check_field("stance", str(label.get("stance", "")), sentences_quote(numbers, sentences),
                                   paper["abstract"])
    return fields, raw


def paper_key(doi: str | None, pmid: str | None) -> str:
    """How truth files key a paper: its DOI, or "pmid:<id>" if it has none."""
    return doi or f"pmid:{pmid}"


def select_papers(conn, claim_id: str, gold: bool, keys: list[str]) -> list[dict]:
    """Linked papers by key (DOI, or "pmid:<id>"); with `gold`, the claim's gold papers."""
    if gold:
        from liftlab.evals import load_gold

        keys = [g["key"] for g in load_gold(claim_id)]
    keys = [k if k.startswith("pmid:") else normalize_doi(k) for k in keys]
    rows = conn.execute(
        """SELECT p.id, lower(p.doi) AS doi, p.pmid, p.title, p.year, p.abstract
           FROM claim_papers cp JOIN papers p ON p.id = cp.paper_id
           WHERE cp.claim_id = %s AND (lower(p.doi) = ANY(%s) OR 'pmid:' || p.pmid = ANY(%s))""",
        (claim_id, keys, keys),
    ).fetchall()
    for r in rows:
        r["key"] = next(k for k in keys if k in (r["doi"], f"pmid:{r['pmid']}"))
    missing = set(keys) - {r["key"] for r in rows}
    if missing:
        raise SystemExit(f"Not linked to {claim_id}: {', '.join(sorted(missing))}")
    order = {k: i for i, k in enumerate(keys)}
    return sorted(rows, key=lambda r: order[r["key"]])


def run_extract(claim_id: str, gold: bool = False, dois: list[str] = (), force: bool = False, log=print) -> None:
    llm = get_client()
    with connect() as conn:
        claim = conn.execute("SELECT id, statement FROM claims WHERE id = %s", (claim_id,)).fetchone()
        if not claim:
            raise SystemExit(f"No claim with id {claim_id!r}")
        rule = stance_rule(claim_id)
        papers = select_papers(conn, claim_id, gold, list(dois))
        log(f"Extracting {len(papers)} papers for {claim_id} with {llm.model} ({PROMPT_VERSION}), "
            f"{len(CALLS) + 2} calls each, one at a time…")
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
                fields, raw = extract_paper(llm, claim, rule, paper)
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


def latest_extractions(conn, claim_id: str, prompt_version: str | None = None) -> list[dict]:
    """Each paper's most recent extraction for the claim (optionally of one prompt version),
    with its fields as {name: row}."""
    exts = conn.execute(
        """SELECT DISTINCT ON (e.paper_id) e.*, lower(p.doi) AS doi, p.pmid, p.title, p.year, p.abstract
           FROM extractions e JOIN papers p ON p.id = e.paper_id
           WHERE e.claim_id = %s AND (%s::text IS NULL OR e.prompt_version = %s)
           ORDER BY e.paper_id, e.created_at DESC""",
        (claim_id, prompt_version, prompt_version),
    ).fetchall()
    for e in exts:
        e["key"] = paper_key(e["doi"], e["pmid"])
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


STANCE_KEYS = ("claim", *STANCES)


def stance_rule(claim_id: str) -> dict:
    """The owner's stance definitions for the claim, as sent to the model. Only the claim and the
    four definitions are used; anything else under stance_rule (e.g. notes) stays out of prompts."""
    rule = load_truth(claim_id).get("stance_rule") or {}
    missing = [k for k in STANCE_KEYS if not rule.get(k)]
    if missing:
        raise SystemExit(f"{truth_path(claim_id).relative_to(ROOT)}: stance_rule needs {', '.join(missing)}")
    return {k: " ".join(str(rule[k]).split()) for k in STANCE_KEYS}
