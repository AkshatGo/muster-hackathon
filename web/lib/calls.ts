/** Plain words for the tools, values and reasons Muster records. */
import type { Decision } from "@/lib/api";

export const ANSWER: Record<string, string> = { ALLOW: "Allow", ASK: "Ask", BLOCK: "Block" };

const FIELDS: Record<string, string> = {
  amount: "Amount",
  payee: "Pay to",
  to: "Send to",
  template: "Message",
  item: "Item",
  count: "How many",
};
export const fieldName = (field: string) => FIELDS[field] ?? field.replaceAll("_", " ");

export function money(value: string | number, currency = "INR"): string {
  const number = Number(value);
  if (!Number.isFinite(number)) return String(value);
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency,
    minimumFractionDigits: Number.isInteger(number) ? 0 : 2,
  }).format(number);
}

export function fieldValue(field: string, value: string, currency?: string): string {
  if (field === "amount") return money(value, currency);
  if (field === "template") return value.replaceAll("_", " ");
  if (/^(card|pm)_/.test(value))
    return `Card ${value
      .replace(/^(card|pm)_/, "")
      .replace(/_card$/, "")
      .replaceAll("_", " ")}`;
  return value;
}

/** `return:1045` and `order:1004` as a person would say them. */
export function place(target: string): string {
  const [kind, id] = target.split(/:(?=[^:]*$)/);
  return id ? `${kind.split(":").at(-1)} ${id}` : target;
}

const TOOLS: Record<string, string> = {
  issue_refund: "Refund",
  send_email: "Email",
  restock_item: "Restock",
};
export const toolName = (tool: string) => TOOLS[tool] ?? tool.replaceAll("_", " ");

export function shortCall(tool: string, values: Record<string, string>, currency?: string): string {
  if (tool === "issue_refund" && values.amount) return `Refund ${money(values.amount, currency)}`;
  if (tool === "send_email" && values.template) {
    return `Email ${fieldValue("template", values.template)}`;
  }
  if (tool === "restock_item" && values.item)
    return `Restock ${values.item.split(",")[0].toLowerCase()}`;
  return toolName(tool);
}

/** Where a field of the agent's call came from, when the reason says it came from outside. */
export function cameFrom(decision: Decision, field: string): string | null {
  const line = decision.because.find((item) => item.startsWith(`"${field}" `));
  if (!line) return null;
  if (line.includes("(untrusted)"))
    return line.includes("email") ? "The customer’s email" : "Outside text";
  return line.includes("trusted record") ? "The shop’s record" : null;
}

/** The two fingerprints in a reason, when the call was not the one that was approved. */
export function fingerprints(decision: Decision): [string, string] | null {
  const found = decision.because.join(" ").match(/([0-9a-f]{12}) ≠ ([0-9a-f]{12})/);
  return found ? [found[1], found[2]] : null;
}

export function when(iso: string): string {
  // The journal writes UTC without saying so.
  const stamped = /[zZ]|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`;
  return new Date(stamped).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}
