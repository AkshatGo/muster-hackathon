"use client";

import type { ReactNode } from "react";

import { Header } from "@/components/Header";
import { Photo } from "@/components/Photo";
import type { Site } from "@/lib/api";

export function AuthPage({
  site,
  photo,
  alt,
  children,
}: {
  site: Site | null;
  photo: "desk" | "returns";
  alt: string;
  children: ReactNode;
}) {
  return (
    <div className="auth">
      <div className="auth-side">
        <Header site={site} />
        <main>{children}</main>
      </div>
      <Photo name={photo} alt={alt} sizes="(min-width: 960px) 50vw, 1px" first />
    </div>
  );
}
