"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { Brand } from "@/components/Brand";
import { api, type Site } from "@/lib/api";

/** What this deployment offers: whether sign-up is open, and whether you are signed in. */
export function useSite(): Site | null {
  const [site, setSite] = useState<Site | null>(null);
  useEffect(() => {
    api
      .site()
      .then(({ data }) => setSite(data))
      .catch(() => setSite(null));
  }, []);
  return site;
}

export function Header({ site }: { site: Site | null }) {
  return (
    <header className="top">
      <Brand />
      <nav aria-label="Main">
        <Link href="/#how">How it works</Link>
        <Link href="/demo/">Demo</Link>
        {site?.signed_in ? (
          <Link href="/workspace/">Your workspace</Link>
        ) : (
          <Link href="/sign-in/">Sign in</Link>
        )}
      </nav>
    </header>
  );
}
