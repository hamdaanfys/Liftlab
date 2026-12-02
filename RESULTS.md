# LiftLab search pipeline: results on N13

Results as of 2026-11-30. The search setup is frozen at change 7 (git tag `n13-frozen`) and
was tested unchanged on a held-out claim, T2.

## What LiftLab does

LiftLab is a personal evidence engine for lifting and nutrition. The owner writes down claims
they believe, such as **N13: "You don't need a bulk to build muscle"**. A local AI pipeline then
finds the scientific papers that bear on each claim and ranks them, and the owner reviews the
result. Nothing the AI produces counts as final until a human approves it.

This document covers step 2 of the roadmap: **finding and ranking papers**. For one claim, the
search does the following:

1. A local LLM (qwen2.5:7b via Ollama) writes search queries.
2. OpenAlex and PubMed are searched with them. Duplicates are removed, and missing abstracts are
   filled in from PubMed.
3. Citation chaining: reviews that pass a structured check become seeds. Their references and
   the papers citing them are added.
4. A keyword pre-filter picks which papers the LLM judges, and the LLM checks each against the
   claim's criteria and labels its study type.
5. Papers are ranked so that those meeting every criterion come first, ordered by study type.

All of this was developed and measured on one claim, N13.

## Eval setup

### Gold set
`evals/gold_papers.yaml` lists 5 papers that any good search for N13 must find:

| Paper | Type |
|---|---|
| Murphy & Koehler 2022, *Energy deficiency impairs resistance training gains in lean mass but not strength* | meta-analysis |
| Helms et al. 2023, *Effect of small and large energy surpluses…* | RCT, trained lifters |
| Barakat et al. 2020, *Body recomposition: can trained individuals build muscle and lose fat at the same time?* | narrative review |
| Longland et al. 2016, *Higher compared with lower dietary protein during an energy deficit…* | RCT |
| Slater et al. 2019, *Is an energy surplus required to maximize skeletal muscle hypertrophy…?* | review |

### Metrics
`python -m liftlab eval search N13` reports the following metrics. Each result is saved to
`evals/results/`, and `eval history N13` compares runs.

- **Recall**: gold papers linked to the claim, out of 5.
- **Recall@10 / @20**: gold papers ranked in the top 10 / top 20.
- **Mean rank**: the average rank of the gold papers that were found. Lower is better. It only
  covers papers that were found, so compare it between runs with equal recall.
- **Precision@10 (P@10)**: relevant papers in the top 10. Gold papers count as relevant. The
  owner labels every other top-10 paper, and labels are saved in `evals/labels/N13.yaml` so later
  runs reuse them. P@10 is reported only once every top-10 paper is gold or labeled. The labeling
  rule is recorded in that file:

  > relevant = shows what happens to muscle/lean mass in healthy or resistance-trained people
  > at a given energy intake (deficit, maintenance or surplus).

  Under this rule, dieting-strategy trials in trained people count as relevant: flexible vs rigid
  dieting, intermittent energy restriction, and protein intake during a deficit. Trials in
  clinical or weight-loss populations do not, for example obese elderly people or MASLD patients.
- **Candidates / judged / runtime**: papers linked, papers the LLM judged, and wall-clock time.
  Runs use `scripts/measure.sh`, which also records the Ollama runner's peak memory. That stayed
  at about 3.6–4.7 GB throughout.

### Study-type spot-check
The LLM labels every judged paper as meta_analysis, rct, review or other. Higher types rank
higher, so a wrong label moves a paper. To check these labels, 30 judged papers were checked by
hand against the design stated in their title and abstract (`evals/spot_checks/N13_study_type.yaml`):

- a main set of 20 papers, taken from a random sample and including Helms 2023;
- an extra set of 10 papers.

`scripts/spot_check_study_type.py N13 [--rev <commit>]` re-judges both sets with the current
prompt, or with an older commit's prompt.

## Results

All runs use claim N13 and qwen2.5:7b. The table runs in chronological order. The early rows
(A–C) are a first round of experiments, before the changes were numbered.

| Run | What changed | Recall | @10 | @20 | Mean rank | P@10 | Candidates | Judged | Runtime |
|---|---|---|---|---|---|---|---|---|---|
| Baseline | LLM writes 3–5 queries; 0–100 relevance score | 3/5 | 3/5 | 3/5 | 6.3 | – | 67 | 67 | 6.0 min |
| A. Abstract backfill | Fill missing abstracts from PubMed instead of dropping papers | 3/5 | 3/5 | 3/5 | 6.3 | – | 67 | 67 | 3.3 min |
| B. Sub-question queries | Split the claim into sub-questions; 20 results per query | **2/5** | 1/5 | 2/5 | 8.5 | – | 62 | 62 | 6.2 min |
| C. Uncapped chaining * | Chain from every highly rated review, with no caps | 5/5 | 0/5 | 1/5 | 93.2 | – | 794 | 722 | > 1 h |
| 1. Vocabulary queries † | Revert B; translate gym terms into research terms and search both phrasings | 3/5 | 2/5 | 3/5 | 6.7 | – | 65 | 65 | 4.7 min |
| 2. Seed check + caps | Chain only from reviews meeting every criterion; 50 papers per seed | 5/5 | 1/5 | 2/5 | 41.0 | – | 225 | 225 | 31.4 min |
| 3. Structured judgment | Rank by criteria met + study type, replacing the 0–100 score | 5/5 | 1/5 | 2/5 | 52.2 | – | 482 | 482 | 80.1 min ‡ |
| 4. Keyword pre-filter | LLM judges only the top 150 papers by keyword score | 5/5 | 1/5 | 3/5 | 29.4 | – | 491 | 150 | 17.5 min |
| 5. Population criterion | Fourth criterion: trained, or healthy and not in a weight-loss program | 5/5 | 1/5 | 2/5 | 30.8 | 7/10 | 275 | 150 | 17.4 min |
| 6. Study-type prompt | Type definitions, examples and a quoted design sentence, in the criteria prompt | **3/5** | 1/5 | 2/5 | 31.3 | – § | 117 | 117 | 25.5 min |
| **7. Separate study-type call** | Criteria prompt back to change 5; study type in its own call | **5/5** | **2/5** | **3/5** | 33.0 | **8/10** | 267 | 150 | 40.6 min |

\* Stopped before every paper was judged. The numbers are provisional and no eval was saved.
† Run with `--no-chain`, because chaining had no caps yet.
‡ 54 min before a pause (slowed by memory swapping), plus 26 min resumed with `--resume`.
§ Not labeled, because change 7 replaced change 6 straight away.

Gold-paper ranks, in the order M&K · Helms · Barakat · Longland · Slater:

| Run | Ranks |
|---|---|
| C. Uncapped chaining | 22 · 15 · 73 · 279 · 77 |
| 4. Keyword pre-filter | 2 · 40 · 77 · 12 · 16 |
| 5. Population criterion | 2 · 19 · 50 · 29 · 54 |
| 6. Study-type prompt | 1 · 17 · not found · not found · 76 |
| 7. Separate study-type call | 1 · 9 · 67 · 18 · 70 |

Study-type spot-check (papers labeled wrong):

| Prompt | Main set (20) | Extra set (10) |
|---|---|---|
| Original prompt | 9 | 4 |
| Change 6 (in the criteria prompt) | 0 | 2 |
| Change 7 (separate call) | 1 | 1 |

## What each change taught us

- **A. Abstract backfill.** No change in recall. The two missing gold papers weren't being
  dropped for lack of an abstract; the queries never reached them. The change was kept because
  dropping papers without abstracts is wrong anyway.
- **B. Sub-question queries (regression).** Recall fell from 3/5 to 2/5. qwen2.5:7b split the
  claim into overlapping sub-questions and wrote near-duplicate queries, and doubling the results
  per query only added noise. Asking a 7B model to plan a search makes things worse. It does
  better with a simple prompt plus deterministic help, so this change was reverted.
- **C. Uncapped chaining.** This was the first time all 5 gold papers were found. Barakat and
  Longland are reachable only through the reference lists of other reviews, not through keyword
  search. But chaining from every highly rated review pulled in 794 papers, took over an hour,
  and buried the gold papers (mean rank 93). **Chaining solves recall; it needs to be narrow.**
- **1. Vocabulary queries.** Translating gym words (cut, bulk, recomp, trained lifters) into
  research vocabulary, and searching both phrasings, restored 3/5. That appears to be the most
  keyword search alone can reach for N13.
- **2. Seed check + caps.** Chaining only from reviews that meet every criterion, with at most 50
  papers per seed, kept recall at 5/5 with 225 candidates in about 30 min. Ranking was now the
  bottleneck: @10 was 1/5 and mean rank 41, because the 0–100 scores bunch up around a few values.
- **3. Structured judgment.** Yes/no criteria plus study type are easier to read and debug than
  a 0–100 score, but ranking didn't improve: mean rank rose to 52. Judging all 482 candidates
  also made the run slow, and memory pressure made it worse. The spot-check later showed why
  ranking suffered: the model labeled 9 of 20 RCTs as "other" when the randomization was stated
  only in the abstract. That pushed trials like Helms down.
- **4. Keyword pre-filter.** A cheap keyword score that picks the 150 papers for the LLM to judge
  cut runtime from 80 to 17.5 min, with no loss of recall. Mean rank improved to 29.4. Fewer
  off-topic papers were judged, and the keyword score now breaks ties between equal scores.
- **5. Population criterion.** The fourth criterion (trained, or healthy and not dieting for
  weight loss) is meant to push weight-loss and clinical trials out of the full-match tier. The
  7B model still passes some of them, for example the obese-elderly meta-analysis. P@10 was first
  measured here, at 7/10. Gold mean rank barely moved (29.4 → 30.8), so any gain is in what fills
  the top 10, which earlier runs didn't measure.
- **6. Study-type prompt (regression).** Definitions, examples and a required quote fixed the
  study-type labels: 13/30 wrong became 2/30. They also made the same call stricter on the
  unrelated criteria. On the 5 gold papers, "yes" answers fell from 17/20 to 11/20. Only 1 of 3
  candidate reviews passed the seed check, so Barakat and Longland were never chained, and recall
  fell to 3/5. Lesson: **with a 7B model, extra instructions in one call change its answers to
  every other question in that call.** Keep separate tasks in separate calls. A field name matters
  too: a field named `type_evidence` got label words back, while `design_quote` with an explicit
  instruction got real quotes.
- **7. Separate study-type call.** The criteria call was restored byte-for-byte to change 5's
  prompt, and study type got its own short call. This kept both gains: recall 5/5, the best
  @10 / @20 so far (2/5 and 3/5), P@10 8/10, and 2/30 study-type errors. The cost is runtime: two
  LLM calls per paper take 40.6 min, against 17.4 for change 5.

Change 7 was chosen over change 5 by a rule fixed before the run: higher recall first, then P@10,
then mean rank. Recall tied at 5/5, and change 7 won on P@10 (8/10 vs 7/10). Its mean rank is
slightly worse (33.0 vs 30.8).

## Final frozen setup (change 7, commit c04935b, tag `n13-frozen`)

- **Model:** qwen2.5:7b via Ollama, temperature 0, 4 concurrent requests.
- **Queries:** the LLM writes 3–5 keyword queries in research vocabulary. Each query gets a twin
  in the other phrasing (for example "calorie deficit" ↔ "energy deficit"). Lifting claims must
  include resistance-training terms. OpenAlex and PubMed return 10 results per query each.
- **Abstracts:** missing ones are filled from PubMed. Papers with no abstract anywhere are dropped.
- **Criteria for N13** (`data/claims.toml`): resistance training; energy intake (deficit,
  maintenance or surplus); muscle or lean mass; trained or healthy and not in a weight-loss program.
- **Two-stage judging:** a keyword score (criteria terms, with title matches counted double)
  picks up to 100 search hits, then chained papers up to 150 in total. For each paper, the LLM
  makes two calls:
  1. **Criteria call:** yes/no for each criterion, plus a one-line reason.
  2. **Study-type call:** quotes the design sentence, then picks meta_analysis, rct, review or
     other.
- **Chaining:** a search hit becomes a seed if it scored ≥ 0.8, is a review or meta-analysis, and
  meets every criterion. For each seed, its references and up to 200 citing papers are filtered
  by title keywords, and at most 50 are kept.
- **Ranking:** relevance = 0.85 × fraction of criteria met + 0.15 × study-type weight
  (meta-analysis > RCT > review > other). Papers meeting every criterion score 0.85–1.0, above
  every partial match. Ties are broken by keyword score, then year.

**No more tuning on N13.** Its results are now in-sample. Future search changes are developed on
other claims, and N13 is re-run only as a regression check.

## Held-out test: T2

T2, **"1–2 sets to failure per exercise is enough"**, tests whether the setup frozen on N13
carries over to a training claim, with no pipeline changes. Before any T2 search was run, three
things were committed:
- four criteria in `data/claims.toml`: resistance training; compares set volumes or reports a
  volume dose-response; measures muscle size; healthy or resistance-trained adults;
- the owner's labeling rule in `evals/labels/T2.yaml`;
- a 5-paper gold set chosen by the owner.

| Claim | Recall | @10 | @20 | Mean rank | P@10 | Candidates | Judged | Runtime |
|---|---|---|---|---|---|---|---|---|
| N13 (development claim, change 7) | 5/5 | 2/5 | 3/5 | 33.0 | 8/10 | 267 | 150 | 40.6 min |
| **T2 (held out)** | **5/5** | **2/5** | **4/5** | **14.8** | **6/10** | 402 | 150 | 40.0 min |

Gold ranks on T2:

| Paper | Rank | Found via |
|---|---|---|
| Pelland et al. 2025, dose-response meta-regressions (Sports Med) | 3 | search |
| Schoenfeld, Ogborn & Krieger 2017, dose-response meta-analysis | 5 | search |
| Schoenfeld et al. 2019, RCT, volume in trained men | 13 | search |
| Heaselgrave et al. 2019, RCT, weekly volume in trained men | 20 | references (chaining) |
| Baz-Valle et al. 2022, systematic review of training volumes | 33 | references (chaining) |

- **Recall carried over.** All 5 gold papers were found, and the ranking was better than on N13:
  mean rank 14.8 against 33.0. Both claims have 5/5 recall, so their mean ranks are comparable.
- **Chaining matters again.** Heaselgrave and Baz-Valle were reached only through citation
  chaining, as Barakat and Longland were on N13. 7 of 9 candidate reviews passed the seed check.
  Without chaining, recall would have been 3/5.
- **The judge has the same weakness on both claims.** All four papers labeled not relevant in
  T2's top 10 met every criterion, according to the LLM:
  - two volume meta-analyses in older adults (ranks 1 and 4), accepted as "healthy adults";
  - a women-only training meta-analysis with no volume analysis (rank 7);
  - a trial that kept weekly sets equal and only spread them over more sessions (rank 9), so it
    compares frequency, not volume.

  On N13 the same thing happens with weight-loss meta-analyses in clinical populations. qwen2.5:7b
  answers population questions loosely, and confuses volume with frequency. Because the ranking
  puts meta-analyses first, any pooled study that slips through lands at the top.
- **Caveat: the labeling rule was sharpened during T2 labeling.** After seeing the top 10, the
  owner added two rules:
  - Rule 1: "healthy adults" means younger and middle-aged adults. Studies in older adults,
    postmenopausal-focused samples, clinical populations or obese populations are not relevant,
    even if healthy or trained. The same rule applies to N13.
  - Rule 2: a meta-analysis that analyzes volume as a moderator of hypertrophy counts as relevant.

  One T2 paper was relabeled under rule 1. N13's existing labels already agreed with it. The
  criteria given to the LLM were not changed. P@10 is therefore measured against a stricter rule
  than the one written beforehand, and T2's 6/10 is not strictly comparable to N13's 8/10.

## Held-out test: T3

T3, **"3–7 reps beats higher reps for size"**, is a second held-out claim for the frozen setup,
with no pipeline changes. Before any T3 search was run, three things were committed (`c88247a`):
- four criteria in `data/claims.toml`: resistance training; compares training loads or rep
  ranges; measures muscle size; healthy young or middle-aged adults;
- the labeling rule in `evals/labels/T3.yaml`, with T2's rule 1 (older, clinical and obese
  populations are not relevant) included from the start;
- a 5-paper gold set chosen by the owner. One gold paper, Schoenfeld 2016 (J Sports Sci Med), has
  no DOI and is matched by PMID.

| Claim | Recall | @10 | @20 | Mean rank | P@10 | Candidates | Judged | Runtime |
|---|---|---|---|---|---|---|---|---|
| N13 (development claim, change 7) | 5/5 | 2/5 | 3/5 | 33.0 | 8/10 | 267 | 150 | 40.6 min |
| T2 (held out) | 5/5 | 2/5 | 4/5 | 14.8 | 6/10 | 402 | 150 | 40.0 min |
| **T3 (held out)** | **5/5** | **4/5** | **4/5** | **8.0** | **10/10** | 92 | 92 | 24.3 min |

The run was paused once after citation chaining and finished with `--resume`. The runtime is the
sum of both parts (11.3 + 13.1 min). The search eval reports only the resumed part.

Gold ranks on T3:

| Paper | Rank | Found via |
|---|---|---|
| Lopez et al. 2021, load network meta-analysis (MSSE) | 2 | search |
| Morton et al. 2016, RCT, load in resistance-trained young men | 4 | references (chaining) |
| Schoenfeld et al. 2016, heavy vs moderate loads in resistance-trained men | 5 | references (chaining) |
| Schoenfeld et al. 2015, RCT, low- vs high-load in well-trained men | 6 | references (chaining) |
| Schoenfeld et al. 2017, low- vs high-load meta-analysis (JSCR) | 23 (tied 21–23) | references (chaining) |

- **The best numbers so far, but almost all from one chained review.** The keyword search found
  only 1 gold paper, Lopez 2021. The other 4, and 14 of the 16 non-gold papers in the top 20,
  came from chaining on Lopez 2021. It was the only one of 3 candidate reviews that passed the seed
  check. Without chaining, recall would have been 1/5. T3's result depends on that one paper
  being among the search hits.
- **The LLM-written queries were weak.** Three of the five copy the claim's wording ("3-7 reps vs
  higher reps"), one is about strength rather than size, and one is "5-30 reps muscle hypertrophy
  comparison". They fetched 50 records, which deduplicated to 43 papers. 19 of those 43 met none
  of the 4 criteria, and only 3 were rated 0.8 or higher. The candidate pool (92) was too small to
  reach the 150-call budget, so every paper was judged and the run took 24 min instead of 40.
- **The population criterion now errs the other way.** On T2, the judge accepted older-adult
  meta-analyses as "healthy adults". On T3, it rejected three load meta-analyses, including gold
  Schoenfeld 2017, on healthy_young_adults, apparently because their abstracts give no ages (Schoenfeld
  2017's says only "participants with no known medical conditions"). Each was rated
  0.79 and ranked 21–23 instead of near the top. qwen2.5:7b's population judgments are
  inconsistent in both directions, not just loose.
- **P@10 is 10/10 under a rule written beforehand.** The owner labeled all 6 unlabeled top-10
  papers relevant under the pre-committed rule, which was not changed during labeling. Unlike
  T2's 6/10, this number isn't affected by a sharpened rule. It does reflect an easy top 10,
  though: 9 of the 10 are load trials or load reviews linked to Lopez 2021 by citation.
- **Comparing claims:** all three claims have 5/5 recall, so mean ranks are comparable: 33.0
  (N13), 14.8 (T2) and 8.0 (T3). But T3's pool was a quarter to a third the size of the others,
  which makes high ranks easier.

## Evidence extraction (roadmap step 3): dev set

### Dev set
**The 10 gold papers of N13 and T2 are the extraction dev set.** Prompts are developed and judged
on them, so their numbers are in-sample from extract-v2 onward. A change is tested on a held-out
claim's papers, never on these 10. They are re-run only as a regression check.

### Setup
`liftlab extract <claim> --gold` extracts 10 fields from each abstract: study design, sample size,
duration in weeks, training status, sex, age range, conditions compared, outcome measure, main
finding, and stance toward the claim. Every field needs a supporting quote that is verbatim in the
abstract. Without one, the field is stored empty with the reason. LLM calls run one at a time
(qwen2.5:7b), and each run is stored with its model and prompt version.

- **Ground truth.** The owner reviewed every field of the extract-v1 output with `liftlab review`
  and corrected it where needed, in `evals/extractions/<claim>.yaml`. Stance was asked blind:
  the owner picked one from the abstract before seeing the model's answer. The owner's stance rule
  for each claim was written before any extraction. After review, neutral was widened to cover
  papers that address the question without directional evidence. An audit then fixed 20 fields
  where the abstract states a value (each fix is tagged `audit_fix`). On 2026-12-02, a
  meta-analysis's inclusion minimum ("≥3 weeks", "at least six weeks") stopped counting as its
  duration (tagged `convention_fix`; Murphy & Koehler and Baz-Valle), and all versions were re-scored.
- **Metrics.** `liftlab eval extract N13 T2 [--prompt-version …]` scores each field as one of:
  - *correct*;
  - *wrong*;
  - *missed*: empty, but the owner's value isn't;
  - *invented*: a value where the owner's is empty;
  - *unscored*: free text worded differently from the reviewed value. The owner judges these
    with `review`.

  "Both empty" counts as correct, which flatters fields that are rarely reported (age range).

### Results

Only the structured fields and stance are scored. **conditions_compared, outcome_measure and
main_finding are not scored from v2 onward (free-text wording; not human-reviewed).** Their v1
scores (7/10, 8/10, 8/10) can't be compared with later versions. age_range is free text too, but
nearly always empty, and v2 and v3 each have one unscored age_range value.

| Field | v1 | v2 (frozen) | v3 |
|---|---|---|---|
| study_design | 5/10 | **9/10** | 4/10 |
| sample_size | **7/10** | 6/10 | 5/10 |
| duration_weeks | 5/10 | 4/10 | **6/10** |
| training_status | 6/10 | 6/10 | **7/10** |
| sex | 8/10 | 8/10 | 8/10 |
| age_range | 10/10 | 9/9 | 9/9 |
| **structured total** | 41/60 | **42/59** | 39/59 |
| **stance** | 1/10 | **5/10** | 4/10 |
| stance with a verbatim quote | 3/10 | 10/10 | 10/10 |
| runtime (10 papers) | 4.1 min | 4.8 min | 7.0 min |

Re-scored 2026-12-02 after the duration convention fix. Only duration_weeks changed. It was 7, 5
and 4 out of 10, and the structured totals were 43, 43 and 37: v1 and v2 had reported the two
inclusion minimums as durations, and v3 had left them empty.

- **extract-v1:** four calls per paper (design, population, comparison, findings + stance), and
  the model types each quote.
- **extract-v2 (change E1):**
  - The abstract is split into numbered sentences. Each field names its sentence(s), and the quote
    is filled in from them.
  - Stance takes two calls: (1) pick the result sentences; (2) label only those sentences using
    the owner's stance definitions.
  - The design call defines a meta-analysis as one that pools data or runs a meta-regression,
    even if it is also called a systematic review.

Stance under v2 (rows: owner, columns: model):

|  | supports | contradicts | mixed | neutral |
|---|---|---|---|---|
| **supports** | 1 | 3 | 0 | 1 |
| **contradicts** | 0 | 3 | 0 | 0 |
| **mixed** | 0 | 1 | 0 | 0 |
| **neutral** | 0 | 0 | 0 | 1 |

### What E1 taught us
- **Sentence selection fixes the quote problem.** Under v1, 7 of 10 stances were dropped because
  of their quote: 4 empty, and 3 with the label typed where the quote should be. Under v2, every
  stance has a verbatim quote, and stance accuracy goes from 1/10 to 5/10.
- **The remaining stance errors lean toward "contradicts".** v2 says contradicts on 7 of 10
  papers, and on all 5 of T2's.
  - Heaselgrave: the model read "18–27 sets… greater strength increases" as a hypertrophy result.
  - Helms: it picked the bench-press sentences, which are about strength.
  - Longland: it labeled lean-mass gain in a deficit as contradicts.
  - Barakat: it picked a sentence about key factors, not the result.
  - Baz-Valle (owner: mixed): it picked the 12–20 weekly sets recommendation. The owner flagged
    this stance as borderline.
- **Verbatim no longer means supported.** In v1, a guessed value usually had no real quote and was
  dropped. In v2, the model can cite a real sentence that doesn't state the value. Example: for
  Pelland it gave training status "mixed" from "adjusted for… training status". Invented training
  status went from 2 to 4.
- **Some lost ground, one clear gain.** Sample size and duration were missed for Helms, Longland
  and Schoenfeld 2019, where v1 had found them for Helms. Study design improved the most (5 → 9),
  from the meta-analysis definition.
- **Free-text fields aren't scored from v2 on.** v2 words its free-text answers differently
  from v1, and the owner chose not to review the new wording.

### Change E2 (extract-v3): verifier, number-first numeric fields, outcome-focused stance
- **What changed:**
  - **Verifier:** after each structured answer, a separate yes/no call asks whether the cited
    sentence(s) state the value. "No" empties the field.
  - **Numeric fields:** sample size and duration each get their own call. The model gives the
    number first, then its sentence. If that sentence doesn't contain the number, the field is
    emptied.
  - **Stance:** both stance calls name the claim's outcome (N13: muscle/lean mass gain; T2:
    muscle hypertrophy, not strength) and pick only result sentences about it.
- **Result: worse than v2.** Stance 4/10 against 5/10, and structured fields 37 against 43
  (39 against 42 after the 2026-12-02 duration re-score).
- **The verifier removed 13 values, 6 of which were right.** It removed 7 wrong values (5
  invented training status or sex, 2 wrong designs) and 6 correct ones, among them Heaselgrave's
  "rct", Barakat's "narrative_review", three "trained" answers and Pelland's sex "mixed". It cuts invented values (4 → 0
  for training status), but it is about as likely to remove a right answer as a wrong one.
- **The number-first idea wasn't really tested.** With the value before the sentence list,
  qwen2.5:7b often wrote sentence text into the number field (e.g. `"} [3] Thus, we
  conducted…"`). Those values failed to parse, so sample size and duration dropped on parsing,
  not on the number check. The number check itself removed one value, which was right to remove.
- **Moving sample size and duration out of the design call changed study_design.** Murphy &
  Koehler and Schoenfeld 2017 went back to systematic_review. That is change 6's lesson again:
  the other questions in a call change the model's answer to this one.
- **The outcome hint shuffled stance without improving it.** Heaselgrave improved (strength
  sentences no longer picked), but Murphy & Koehler and Schoenfeld 2017 flipped to wrong answers.

### Frozen extraction setup: extract-v2 (tag `extract-frozen`)
The freeze rule was set before the v3 run: higher stance accuracy wins; on a tie, more correct
structured fields; on a tie, v3. v2 won on stance (5/10 vs 4/10), which the duration re-score
doesn't change. The frozen extractor is
`88fe7e6`'s `extract.py`, byte-for-byte. The only additions are constants the eval uses. v3 stays
in git at `4a2f4d6`.

- **No more prompt changes on the dev set.** The next test runs extract-v2 unchanged on a
  held-out claim's papers. Write that claim's stance rule and truth file first, then review
  (stance blind), then score.
- **Not used by v2:** the truth files' `stance_rule.outcome` (added for v3) and `notes`.

### Held-out test: T3 (extract-v2, unchanged)
T3 is "3–7 reps beats higher reps for size". Its stance rule and empty truth file were committed
before any T3 run (`c88247a`). Frozen extract-v2 then ran on T3's 5 gold papers in 2.5 min: 2
meta-analyses and 3 RCTs in trained men. All 5 abstracts were already stored. The owner reviewed
them with stance blind. An audit then fixed 9 fields, 7 of them values the abstracts state that
had been approved as not reported. Two dev-set conventions were then applied (tagged
`convention_fix`): Schoenfeld 2017's "minimum of 6 weeks" is not a duration, and its design is
meta_analysis, not the approved systematic_review. All 5 of the owner's stances are
"contradicts" (similar hypertrophy across loads).

| Field | Dev set, v2 (10 papers) | **T3, held out (5 papers)** |
|---|---|---|
| study_design | 9/10 | 4/5 |
| sample_size | 6/10 | **0/5** |
| duration_weeks | 4/10 | **1/5** |
| training_status | 6/10 | 4/5 |
| sex | 8/10 | 5/5 |
| age_range | 9/9 | 5/5 |
| **structured total** | 42/59 | 19/30 |
| **stance** | 5/10 | 4/5 |
| stance with a verbatim quote | 10/10 | 5/5 |

Stance on T3 (rows: owner, columns: model): of the owner's 5 "contradicts", the model said
contradicts for 4 and neutral for 1.

- **The stance score doesn't show a gain over the dev set.** On the dev set, v2 said
  "contradicts" for 7 of 10 papers, and every T3 paper is "contradicts". So 4/5 is what that
  lean alone would produce. A held-out claim with a mix of stances is needed to measure stance.
- **The one stance miss is a strength-vs-hypertrophy mix-up.** For Lopez 2021, the model picked
  sentences mostly about strength ("increases in muscle strength are superior in high-load RT")
  and answered neutral. The owner chose contradicts from "muscle hypertrophy improvements seem to
  be load independent". This is the same failure as Heaselgrave on the dev set.
- **Numeric fields are the weak spot.** Sample size was 0/5 and duration 1/5. The 1 correct
  duration is Lopez, where both the model and the owner have it empty.
  - The model missed every RCT's sample size and duration, plus Lopez's 747 participants.
  - In 3 of the 4 missed counts, the abstract spells the number in words ("Forty-nine",
    "Eighteen", "Nineteen").
  - For Schoenfeld 2016 the model chose the right sentences but filled in placeholder text
    ("goes here", "/8=10"). Those values were dropped as invalid. The eval doesn't list
    invalid-value drops in its removed-values table, so these show only as missed.
  - For Schoenfeld 2017 it invented a sample size of 21 (the number of studies) and a duration
    of 6 (the inclusion minimum).
- **Population fields held up.** Training status was 4/5: Lopez was answered "untrained", but
  its participants were both untrained and trained. Sex and age range were 5/5.
- **Study design was 4/5, despite the meta-analysis definition.** For Schoenfeld 2017, "a
  systematic review … and a meta-analysis", the model answered systematic_review. That is the
  same paper type that moved to meta_analysis on the dev set under the definition.

## Claim scoring (roadmap step 5)

`liftlab score <claim...>` turns a claim's reviewed evidence into a verdict. It makes no LLM
calls, and every weight and threshold is in `data/scoring.toml` (score-v1).
- **Evidence:** the owner's truth files, i.e. each gold paper's reviewed stance, study design,
  training status and sample size.
- **Protocol:** the owner's expected verdicts (`evals/verdicts.yaml`, `670b5b7`) and the config
  (`320be3d`) were committed before any scoring code ran. Any later change to the config is a
  logged scoring change, re-run on every claim.
- **Output:** `site/data/claims/<claim>.json`, for the website. It holds the verdict, P, interval,
  confidence and sensitivity, plus an evidence table with weights, the owner's stance quotes and
  links (DOI, or PubMed when there is no DOI).

### Method (score-v1)
Each paper's weight is design × population × size:

| Factor | Values |
|---|---|
| Design | meta-analysis 3 · RCT / crossover 2 · cohort, systematic review (no pooling), narrative review 1 · other / unknown 0.5 |
| Population (training status) | trained 1.0 · mixed 0.85 · untrained or not reported 0.7 |
| Size (participants) | 0.75 + 0.25 × (log10 n − 1), clamped to 0.75–1.25: n ≤ 10 → 0.75, n = 100 → 1.0, n ≥ 1000 → 1.25 · unknown 1.0 |

- **Stance:**
  - supports adds the paper's weight to S;
  - contradicts adds it to C;
  - mixed adds half to each;
  - neutral adds nothing.
- **Beta model:**
  - α = 1 + S, β = 1 + C (flat prior; one unit of weight is one pseudo-observation);
  - P = α / (α + β), the weighted share of the evidence on the claim's side. It is not the
    probability that the claim is true;
  - the interval is the central 90% of Beta(α, β).
- **Verdict** from P:
  - ≥ 0.80 supported;
  - 0.60–0.80 leaning supported;
  - 0.40–0.60 mixed;
  - 0.20–0.40 leaning contradicted;
  - < 0.20 contradicted.
- **Confidence:**
  - agreement = max(S, C) / (S + C);
  - high: interval width ≤ 0.35 and agreement ≥ 0.85;
  - medium: width ≤ 0.50 and agreement ≥ 0.65;
  - otherwise low.
- **Sensitivity:** the claim is re-scored with equal weights (every paper 1) and with design
  weights only. It is flagged if either changes the verdict.

### Results

| Claim | Expected | Computed | P | 90% interval | Confidence | Agreement | Sensitivity | Match |
|---|---|---|---|---|---|---|---|---|
| N13 | supported | supported | 0.88 | 0.65–0.99 | high | 1.00 | stable (0.83, 0.90) | exact |
| T2 | contradicted | leaning contradicted | 0.33 | 0.14–0.54 | medium | 0.70 | stable (0.36, 0.30) | direction only |
| T3 | contradicted | contradicted | 0.08 | 0.00–0.23 | high | 1.00 | stable (0.14, 0.07) | exact |

Exact agreement is 2/3 and direction agreement 3/3. No verdict changes under either sensitivity
weighting. The sensitivity column gives P with equal weights, then with design weights only.

- **T2 falls one category short of "contradicted".** Three papers contradict: two dose-response
  meta-analyses and Schoenfeld 2019. But Baz-Valle, a meta-analysis of trained men that the
  owner reviewed as mixed, is the heaviest single paper (3.0), and half of it goes to "supports".
  Heaselgrave, a trained-men RCT, supports. That gives S = 3.35 against C = 7.99, so P = 0.33.
  With 5 papers, one supporting and one mixed paper are enough to move a claim a category.
  Raising the cut-off to fit T2 would be tuning on the result, so the thresholds stay as committed.
- **N13 is "high" confidence by a small margin.** Its interval width is 0.34 against the 0.35
  cut-off. One more neutral or not-reported paper would make it medium.
- **The verdict is robust to the weighting, but the interval isn't.** P stays in the same
  category under all three weightings for every claim. The interval comes almost entirely from
  having only 5 papers: with a flat prior, five agreeing RCTs give at most P ≈ 0.9 or ≈ 0.1.

### Data correction: Schoenfeld 2016's journal (2026-12-02)
- **The fix:** OpenAlex lists Schoenfeld et al. 2016 (PMID 27928218) as published in "Europe PMC
  (PubMed Central)". It is in the *Journal of Sports Science & Medicine* (PMC5131226).
  `data/paper_overrides.yaml` now holds the correct name, keyed like the truth files. `liftlab
  score` applies it when building the claim JSON and marks the entry with `metadata_corrected`.
  The `papers` table is left as fetched.
- **Not a scoring change.** The scoring config, its hash and every weight, P and verdict are
  unchanged. Only the evidence table's journal field differs.

### Scoring limitations
- **5 owner-reviewed papers per claim.** These are the gold papers, chosen by the owner, not
  everything the search found. Scoring the whole relevant set needs the review flow (roadmap step 4).
- **Overlap is double-counted.** Meta-analyses pool the RCTs that are also scored on their own.
  For example, Lopez 2021 includes Morton 2016 and Schoenfeld 2015 and 2016.
- **Missing fields lower weights.** "Not reported" training status costs 30%, so Murphy &
  Koehler, N13's key meta-analysis, weighs 2.1, not 3. 4 of the 6 meta-analyses have no
  participant count, so their size factor is the neutral 1.0. The number of pooled studies isn't
  a reviewed field.
- **Paper metadata comes from OpenAlex and can be wrong.** Corrections go in
  `data/paper_overrides.yaml` (see the data correction below).

## Current limitations

- **Three claims.** Everything was tuned on N13 and tested on two held-out claims, T2 and T3.
  All three depend heavily on citation chaining (T3 most of all: 4 of 5 gold papers came from one
  chained review). Supplement claims, and claims with little review
  literature, are untested.
- **A 5-paper gold set.** One paper is 20 points of recall, so a single miss or find dominates
  the comparison. P@10 rests on one person's labels (the owner's) over 10 papers per run, and was
  measured only for N13 changes 5 and 7 and for T2.
- **A local 7B model.** qwen2.5:7b is sensitive to prompt wording and field names, and judges
  criteria inconsistently. Off-population meta-analyses still rank at the top: weight-loss
  studies on N13, and older-adult studies on T2. It also confuses training volume with
  frequency. A larger model, plugged in through `liftlab/llm.py`, is the obvious lever.
- **About 40 minutes per claim**, with two LLM calls for each of up to 150 papers on a laptop.
  That is fine for one claim at a time, but slow for the whole claim list or a weekly watcher.
- **The spot-check sets aren't fully held out.** Both the main and extra sets were looked at while
  writing the change 6 study-type prompt, so the 2/30 error rate is likely optimistic.

## Next steps

1. **More held-out claims: T12 next.** T2 and T3 are done (see above). T12 is "training legs
   boosts strength everywhere else". Write 5+ gold papers and a labeling rule before running, then
   run the frozen setup unchanged. The first search change worth developing is better population
   judgment, which errs in both directions (T2: older adults accepted; T3: meta-analyses without
   ages rejected), and volume-vs-frequency judgment. Better queries are next: T3's search alone
   found 1 of 5 gold papers. Develop changes on claims other than N13, T2 and T3, and use those
   three as regression checks.
2. **Evidence extraction** (roadmap step 3): frozen at extract-v2 and tested held out on T3
   (see above): stance 4/5, structured 19/30. Sample size and duration are the weakest fields.
   The next held-out claim should have a mix of stances, because T3's are all "contradicts".
3. **Evidence scoring** (roadmap step 5): score-v1 runs on the 5 reviewed gold papers per claim
   (see above). Next: the human review flow (step 4), so that scoring covers every relevant
   paper, not just the gold set, and then a held-out claim for scoring with its expected
   verdict committed first.
4. **Public site** (roadmap step 7): one page per approved claim.
