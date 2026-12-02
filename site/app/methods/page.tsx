import type { Metadata } from "next";
import { REPO_URL } from "@/lib/data";
import { extractionResults, scoringResults, searchResults } from "@/content/results";

export const metadata: Metadata = { title: "Methods" };

const RESULTS_URL = `${REPO_URL}/blob/main/RESULTS.md`;

function DataTable({ columns, rows }: { columns: string[]; rows: string[][] }) {
  return (
    <div className="table-scroll" style={{ marginTop: 24 }}>
      <table className="data-table">
        <thead>
          <tr>
            {columns.map((c) => (
              <th key={c}>{c}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r[0]}>
              {r.map((cell, i) => (
                <td key={i}>{cell}</td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const STEPS = [
  {
    title: "Search",
    body: "A local language model (qwen2.5:7b) writes search queries from the claim. They run against OpenAlex and PubMed, and the results are deduplicated by DOI and PMID.",
  },
  {
    title: "Citation chaining",
    body: "Reviews that meet every criterion become seeds: their references and the papers citing them are added. On the two held-out claims, this found most of the key papers.",
  },
  {
    title: "Screening",
    body: "The model checks each paper against the claim's written criteria (population, intervention, outcome) and labels its study type. Papers are ranked by criteria met, with meta-analyses first.",
  },
  {
    title: "Extraction",
    body: "Small, separate model calls pull study design, sample size, duration, population and stance from each abstract. Every value must come with a sentence quoted verbatim from the abstract, or it's left empty. I then review every value by hand, giving my stance before seeing the model's.",
  },
  {
    title: "Scoring",
    body: "Each reviewed paper is weighted by design (meta-analysis 3, RCT 2, review 1), population (trained 1.0, mixed 0.85, untrained or unknown 0.7) and size (log scale, 0.75–1.25). Supporting and contradicting weight feed a Beta model on a flat prior, which gives the score, a 90% interval and a verdict. No language model is involved.",
  },
];

export default function Methods() {
  return (
    <>
      <section className="section">
        <div className="wrap col">
          <p className="eyebrow">Methods</p>
          <h1 style={{ marginTop: 16 }}>How the verdicts are made</h1>
          <p className="lede" style={{ marginTop: 24 }}>
            An AI pipeline finds and summarizes the evidence; I review it; a published formula scores it. Nothing
            AI-produced counts until I&rsquo;ve checked it. All code, prompts, labels and results are{" "}
            <a href={REPO_URL}>on GitHub</a>.
          </p>
        </div>
      </section>

      <section className="section">
        <div className="wrap col">
          <h2>The pipeline</h2>
          <ol className="steps" style={{ marginTop: 32 }}>
            {STEPS.map((s) => (
              <li key={s.title}>
                <div>
                  <h3>{s.title}</h3>
                  <p>{s.body}</p>
                </div>
              </li>
            ))}
          </ol>
        </div>
      </section>

      <section className="section">
        <div className="wrap col">
          <h2>Measured results</h2>
          <p style={{ marginTop: 24 }}>
            The pipeline was tuned on one claim (N13) and then run unchanged on claims it had never seen (T2, T3), so
            the held-out numbers are the honest ones. Full details in <a href={RESULTS_URL}>RESULTS.md</a>.
          </p>

          <h3 style={{ marginTop: 56 }}>Finding the papers</h3>
          <p className="small" style={{ marginTop: 8 }}>{searchResults.note}</p>
          <DataTable columns={searchResults.columns} rows={searchResults.rows} />

          <h3 style={{ marginTop: 56 }}>Reading the abstracts</h3>
          <p className="small" style={{ marginTop: 8 }}>{extractionResults.note}</p>
          <DataTable columns={extractionResults.columns} rows={extractionResults.rows} />

          <h3 style={{ marginTop: 56 }}>Scoring the claims</h3>
          <p className="small" style={{ marginTop: 8 }}>{scoringResults.note}</p>
          <DataTable columns={scoringResults.columns} rows={scoringResults.rows} />
          <p style={{ marginTop: 16 }}>{scoringResults.summary}</p>
        </div>
      </section>

      <section className="section">
        <div className="wrap col">
          <h2>Limitations</h2>
          <ul className="list" style={{ marginTop: 24 }}>
            <li>
              <strong>Small numbers.</strong> Three claims, five gold papers each, labeled by one person (me). One paper
              is 20 points of recall.
            </li>
            <li>
              <strong>Verdicts rest on five papers per claim.</strong> Only the gold papers I reviewed are scored, not
              everything the search found. One dissenting paper can move a verdict a category.
            </li>
            <li>
              <strong>Evidence is double-counted.</strong> Meta-analyses pool trials that are also scored on their own.
            </li>
            <li>
              <strong>A small local model.</strong> It judges populations inconsistently and sometimes reads a strength
              result as a size result. Sample size and duration extraction are weak (0/5 and 1/5 on the held-out
              claim).
            </li>
            <li>
              <strong>Search depends on citation chaining.</strong> On T3, the search queries alone found 1 of 5 key
              papers; the other four came from one review&rsquo;s references.
            </li>
            <li>
              <strong>The score isn&rsquo;t a probability that a claim is true.</strong> It&rsquo;s the weighted
              share of reviewed evidence on the claim&rsquo;s side.
            </li>
          </ul>
        </div>
      </section>
    </>
  );
}
