import type { Metadata } from "next";
import Link from "next/link";
import { notFound } from "next/navigation";
import {
  DESIGN_LABEL,
  STANCE_LABEL,
  VERDICT_LABEL,
  getClaim,
  getClaims,
  getDiaryHtml,
  population,
} from "@/lib/data";
import { ProbabilityBar, VerdictBadge } from "../../components";

export function generateStaticParams() {
  return getClaims().map((c) => ({ id: c.claim_id }));
}

export async function generateMetadata({ params }: { params: Promise<{ id: string }> }): Promise<Metadata> {
  const claim = getClaim((await params).id);
  return { title: claim ? claim.statement : "Claim" };
}

const cap = (s: string) => s[0].toUpperCase() + s.slice(1);

export default async function ClaimPage({ params }: { params: Promise<{ id: string }> }) {
  const claim = getClaim((await params).id);
  if (!claim) notFound();
  const diary = getDiaryHtml(claim.claim_id);
  const isPlaceholder = !diary || diary.replace(/<[^>]+>/g, "").trim().toLowerCase() === "coming soon.";
  const [lo, hi] = claim.interval_90;
  const corrected = claim.evidence.some((e) => e.metadata_corrected?.length);
  const sens = [
    ["equal weights", claim.sensitivity.equal],
    ["design weights only", claim.sensitivity.design_only],
  ] as const;

  return (
    <>
      <section className="section">
        <div className="wrap">
          <p className="eyebrow">
            <Link href="/" style={{ textDecoration: "none" }}>
              Claims
            </Link>{" "}
            / {claim.claim_id}
          </p>
          <h1 style={{ marginTop: 20 }}>{claim.statement}</h1>
          <div style={{ marginTop: 32 }}>
            <VerdictBadge verdict={claim.verdict} />
          </div>
          <div className="measure">

          <div className="stats">
            <div>
              <div className="stat-label">Score</div>
              <div className="stat-value">{claim.probability.toFixed(2)}</div>
            </div>
            <div>
              <div className="stat-label">90% interval</div>
              <div className="stat-value">
                {lo.toFixed(2)}–{hi.toFixed(2)}
              </div>
            </div>
            <div>
              <div className="stat-label">Confidence</div>
              <div className="stat-value">{cap(claim.confidence)}</div>
            </div>
          </div>

          <ProbabilityBar verdict={claim.verdict} p={claim.probability} interval={claim.interval_90} />
          <p className="small" style={{ marginTop: 28 }}>
            The score is the weighted share of the reviewed evidence on the claim&rsquo;s side (0 = all against, 1 = all
            for), from {claim.n_papers} papers. It is not the probability that the claim is true. See{" "}
            <Link href="/methods/">methods</Link>.
          </p>

          {claim.sensitivity.verdict_changes ? (
            <p className="note" style={{ marginTop: 32 }}>
              <strong>Fragile.</strong> The verdict changes when the papers are weighted differently:{" "}
              {sens
                .filter(([, s]) => s)
                .map(([name, s]) => `${VERDICT_LABEL[s!.verdict].toLowerCase()} with ${name} (${s!.probability.toFixed(2)})`)
                .join("; ")}
              .
            </p>
          ) : (
            <p className="small" style={{ marginTop: 12 }}>
              Robust to weighting: the verdict is the same with{" "}
              {sens
                .filter(([, s]) => s)
                .map(([name, s]) => `${name} (${s!.probability.toFixed(2)})`)
                .join(" and ")}
              .
            </p>
          )}
          </div>
        </div>
      </section>

      <section className="section compact">
        <div className="wrap">
          <div className="measure">
            <h2>My take</h2>
            {diary && !isPlaceholder ? (
              <div className="prose" style={{ marginTop: 24 }} dangerouslySetInnerHTML={{ __html: diary }} />
            ) : (
              <p className="placeholder" style={{ marginTop: 20 }}>
                Coming soon.
              </p>
            )}
          </div>
        </div>
      </section>

      <section className="section">
        <div className="wrap">
          <h2>Evidence</h2>
          <p className="small" style={{ marginTop: 12, maxWidth: 700 }}>
            Every value below was reviewed by hand. The quote is the sentence from the abstract that decided the stance.
          </p>
          <table className="evidence" style={{ marginTop: 40 }}>
            <thead>
              <tr>
                <th style={{ width: "28%" }}>Paper</th>
                <th>Year</th>
                <th>Design</th>
                <th>Population</th>
                <th>Stance</th>
                <th style={{ width: "32%" }}>Quote</th>
                <th>Link</th>
              </tr>
            </thead>
            <tbody>
              {claim.evidence.map((e) => (
                <tr key={e.key}>
                  <td className="full">
                    <div className="paper-title">
                      {e.url ? <a href={e.url}>{e.title}</a> : e.title}
                    </div>
                    <div className="paper-journal">
                      {e.journal}
                      {e.metadata_corrected?.length ? (
                        <span className="corrected" title={`Corrected by hand: ${e.metadata_corrected.join(", ")}`}>
                          corrected*
                        </span>
                      ) : null}
                    </div>
                  </td>
                  <td data-label="Year">{e.year ?? "—"}</td>
                  <td data-label="Design" className="nowrap">{DESIGN_LABEL[e.study_design] ?? "Not reported"}</td>
                  <td data-label="Population" className="nowrap">
                    {population(e).status}
                    {population(e).n ? <span className="pop-n">{population(e).n}</span> : null}
                  </td>
                  <td data-label="Stance" className="full">
                    <span className={`stance s-${e.stance}`}>{STANCE_LABEL[e.stance]}</span>
                  </td>
                  <td className="full quote-cell">
                    <span className="quote">&ldquo;{e.stance_quote}&rdquo;</span>
                  </td>
                  <td className="full">
                    {e.url ? <a href={e.url}>{e.url.includes("pubmed") ? "PubMed" : "DOI"}&nbsp;&#8599;</a> : "—"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {corrected ? (
            <p className="small" style={{ marginTop: 20 }}>
              * Metadata corrected by hand where the source database was wrong (e.g. the journal name).
            </p>
          ) : null}
        </div>
      </section>
    </>
  );
}
