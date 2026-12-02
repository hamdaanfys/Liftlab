import type { NextConfig } from "next";

// Static export: the site is built from data/claims/*.json and data/diary/*.md; no backend.
const nextConfig: NextConfig = {
  output: "export",
  trailingSlash: true,
};

export default nextConfig;
