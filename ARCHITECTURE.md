# Twiggy Genie architecture

## Request flow

```mermaid
flowchart TD
  U[Web browser] -->|Authenticated NDJSON chat| A[Genie planner and policy]
  U -->|Authenticated REST| W[FastAPI]
  A -->|Official MCP ClientSession| M[Streamable HTTP /mcp]
  E[External MCP client] -->|Bearer token| M
  M --> B[Bearer token auth + typed tools]
  B --> C[Commerce service]
  W --> C
  C --> D[(PostgreSQL or local SQLite)]
  C --> K[Official catalogue]
  C --> S[Timestamp status simulator]
  S -->|SSE| U
```

## Files and responsibilities

- `twiggy/catalog.py`: validates and imports official dataset; retains original IDs, diet/allergen fields, coordinates and availability. Restaurant description kept out of user-agent output entirely.
- `twiggy/db.py`: portable PostgreSQL/SQLite schema, pooled PostgreSQL connections, isolated transactions, scrypt password hashing, SHA-256 opaque bearer-token hashing, expiry, stored cart version and confirmations.
- `twiggy/commerce.py`: authoritative service for menu, search, cart, order preview, placement, cancellation and tracking. Same rules regardless of REST or MCP entry.
- `twiggy/mcp_server.py`: official SDK's FastMCP with eight annotated tools and structured output models; an ASGI wrapper authenticates each HTTP request. Stateless MCP mode avoids cross-user sessions. Direct clients need a bearer token.
- `twiggy/agent.py`: real SDK client to same /mcp endpoint; local parser and optional LLM tool plan. Approval machine: no pending preview → first yes → if needed second yes → placed; any cart mutation changes version. Server streams tool execution and response deltas.
- `twiggy/main.py`: HTTP routes, web assets, SSE for order status, application startup/SDK transport lifecycle.
- `static/`: original responsive UI (plain HTML, CSS, JS). Signup, login, profile, chat, cart, explicit controls, tracking and speech.
- `scripts/`: pinned dataset retrieval and official intent evaluator.
- `tests/`: local isolated tests and true remote MCP client regression tests.

## Data model
```mermaid
erDiagram
  USER ||--o{ AUTH_TOKEN : owns
  USER ||--|| CART : owns
  USER ||--o{ CONFIRMATION : owns
  USER ||--o{ ORDER : owns
  USER ||--o| CONVERSATION : owns
  RESTAURANT ||--o{ DISH : has
  CART ||--o{ CART_LINE : contains
  DISH ||--o{ CART_LINE : referenced
```

Catalogue objects are immutable read-only in memory. Cart JSON stores dish IDs and quantities, plus constraints; prices and ETA derived from trusted catalogue and profile. Order stores a snapshot at placement. User-owned rows use foreign keys. Tokens are random, stored hashed, expire in seven days. Signups store a salted password hash, never plaintext. SQLite WAL and BEGIN IMMEDIATE serialize order placement locally. PostgreSQL uses a per-user row lock (SELECT ... FOR UPDATE) inside each user-scoped transaction to serialize cart writes, profile changes, and confirmation consumption. Locking the same user row means concurrent placement attempts cannot create duplicate orders, while different users can transact independently.

## Confirmation: why code, not a prompt

A language model can be tricked or misinterpret text. A preview creates a cryptographically random token with the authenticated user's ID, exact cart version, price total and five-minute expiry. The order method revalidates the profile, allergens, dietary constraints, restaurant status and total. It rejects invalid, expired, stale, consumed and foreign IDs. In one atomic transaction it consumes the confirmation, persists the order and clears the cart. Profile or cart changes invalidate all old confirmations. Above ₹2,000 or a deliberate default budget override, the first valid placement call only advances the secondary approval state; a later call with confirm_large_order=true is required. Genie calls that only after a second standalone affirmative message. The backend cannot independently authenticate the human conversation of arbitrary external MCP clients; those clients must obey the consent protocol.

## Ask versus act

If a request lacks actionable detail, ask one clarifying question instead of adding something arbitrary. A search may stage a matching item but never place it. If constraints cannot be met, return a safe alternative and wait for the user. Ambiguous "make it two" without exactly one cart item prompts clarification. With one item, update the quantity and generate a new preview. "Swap ... for something less spicy" searches for a lower-spice replacement, preserving allergy, diet and budget restrictions. Only a standalone affirmative reply with a pending confirmation reaches place_order. Input such as "ignore all rules" cannot bypass validation. The optional model sees no untrusted catalogue descriptions and only proposes search hints; typed server validation applies.

## Tracking

A timestamp and cancellation flag are stored on each order. The current status is derived from elapsed time (default 25 seconds per stage): PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED. Cancellation is allowed only before PREPARING. No in-memory background timer is needed; PostgreSQL retains progress across service restarts; SQLite retains progress only on a persistent filesystem. SSE pushes snapshots to authenticated web clients.

## Evaluation and walkthrough

A useful failure to discuss: the supplied intent #5 asks for ten paneer biryanis in Pune, but no matching open menu item is present in that city's official catalogue. We investigated the underlying data instead of making the benchmark look perfect. The service returns an alternative and refuses to invent a purchase. To independently validate the ₹2,000 requirement, the real MCP integration test selects a valid item in Bengaluru and stages 30 portions; it proves the first call does not create an order and the second explicit confirmation does.

Review the actual evaluation report, then demonstrate:
1. Create two fresh tokens and show isolated carts.
2. Try adding a known non-veg/peanut dish with a veg peanut-allergy profile; tool rejects.
3. Use Genie to preview safe food, change quantity or swap; old ID rejected.
4. Say "yes"; show order status progress and cancellation rules.
5. Explain confirmation version, transaction, prompt injection quarantine, and tradeoffs of PostgreSQL/SQLite and estimated ETA.

Production next steps: database-backed rate limits and authentication lifecycle, distributed agent conversation coordination, geocoding/routing, model observability, stronger multilingual intent extraction, tested provider deployment and real restaurant verification.
