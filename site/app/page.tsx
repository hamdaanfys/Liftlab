import Link from "next/link";
import { getClaims } from "@/lib/data";
import { VerdictBadge } from "./components";

export default function Home() {
  const claims = getClaims();
  return (
    <>
      <section className="section hero">
        <div className="wrap">
          <p className="eyebrow">A personal evidence review</p>
          <h1 style={{ marginTop: 20 }}>I tested my lifting and nutrition beliefs against the research.</h1>
          <p className="lede measure" style={{ marginTop: 28 }}>
            Each claim is something I believed. A pipeline found the papers, I reviewed what they say, and a simple,
            published scoring model turned that evidence into a verdict.
          </p>
        </div>
      </section>
      <section className="section flush">
        <div className="wrap">
          <div className="section-label">
            <span className="eyebrow">Claims</span>
            <span className="small">{claims.length} scored</span>
          </div>
          <div className="cards">
            {claims.map((c) => (
              <Link key={c.claim_id} href={`/claims/${c.claim_id}/`} className="card">
                <span className="eyebrow">{c.claim_id}</span>
                <h3>{c.statement}</h3>
                <div className="badge-row">
                  <VerdictBadge verdict={c.verdict} />
                </div>
                <div className="card-stats">
                  <div>
                    <div className="stat-label">Score</div>
                    <div className="stat-value">{c.probability.toFixed(2)}</div>
                  </div>
                  <div>
                    <div className="stat-label">Confidence</div>
                    <div className="stat-value">{c.confidence[0].toUpperCase() + c.confidence.slice(1)}</div>
                  </div>
                </div>
              </Link>
            ))}
          </div>
        </div>
      </section>
    </>
  );
}
