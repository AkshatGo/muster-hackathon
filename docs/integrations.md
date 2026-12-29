# Integrations

Connectors to build work orders from, chat apps to approve cards in, single sign-on for
the console, and the built-in checker. Each is off until its settings are present.

## Record-source connectors

A record source chooses a connector with its `query`, written as
`<connector>:<resource>[?<params>]`. A query without a known prefix keeps using the
records seeded on the source (the demo, the tests).

| Connector | Query | Settings |
|---|---|---|
| Stripe | `stripe:charges?status=succeeded` (also `payment_intents`, `refunds`, `disputes`, `invoices`, `payouts`) | `MUSTER_STRIPE_API_KEY` (a restricted, read-only key) |
| Shopify | `shopify:orders?financial_status=paid` (also `customers`, `products`, `draft_orders`, `checkouts`) | `MUSTER_SHOPIFY_SHOP_DOMAIN`, `MUSTER_SHOPIFY_ACCESS_TOKEN`, `MUSTER_SHOPIFY_API_VERSION` |
| ERP / internal | `erp:returns?status=RECEIVED` reads `GET <base>/returns?status=RECEIVED` | `MUSTER_ERP_BASE_URL` (https), `MUSTER_ERP_API_KEY`, `MUSTER_ERP_AUTH_HEADER`, `MUSTER_ERP_AUTH_SCHEME` |

What every connector guarantees about the records it returns:

- **Nested as the system returns them**, so a mapping can name `customer.id`.
- **Amounts in major units** as decimal strings. Stripe's minor units are converted,
  zero-decimal currencies included; the original is kept as `<field>_minor`.
- **`updated_at`** as timezone-aware ISO 8601, for the eligibility rule's `max_age`.
- **`status_set_by`** is `stripe` or `shopify`, because those statuses are set by the
  platform's own processing. The ERP connector does not invent one: your ERP returns its
  own provenance field, and the eligibility rule names it.
- **Free text is quarantined.** Descriptions, notes, tags and metadata move under
  `free_text`. A `FieldMapping` reading from `free_text.*` is refused when the source is
  defined, so a customer's words can never become an argument.
- **No partial answers.** Retries on 429 and 5xx with backoff; anything else, or a next
  page on another host, raises `connector_error` and no work order is built.
- **Fail closed.** A source naming a connector that is not configured is an error, not
  an empty batch.

A Stripe refunds source, end to end:

```json
{
  "id": "stripe_refunds",
  "system": "stripe",
  "task_type": "refund_batch",
  "query": "stripe:charges?status=succeeded",
  "eligibility": {"requires": {"status": "succeeded"}, "set_by": ["stripe"], "max_age": "P30D"},
  "templates": [{
    "tool": "issue_refund",
    "target_field": "id",
    "target_prefix": "charge:",
    "fields": [
      {"line_field": "amount", "record_field": "amount", "kind": "max_amount"},
      {"line_field": "payee", "record_field": "payment_method"}
    ]
  }]
}
```

## Slack approvals

1. Create a Slack app. Bot scopes: `chat:write`, `users:read`, `users:read.email`.
   Install it to your workspace and invite the bot to the review channel.
2. Interactivity → Request URL: `<MUSTER_PUBLIC_URL>/integrations/slack/interactions`.
3. Set `MUSTER_SLACK_BOT_TOKEN`, `MUSTER_SLACK_SIGNING_SECRET`, `MUSTER_SLACK_TEAM_ID`
   and `MUSTER_PUBLIC_URL`.
4. Register the channel: `POST /v1/webhooks {"url": "slack:C0123ABCD", "events": ["card.created"]}`.

Each card arrives with record facts first, the checker's advice, any customer text as an
escaped, labelled quote (it cannot `@channel` or link), and Approve / Reject / Open in
console. Pressing a button:

- verifies Slack's signature and a five-minute freshness window, and refuses any Slack
  workspace other than `MUSTER_SLACK_TEAM_ID`;
- looks up the presser's **verified Slack email** in the card's Muster workspace and
  uses their directory roles. Someone not in the directory is refused, privately;
- calls exactly the same decision path as the console: separation of duties, two
  approvers above the threshold, expiry, drill scoring, the journal;
- replaces the message with the outcome, and tells only the decider if it was a drill.

## Microsoft Teams

Create a Teams workflow from "Post to a channel when a webhook request is received" and
register `teams+<its URL>` for `card.created`. Cards arrive as Adaptive Cards with the
same facts, advice and quotes, and an **Open to decide** button to the console. Teams
workflows cannot call back, so the decision is made under the reviewer's own console
sign-in rather than trusting a name from a chat client.

## Console sign-in

- **SSO (OpenID Connect).** Set `MUSTER_OIDC_ISSUER`, `MUSTER_OIDC_CLIENT_ID`,
  `MUSTER_OIDC_CLIENT_SECRET` and `MUSTER_PUBLIC_URL`; register
  `<MUSTER_PUBLIC_URL>/console/oidc/callback` with your provider. Authorization code
  flow with PKCE, state and nonce in a signed short-lived cookie; issuer, audience,
  expiry, nonce and `email_verified` are checked. The provider proves the email; the
  **Muster directory decides** whether that email may sign in, and with which roles.
- **Your own API key.** People can exchange their personal key for a session. Agent
  keys are refused.
- Sessions carry a signed expiry (`MUSTER_SESSION_TTL`, default 8 hours) and are
  `Secure` cookies behind HTTPS.

## The built-in checker

On every card, in Slack and Teams, and at `POST /v1/checker:assess`. `MUSTER_CHECKER`:

- `heuristic` (default): deterministic and explained. Flags instructions hidden in
  quoted text, changed destinations, amounts above the record, actions no line covers,
  invisible or mixed-script characters in targets, and bursts.
- `model`: adds a second opinion from the configured model provider. It can raise the
  risk, never lower it; if the model is down or answers nonsense, the heuristic verdict
  stands.
- `off`.

The verdict is advice. It approves nothing, and it is identical for drills and real
work, so it tells nobody which is which.
