// Measured results shown on /methods, copied by hand from RESULTS.md (repo root).
// Update this file whenever RESULTS.md changes; RESULTS.md is the source of truth.

export const searchResults = {
  note: "Gold set: 5 papers per claim, chosen by me before the run. Recall@k = share of them in the top k; P@10 = share of the top 10 I labeled relevant.",
  columns: ["Claim", "Recall", "Recall@10", "Recall@20", "Mean gold rank", "P@10", "Candidates", "Runtime"],
  rows: [
    ["N13 · development claim", "5/5", "2/5", "3/5", "33.0", "8/10", "267", "40.6 min"],
    ["T2 · held out", "5/5", "2/5", "4/5", "14.8", "6/10", "402", "40.0 min"],
    ["T3 · held out", "5/5", "4/5", "4/5", "8.0", "10/10", "92", "24.3 min"],
  ],
};

export const extractionResults = {
  note: "Fields extracted from abstracts by extract-v2, scored against my reviewed values. Stance was reviewed blind.",
  columns: ["Field", "Dev set (N13 + T2, 10 papers)", "Held out (T3, 5 papers)"],
  rows: [
    ["Study design", "9/10", "4/5"],
    ["Sample size", "6/10", "0/5"],
    ["Duration (weeks)", "4/10", "1/5"],
    ["Training status", "6/10", "4/5"],
    ["Sex", "8/10", "5/5"],
    ["Age range", "9/9", "5/5"],
    ["Structured fields, total", "42/59", "19/30"],
    ["Stance", "5/10", "4/5"],
  ],
};

export const scoringResults = {
  note: "Expected verdicts and all weights were committed before the scorer first ran.",
  columns: ["Claim", "Expected", "Computed", "Score", "90% interval"],
  rows: [
    ["N13", "Supported", "Supported", "0.88", "0.65–0.99"],
    ["T2", "Contradicted", "Leaning contradicted", "0.33", "0.14–0.54"],
    ["T3", "Contradicted", "Contradicted", "0.08", "0.00–0.23"],
  ],
  summary: "2 of 3 exact, 3 of 3 in the right direction.",
};
