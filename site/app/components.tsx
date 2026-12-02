import { VERDICT_LABEL, type Verdict } from "@/lib/data";

export function VerdictBadge({ verdict }: { verdict: Verdict }) {
  return <span className={`badge v-${verdict}`}>{VERDICT_LABEL[verdict]}</span>;
}

// P on a 0–1 track: the 90% interval as a band, P as a marker, 0.5 as a midline.
export function ProbabilityBar({ verdict, p, interval }: { verdict: Verdict; p: number; interval: [number, number] }) {
  const pct = (x: number) => `${(x * 100).toFixed(1)}%`;
  return (
    <div className={`v-${verdict}`}>
      <div className="pbar" role="img" aria-label={`Score ${p.toFixed(2)}, 90% interval ${interval[0].toFixed(2)} to ${interval[1].toFixed(2)}`}>
        <div className="pbar-interval" style={{ left: pct(interval[0]), width: pct(interval[1] - interval[0]) }} />
        <div className="pbar-mid" />
        <div className="pbar-marker" style={{ left: pct(p) }} />
      </div>
      <div className="pbar-scale">
        <span>0 · against</span>
        <span>0.5</span>
        <span>1 · for</span>
      </div>
    </div>
  );
}
