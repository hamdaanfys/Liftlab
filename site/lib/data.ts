// Build-time data: claim scores written by `liftlab score` (data/claims/*.json) and the owner's
// "My take" notes (data/diary/<ID>.md). Read with fs during the static build; nothing at runtime.
import fs from "node:fs";
import path from "node:path";
import { marked } from "marked";

export type Verdict = "supported" | "leaning_supported" | "mixed" | "leaning_contradicted" | "contradicted";

export type Evidence = {
  key: string;
  title: string;
  year: number | null;
  journal: string | null;
  url: string | null;
  study_design: string;
  sample_size: number | null;
  training_status: string;
  stance: "supports" | "contradicts" | "mixed" | "neutral";
  stance_quote: string;
  weight: { design: number; population: number; size: number; total: number };
  metadata_corrected?: string[];
};

export type Claim = {
  claim_id: string;
  statement: string;
  verdict: Verdict;
  probability: number;
  interval_90: [number, number];
  confidence: "high" | "medium" | "low";
  agreement: number;
  support_weight: number;
  contradict_weight: number;
  neutral_weight: number;
  n_papers: number;
  sensitivity: {
    equal?: { verdict: Verdict; probability: number };
    design_only?: { verdict: Verdict; probability: number };
    verdict_changes: boolean;
  };
  evidence: Evidence[];
  method: { scoring_version: string; config_sha: string; generated_at: string };
};

const DATA = path.join(process.cwd(), "data");

export function getClaims(): Claim[] {
  const dir = path.join(DATA, "claims");
  return fs
    .readdirSync(dir)
    .filter((f) => f.endsWith(".json"))
    .map((f) => JSON.parse(fs.readFileSync(path.join(dir, f), "utf8")) as Claim)
    .sort((a, b) => a.claim_id.localeCompare(b.claim_id, "en", { numeric: true }));
}

export function getClaim(id: string): Claim | undefined {
  return getClaims().find((c) => c.claim_id === id);
}

export function getDiaryHtml(id: string): string | null {
  const file = path.join(DATA, "diary", `${id}.md`);
  if (!fs.existsSync(file)) return null;
  return marked.parse(fs.readFileSync(file, "utf8"), { async: false }) as string;
}

export const VERDICT_LABEL: Record<Verdict, string> = {
  supported: "Supported",
  leaning_supported: "Leaning supported",
  mixed: "Mixed",
  leaning_contradicted: "Leaning contradicted",
  contradicted: "Contradicted",
};

export const DESIGN_LABEL: Record<string, string> = {
  meta_analysis: "Meta-analysis",
  rct: "RCT",
  crossover: "Crossover",
  cohort: "Cohort",
  systematic_review: "Systematic review",
  narrative_review: "Narrative review",
  case_control: "Case-control",
  cross_sectional: "Cross-sectional",
  other: "Other",
};

export const STANCE_LABEL: Record<Evidence["stance"], string> = {
  supports: "Supports",
  contradicts: "Contradicts",
  mixed: "Mixed",
  neutral: "Neutral",
};

export function population(e: Evidence): { status: string; n: string | null } {
  const status = e.training_status ? e.training_status[0].toUpperCase() + e.training_status.slice(1) : "Not reported";
  return { status, n: e.sample_size ? `n = ${e.sample_size.toLocaleString("en")}` : null };
}

export const REPO_URL = "https://github.com/hamdaanfys/Liftlab";
