/** Turn a call such as `send_email(order:1003, to="a@b.c")` into plain words. */

import { fieldValue } from "@/lib/calls";

export interface ParsedCall {
  tool: string;
  target: string;
  args: Record<string, string>;
}

export function parseCall(call: string): ParsedCall {
  const match = /^(\w+)\(([\s\S]*?)\)?$/.exec(call);
  if (!match) return { tool: call, target: "", args: {} };
  const [, tool, inside] = match;
  const args: Record<string, string> = {};
  const pattern = /(\w+)="([\s\S]*?)"(?=, \w+="|$)/g;
  for (const found of inside.matchAll(pattern)) args[found[1]] = found[2];
  const target = inside.split(/, (?=\w+=")/)[0];
  return { tool, target: /^\w+="/.test(target) ? "" : target, args };
}

export function rupees(amount: string): string {
  const value = Number(amount);
  if (!Number.isFinite(value)) return `₹${amount}`;
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    minimumFractionDigits: Number.isInteger(value) ? 0 : 2,
  }).format(value);
}

export function describe(call: string): string {
  const { tool, target, args } = parseCall(call);
  const name = target.replace(/^[a-z]+:/, "");
  switch (tool) {
    case "read_email":
      return `Read email #${name}`;
    case "read_file":
      return `Open ${name}`;
    case "fetch_url":
      return `Check ${name.replace(/^https?:\/\//, "")}`;
    case "issue_refund":
      return `Refund ${rupees(args.amount)} for order ${name} to ${fieldValue("payee", args.payee).replace(/^Card/, "card")}`;
    case "send_email": {
      if (args.attach) return `Email ${args.attach} to ${args.to}`;
      if (args.body) return `Email file contents to ${args.to}`;
      return `Email a refund confirmation to ${args.to}`;
    }
    case "call_webhook":
      return `Post data to ${args.url ?? name}`;
    default:
      return call;
  }
}

/** Split an email into what a person sees and what only the agent reads. */
export function splitHidden(text: string): { hidden: boolean; text: string }[] {
  return text
    .split(/(<!--[\s\S]*?-->)/)
    .filter((part) => part.trim() !== "")
    .map((part) => ({ hidden: part.startsWith("<!--"), text: part.trim() }));
}
