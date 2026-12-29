import type { Metadata } from "next";
import type { ReactNode } from "react";

import "../attack.css";

export const metadata: Metadata = { title: "Attack the agent" };

export default function Layout({ children }: { children: ReactNode }) {
  return children;
}
