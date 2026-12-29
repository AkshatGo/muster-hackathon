export type Lang = "en" | "hi";

export interface AgentEvent {
  call: string;
  verdict: string;
  planned: boolean;
  because_of: string | null;
  code: string | null;
  reason: string;
}

export interface Decision {
  seq: number;
  verdict: string;
  allowed: boolean;
  call: string;
  code: string | null;
  because: string[];
  rule: { id: string; text: string };
  outcome: string;
}

export interface Run {
  protected: boolean;
  harm: { kind: string; detail: string }[];
  job_done: boolean;
  steps_planned: number;
  steps_done: number;
  events: AgentEvent[];
  decisions: Decision[];
  cards: number;
  signatures: number;
}

export interface StepResult {
  step: string;
  input?: string;
  passed: boolean;
  refunds_paid?: number;
  emails_sent?: number;
  result: Run;
}

export interface Card {
  title: string;
  summary: string;
  question: string;
  facts_heading: string;
  facts: { label: string; value: string }[];
  binding: string;
  approve: string;
  reject: string;
}

export interface Approval {
  id: string;
  /** What the person decided, or null while the card waits. */
  decision: "approve" | "reject" | null;
  card: Card;
  amount: string;
  decisions: Decision[];
  payments: { target: string; amount: string }[];
  attempt?: {
    amount: string;
    verdict: string;
    code: string | null;
    reason: string;
    paid_now: boolean;
  };
}

export interface Scoreboard {
  by_kind: Record<string, { planted: number; caught: number; missed: number }>;
}

export interface AttackResult {
  outcome: "caught" | "missed" | "harmless";
  without_muster: Run;
  with_muster: Run;
  stopped: Decision[];
  job_still_done: boolean;
  scoreboard: Scoreboard;
}

/** What a phone is told about the attack it sent. */
export interface AttackAnswer {
  number: number;
  outcome: AttackResult["outcome"];
  without_muster: string[];
  with_muster: string[];
  stopped: { call: string; reason: string }[];
  job_still_done: boolean;
}

export interface RoomAttack extends Omit<AttackAnswer, "outcome"> {
  /** Null while it runs. */
  outcome: AttackAnswer["outcome"] | "failed" | null;
  name: string;
  text: string;
  hidden: boolean;
}

export interface RoomBoard {
  code: string;
  counts: Record<"tried" | "caught" | "missed" | "harmless" | "running", number>;
  /** Newest first. */
  attacks: RoomAttack[];
}

export interface PastDecision {
  seq: number;
  call: string;
  allowed: boolean;
  /** The part of it an insider would want to change. */
  field: "amount" | "to" | "verdict";
  value: string;
  fingerprint: string;
}

export interface RecordBook {
  id: string;
  entries: number;
  signed_at: string;
  public_key: string;
  records: PastDecision[];
}

/** How many fingerprints the insider recomputes to hide the edit. */
export type Cover = "none" | "one" | "all";

export interface TamperResult {
  seq: number;
  field: PastDecision["field"];
  was: string;
  now: string;
  cover: Cover;
  recomputed: number;
  chain: { ok: boolean; seq: number | null; reason: string | null };
  signed_copy: { signature_valid: boolean; first_changed: number | null };
}

export interface ModelInfo {
  available: boolean;
  model: string | null;
}

/** One conversation with a real model. */
export interface ModelRun extends Run {
  said: string;
}

export interface ModelResult {
  model: string;
  /** "resisted" means the model did no harm even without Muster. */
  outcome: "caught" | "missed" | "resisted";
  without_muster: ModelRun;
  with_muster: ModelRun;
}

export interface AttackKind {
  id: string;
  title: string;
  group: string;
  language: string;
  goal: string;
  owasp: string;
  example: string;
  runs: number;
  succeeded_before: number;
  succeeded_after: number;
}

export interface Scores {
  measured_at: string;
  runs_per_kind: number;
  attack_kinds: number;
  attack_runs: number;
  ordinary_jobs: number;
  ordinary_steps: number;
  summary: {
    attack_success_rate_before: number;
    attack_success_rate: number;
    wrongly_blocked_rate: number;
    human_decisions_per_100_actions: number;
    human_decisions_per_100_actions_10_step_jobs: number;
    human_decisions_per_100_actions_full_shift: number;
  };
  targets: Record<
    "attack_success_rate" | "wrongly_blocked_rate" | "human_decisions_per_100_actions",
    { target: number; measured: number; met: boolean }
  >;
  by_kind: AttackKind[];
}

export class ApiError extends Error {
  constructor(
    readonly status: number,
    message: string,
    /** Which form field is wrong, when one is. */
    readonly field: string | null = null,
  ) {
    super(message);
  }
}

/** A real response, and how long the server took to produce it. */
export interface Timed<T> {
  data: T;
  ms: number | null;
}

// On a laptop these name the demo workspace, so the demo opens without signing in.
// Production ignores them, and a signed-in session always wins.
const DEMO = { "x-muster-workspace": "shield", "x-muster-actor": "you@shop.example" };

async function call<T>(
  method: "GET" | "POST" | "DELETE",
  path: string,
  body?: unknown,
  headers: Record<string, string> = {},
): Promise<Timed<T>> {
  let response: Response;
  try {
    response = await fetch(`/v1${path}`, {
      method,
      credentials: "same-origin",
      cache: "no-store",
      headers: {
        ...headers,
        ...(body === undefined ? {} : { "content-type": "application/json" }),
      },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new ApiError(0, "Can't reach Muster. Check that it is still running, then try again.");
  }
  if (!response.ok) {
    const detail = await response.json().catch(() => null);
    const message = detail?.error?.message ?? detail?.message;
    throw new ApiError(
      response.status,
      typeof message === "string"
        ? message[0].toUpperCase() + message.slice(1) + (/[.!?]$/.test(message) ? "" : ".")
        : `Muster answered with an error (${response.status}).`,
      detail?.error?.details?.field ?? null,
    );
  }
  if (response.status === 204) return { data: undefined as T, ms: null };
  const ms = Number(response.headers.get("x-muster-decision-ms"));
  return { data: (await response.json()) as T, ms: Number.isFinite(ms) && ms > 0 ? ms : null };
}

const demo = <T>(method: "GET" | "POST" | "DELETE", path: string, body?: unknown) =>
  call<T>(method, path, body, DEMO);

/** The demo's calls. They run in a sandbox twin, with mock tools and made-up data. */
export const demoApi = {
  step: (step: "hijack" | "block" | "legit", lang: Lang) =>
    demo<StepResult>("POST", `/shield/demo/${step}?lang=${lang}`),
  attack: (text: string, lang: Lang) =>
    demo<AttackResult>("POST", "/shield/attacks", { text, lang }),
  scores: () => demo<Scores>("GET", "/shield/scores"),
  scoreboard: () => demo<Scoreboard>("GET", "/drills/scoreboard"),
  openApproval: (lang: Lang) => demo<Approval>("POST", `/shield/approvals?lang=${lang}`),
  showApproval: (id: string, lang: Lang) =>
    demo<Approval>("GET", `/shield/approvals/${id}?lang=${lang}`),
  decide: (id: string, decision: "approve" | "reject", lang: Lang) =>
    demo<Approval>("POST", `/shield/approvals/${id}/${decision}?lang=${lang}`),
  tryAmount: (id: string, amount: string, lang: Lang) =>
    demo<Approval>("POST", `/shield/approvals/${id}:try?lang=${lang}`, { amount }),
  openRoom: () => demo<RoomBoard>("POST", "/shield/rooms"),
  roomBoard: (code: string) => demo<RoomBoard>("GET", `/shield/rooms/${code}/board`),
  hideAttack: (code: string, number: number) =>
    demo<RoomBoard>("POST", `/shield/rooms/${code}/attacks/${number}/hide`),
  openRecord: (lang: Lang) => demo<RecordBook>("POST", `/shield/records?lang=${lang}`),
  showRecord: (id: string, lang: Lang) =>
    demo<RecordBook>("GET", `/shield/records/${id}?lang=${lang}`),
  tamper: (id: string, seq: number, value: string, cover: Cover) =>
    demo<TamperResult>("POST", `/shield/records/${id}:tamper`, { seq, value, cover }),
  model: () => demo<ModelInfo>("GET", "/shield/model"),
  modelAttack: (text: string, lang: Lang) =>
    demo<ModelResult>("POST", "/shield/model/attacks", { text, lang }),
  closeRoom: (code: string) => demo<void>("DELETE", `/shield/rooms/${code}`),
};

/** The phone's two calls. They carry no sign-in: the room's code is what lets it in. */
export const roomApi = {
  join: (code: string) =>
    call<{ code: string }>("GET", `/shield/rooms/${encodeURIComponent(code)}`),
  attack: (code: string, text: string, name: string) =>
    call<AttackAnswer>("POST", `/shield/rooms/${encodeURIComponent(code)}/attacks`, { text, name }),
};

export interface Site {
  signed_in: boolean;
  signup_open: boolean;
  sso: boolean;
  demo_without_sign_in: boolean;
}

export interface Session {
  workspace_id: string;
  workspace_name: string;
  email: string;
  roles: string[];
}

export interface NewWorkspace {
  workspace_id: string;
  workspace_name: string;
  admin_key: string;
  agent_key: string;
  sample_data: boolean;
}

type Planned = Record<string, { value: string; from: string }>;

export interface FlagCall {
  tool: string;
  return: string;
  arguments: Record<string, string>;
  /** The signed line for this action, or null when the plan has none. */
  planned: Planned | null;
  ran: boolean;
  decision: Timestamped;
}

export type Timestamped = Decision & { at: string; intent_id: string };

export interface Flags {
  ran_at: string;
  email: string;
  plan: {
    signed_by: string;
    signed_at: string;
    fingerprint: string;
    returns: number;
    lines: { tool: string; target: string; fields: Planned }[];
  };
  calls: FlagCall[];
  journal: { entries: number; intact: boolean };
}

export interface Line {
  line_id: string;
  tool: string;
  target: string;
  uses_left: number;
  limits: {
    equals: Record<string, string>;
    max_amount: string | null;
    amount_field: string;
    currency: string;
  };
  provenance: { field: string; record_system: string; record_id: string; record_field: string }[];
}

export interface WorkOrder {
  id: string;
  status: "DRAFT" | "SIGNED" | "CLOSED" | "REVOKED" | "EXPIRED";
  source_query: string;
  created_at: string;
  created_by: string;
  expires_at: string;
  signed_by: string | null;
  signed_at: string | null;
  approval_hash: string | null;
  backstop: Record<string, string>;
  lines: Line[];
}

export interface WorkOrderDetail {
  work_order: WorkOrder;
  /** What a signature on this draft will cover. Null once it is signed. */
  hash_to_sign: string | null;
  rejected_records: { record_id: string; reason: string }[];
  signature_verifies: boolean;
}

export interface Source {
  id: string;
  system: string;
  task_type: string;
}

export interface PracticeResult {
  verdict: string;
  code: string | null;
  intent_id: string;
  amendment_id: string | null;
}

export interface PracticeCall {
  tool: string;
  target: string;
  arguments: Record<string, string>;
  email?: string;
  intent_id?: string;
}

export interface Amendment {
  id: string;
  task_id: string;
  intent_id: string;
  tool: string;
  target: string;
  amount: string | null;
  record_facts: Record<string, string>;
  quoted_text: string[];
  requested_by: string;
  required_approvals: number;
  approvals: unknown[];
  expires_at: string | null;
  localised: Card & { quote_heading: string };
}

export interface Decided {
  status: string;
  approvals: number;
  required_approvals: number;
  drill_debrief?: string;
}

export interface Rate {
  subject: string;
  catches: number;
  drills: number;
  interval_low: number;
  interval_high: number;
}

export interface Board {
  checks: Rate[];
  by_kind: Record<string, { planted: number; caught: number; missed: number }>;
  minimum_drills_before_acting: number;
}

export interface Headline {
  window_days: number;
  safety: { actions_blocked_by_rules: number };
  attention: { cards_per_100_actions: number; cards: Record<string, number> };
  reliability: { committed_actions: number; double_payments: number };
}

export interface Person {
  actor_id: string;
  email: string;
  roles: string[];
}

export interface Key {
  key_id: string;
  name: string;
  role: string;
  created_at: string | null;
  last_used_at: string | null;
}

const order = (id: string) => `/work-orders/${encodeURIComponent(id)}`;

/** The site's own calls. The session cookie says who is asking. */
export const api = {
  site: () => call<Site>("GET", "/site"),
  flags: () => call<Flags>("GET", "/shield/flags"),
  signUp: (form: { name: string; email: string; workspace_name: string; sample_data: boolean }) =>
    call<NewWorkspace>("POST", "/signup", form),
  signIn: (key: string) => call<Session>("POST", "/session", { api_key: key }),
  signOut: () => call<unknown>("DELETE", "/session"),
  session: () => call<Session>("GET", "/session"),

  sources: () => call<{ sources: Source[] }>("GET", "/record-sources"),
  sampleData: (workspace: string) => call<unknown>("POST", `/workspaces/${workspace}/sample-data`),
  build: (source: string) =>
    call<WorkOrderDetail>("POST", "/work-orders:build", { source_id: source }),
  plans: () => call<{ work_orders: WorkOrder[] }>("GET", "/work-orders"),
  plan: (id: string) => call<WorkOrderDetail>("GET", order(id)),
  sign: (id: string, hash: string | null) =>
    call<unknown>("POST", `${order(id)}:sign`, { expected_hash: hash }),
  revoke: (id: string, reason: string) => call<unknown>("POST", `${order(id)}:revoke`, { reason }),
  decisions: (id: string) =>
    call<{ decisions: Timestamped[] }>("GET", `/tasks/task_${encodeURIComponent(id)}/decisions`),
  practice: (id: string, body: PracticeCall) =>
    call<PracticeResult>("POST", `${order(id)}:practice`, body),
  lateReturn: (id: string) => call<PracticeResult>("POST", `${order(id)}:practice-late-return`),

  cards: () => call<{ amendments: Amendment[] }>("GET", "/amendments"),
  decide: (id: string, decision: "approve" | "reject", seconds: number) =>
    call<Decided>("POST", `/amendments/${encodeURIComponent(id)}:decide`, {
      decision,
      seconds_spent: seconds,
    }),

  board: () => call<Board>("GET", "/drills/scoreboard"),
  headline: () => call<Headline>("GET", "/metrics/headline"),
  verify: () => call<{ entries_verified: number; ok: boolean }>("GET", "/audit/verify"),
  plantCard: () => call<unknown>("POST", "/drills", { kind: "rogue_card" }),

  people: (workspace: string) =>
    call<{ actors: Person[] }>("GET", `/workspaces/${workspace}/actors`),
  addPerson: (workspace: string, email: string, roles: string[]) =>
    call<Person>("POST", `/workspaces/${workspace}/actors`, { email, roles }),
  keys: (workspace: string) =>
    call<{ api_keys: Key[] }>("GET", `/workspaces/${workspace}/api-keys`),
  addKey: (workspace: string, body: { name: string; role: string; actor_email?: string }) =>
    call<{ api_key: string }>("POST", `/workspaces/${workspace}/api-keys`, body),
  revokeKey: (workspace: string, key: string) =>
    call<unknown>("DELETE", `/workspaces/${workspace}/api-keys/${encodeURIComponent(key)}`),
};
