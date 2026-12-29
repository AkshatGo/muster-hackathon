import "@fontsource-variable/anek-devanagari/standard.css";
import "@fontsource-variable/schibsted-grotesk";
import "./globals.css";
import "./home.css";
import "./workspace.css";
import "./demo.css";

import type { Metadata, Viewport } from "next";
import type { ReactNode } from "react";

export const metadata: Metadata = {
  title: { default: "Muster", template: "%s | Muster" },
  description:
    "Muster stands between your AI agents and your refunds, email and orders. A person approves the plan once, and every call is checked against it before it runs.",
};

export const viewport: Viewport = { themeColor: "#ffffff" };

export default function Layout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body>{children}</body>
    </html>
  );
}
