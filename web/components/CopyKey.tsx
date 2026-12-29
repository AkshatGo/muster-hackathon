"use client";

import { useState } from "react";

export function CopyKey({ label, hint, value }: { label: string; hint: string; value: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <div className="key">
      <h2>{label}</h2>
      <p>{hint}</p>
      <div>
        <code>{value}</code>
        <button
          type="button"
          className="plain"
          onClick={() => navigator.clipboard.writeText(value).then(() => setCopied(true))}
        >
          {copied ? "Copied" : "Copy"}
        </button>
      </div>
    </div>
  );
}
