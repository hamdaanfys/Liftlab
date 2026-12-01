"""`liftlab review <claim>`: the owner approves or corrects each extracted field.

Answers go to evals/extractions/<claim>.yaml and become the ground truth for `eval extract`.
Stance is asked blind and first: the owner gives their own stance from the abstract before
seeing any of the model's answers. Other fields show the model's answer and ask for approval.
"""

import sys
import textwrap
from datetime import date

from liftlab.db import connect
from liftlab.extract import (FIELDS, NOT_SCORED_FROM_V2, PROMPT_VERSION, latest_extractions, load_truth, normalize_doi,
                             parse_value, quote_spans, same_text, save_truth, truth_path)

WIDTH = 96
STANCE_KEYS = {"s": "supports", "c": "contradicts", "m": "mixed", "n": "neutral"}
BOLD, PLAIN = ("\033[1m", "\033[0m") if sys.stdout.isatty() else ("", "")


class Quit(Exception):
    pass


def ask(prompt: str, valid: set[str] | None = None) -> str:
    """One line of input; 'q' quits the review. With `valid`, re-asks until the answer is in it."""
    while True:
        try:
            answer = input(prompt).strip()
        except EOFError:
            raise Quit
        if answer.lower() == "q":
            raise Quit
        if valid is None or answer.lower() in valid:
            return answer


def wrap(text: str, indent: str = "    ") -> str:
    return textwrap.fill(text, width=WIDTH, initial_indent=indent, subsequent_indent=indent)


def show_abstract(abstract: str, quotes: list[str] = ()) -> None:
    """Print the abstract, with the given quotes in bold."""
    spans = sorted(s for q in quotes if q for s in (quote_spans(q, abstract) or []))
    out, pos = [], 0
    for start, end in spans:
        if start < pos:
            start = pos
        if start >= end:
            continue
        out += [abstract[pos:start], BOLD, abstract[start:end], PLAIN]
        pos = end
    out.append(abstract[pos:])
    print(wrap("".join(out)))
    print()


def model_answer(ext: dict, field: str) -> tuple[str, str, str | None, str]:
    """(kept value, quote, dropped_reason, the model's raw value)."""
    row = ext["fields"].get(field) or {"value": "", "quote": "", "dropped_reason": None}
    raw = str(next((out[field] for out in ext["raw"].values() if isinstance(out, dict) and field in out), ""))
    return row["value"], row["quote"], row["dropped_reason"], raw


def describe(value: str, quote: str, dropped: str | None, raw: str) -> str:
    if value:
        return f"{value}\n" + wrap(f"“{quote}”", "      ")
    if dropped:
        return f"— (dropped: {dropped}; model said {raw!r})"
    return "— (not reported)"


def ask_quote(abstract: str, model_quote: str) -> str:
    """A quote that is verbatim in the abstract; Enter keeps the model's (if it has one)."""
    hint = "Enter = keep the model's quote, or paste one" if model_quote else "paste from the abstract"
    while True:
        q = ask(f"    quote ({hint}): ")
        if not q and model_quote:
            return model_quote
        if q and quote_spans(q, abstract):
            return q
        print("    not found verbatim in the abstract; try again")


def ask_value(field: str) -> str:
    kind, allowed = FIELDS[field]
    hint = "/".join(allowed) if allowed else {"int": "whole number", "number": "number", "text": "text"}[kind]
    while True:
        v = parse_value(field, ask(f"    {field} ({hint}): "))
        if v:
            return v
        print("    not a valid value; try again")


def entry(ext: dict, field: str, value: str, quote: str, status: str, **extra) -> dict:
    m_value, m_quote, dropped, raw = model_answer(ext, field)
    e = {"value": value, "quote": quote, "status": status, "model_value": m_value, "model_quote": m_quote}
    if dropped:
        e.update(model_dropped=dropped, model_raw=raw)
    return {**e, **extra, "model": ext["model"], "prompt_version": ext["prompt_version"],
            "reviewed": date.today().isoformat()}


def pending_fields(ext: dict, truth: dict) -> list[tuple[str, str]]:
    """[(field, 'review' | 'wording')]: unreviewed fields, and free-text answers that differ in
    wording from an already reviewed value (asked as "same meaning?")."""
    out = []
    for f, (kind, _) in FIELDS.items():
        t = truth.get(f)
        value = model_answer(ext, f)[0]
        if t is None:
            out.append((f, "review"))
        elif (kind == "text" and f not in NOT_SCORED_FROM_V2 and value and t["value"] and not same_text(value, t["value"])
              and not any(same_text(value, v) for v in t.get("accepted", []) + t.get("rejected", []))):
            out.append((f, "wording"))
    return out


def review_stance(ext: dict, rule: dict) -> dict:
    print(f"  {BOLD}Stance (blind){PLAIN}: your call first; the model's answer comes after.")
    for k in ("supports", "contradicts", "mixed", "neutral"):
        print(textwrap.fill(f"{k}: {rule.get(k, '')}", width=WIDTH, initial_indent="    · ",
                            subsequent_indent="      "))
    key = ask("    your stance [s=supports, c=contradicts, m=mixed, n=neutral, k=skip, q=quit]: ",
              set(STANCE_KEYS) | {"k"}).lower()
    if key == "k":
        return {}
    mine = STANCE_KEYS[key]
    m_value, m_quote, dropped, raw = model_answer(ext, "stance")
    verdict = "agrees" if m_value == mine else "differs"
    print(f"    model: {describe(m_value, m_quote, dropped, raw)}  ({verdict})")
    quote = ask_quote(ext["abstract"], m_quote)
    return {"stance": entry(ext, "stance", mine, quote, "approved" if m_value == mine else "corrected",
                            blind=True)}


def review_field(ext: dict, field: str) -> dict | None:
    m_value, m_quote, dropped, raw = model_answer(ext, field)
    print(f"  {BOLD}{field}{PLAIN}: {describe(m_value, m_quote, dropped, raw)}")
    key = ask("    [Enter=approve, e=edit, x=not reported, s=skip, q=quit] ", {"", "e", "x", "s"}).lower()
    if key == "s":
        return None
    if key == "":
        return entry(ext, field, m_value, m_quote, "approved")
    if key == "x":
        return entry(ext, field, "", "", "approved" if not m_value else "corrected")
    value = ask_value(field)
    quote = ask_quote(ext["abstract"], m_quote)
    status = "approved" if (value, quote) == (m_value, m_quote) else "corrected"
    return entry(ext, field, value, quote, status)


def review_wording(ext: dict, field: str, t: dict) -> None:
    value = model_answer(ext, field)[0]
    print(f"  {BOLD}{field}{PLAIN} (new wording)")
    print(wrap(f"reviewed: {t['value']}"))
    print(wrap(f"model now: {value}"))
    key = ask("    same meaning? [y/n, s=skip, q=quit] ", {"y", "n", "s"}).lower()
    if key != "s":
        t.setdefault("accepted" if key == "y" else "rejected", []).append(value)


def review(claim_id: str, dois: list[str] = ()) -> None:
    data = load_truth(claim_id)
    rule = data.get("stance_rule") or {}
    wanted = {d if d.startswith("pmid:") else normalize_doi(d) for d in dois}
    with connect() as conn:
        claim = conn.execute("SELECT statement FROM claims WHERE id = %s", (claim_id,)).fetchone()
        exts = [e for e in latest_extractions(conn, claim_id) if not wanted or e["key"] in wanted]
    todo = [(e, p) for e in exts if (p := pending_fields(e, (data["papers"].get(e["key"]) or {}).get("fields", {})))]
    if not todo:
        print(f"Nothing to review for {claim_id}: every extracted field has a reviewed value.")
        return
    print(f"{claim_id}: {claim['statement']}")
    print(f"{len(todo)} paper(s) to review. Answers are saved to {truth_path(claim_id).name} after each field.\n")
    try:
        for i, (ext, pending) in enumerate(todo, 1):
            paper = data["papers"].setdefault(ext["key"], {"title": ext["title"], "fields": {}})
            truth = paper["fields"]
            print("━" * WIDTH)
            print(f"[{i}/{len(todo)}] {ext['title']} ({ext['year'] or 'n.d.'})")
            print(f"    {'doi:' + ext['doi'] if ext['doi'] else ext['key']} · extraction {ext['id']} · {ext['model']} · {ext['prompt_version']}"
                  + ("" if ext["prompt_version"] == PROMPT_VERSION else f" (current: {PROMPT_VERSION})"))
            print()
            names = [f for f, _ in pending]
            if "stance" in names and "stance" not in truth:
                # Blind: the abstract without any of the model's quotes, before any model answer.
                show_abstract(ext["abstract"])
                truth.update(review_stance(ext, rule))
                save_truth(claim_id, data)
                print()
            rest = [(f, how) for f, how in pending if f != "stance"]  # stance is only asked blind
            if not rest:
                continue
            print("  Abstract, with the model's quotes in bold:")
            show_abstract(ext["abstract"], [ext["fields"][f]["quote"] for f in ext["fields"]])
            for f, how in rest:
                if how == "wording":
                    review_wording(ext, f, truth[f])
                elif (e := review_field(ext, f)) is not None:
                    truth[f] = e
                save_truth(claim_id, data)
            print()
    except Quit:
        print("\nStopped; answers so far are saved.")
    print(f"Truth file: {truth_path(claim_id).relative_to(truth_path(claim_id).parents[2])}")
