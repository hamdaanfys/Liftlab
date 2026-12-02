import type { Metadata } from "next";
import { Instrument_Serif, Inter } from "next/font/google";
import Link from "next/link";
import { REPO_URL } from "@/lib/data";
import "./globals.css";

const serif = Instrument_Serif({ subsets: ["latin"], weight: "400", style: ["normal", "italic"], variable: "--font-serif" });
const sans = Inter({ subsets: ["latin"], variable: "--font-sans" });

export const metadata: Metadata = {
  title: { default: "LiftLab", template: "%s · LiftLab" },
  description: "I tested my lifting and nutrition beliefs against the research.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className={`${serif.variable} ${sans.variable}`}>
      <body>
        <header className="site-header">
          <div className="wrap">
            <Link href="/" className="wordmark">
              LiftLab
            </Link>
            <nav className="nav">
              <Link href="/">Claims</Link>
              <Link href="/methods/">Methods</Link>
              <a href={REPO_URL}>GitHub</a>
            </nav>
          </div>
        </header>
        <main>{children}</main>
        <footer className="site-footer">
          <div className="wrap">
            <p>
              Verdicts are computed from papers I reviewed by hand, with every weight published on the{" "}
              <Link href="/methods/">methods</Link> page. Not medical advice.
            </p>
          </div>
        </footer>
      </body>
    </html>
  );
}
