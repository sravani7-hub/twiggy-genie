# Twiggy Genie

**India AI Open – Round 2 · AI Engineer (Build)**

Order food using natural-language chat or an external Model Context Protocol (MCP) client. One commerce service enforces the same safety policy for the web agent and external MCP callers. This is a simulation: no real payment, restaurant or delivery integration.

**Live submission:** [Genie web app](https://twiggy-genie-cppn.onrender.com) · [API docs](https://twiggy-genie-cppn.onrender.com/docs) · [Health](https://twiggy-genie-cppn.onrender.com/health) · MCP endpoint `https://twiggy-genie-cppn.onrender.com/mcp`.

## Quick start

Python 3.12 is recommended.

```bash
python -m venv .venv
# Linux/macOS
source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
python scripts/download_dataset.py
python -m uvicorn twiggy.main:app --host 0.0.0.0 --port 8000
```

Open **http://localhost:8000**. Sign up with diet, allergens, address, budget and city. Optional latitude and longitude are editable in Profile; ETA uses city-centre coordinates if not provided. API docs: `/docs`. Health: `/health` (verify **120 restaurants and 3,000 dishes**, official dataset source, and the selected storage backend). SQLite works without any database account; setting `DATABASE_URL` selects durable PostgreSQL instead.

The official [Twiggy Genie v1 release](https://github.com/neeraj0786/aiopen-r2-datasets/releases/tag/twiggy-v1) is downloaded with a pinned SHA-256 by the script. Its original IDs and labels are preserved. The original release ZIP is bundled in `data/twiggy_genie_v1.zip` (unchanged, checksum verified) to avoid a CI or deployment dependency on availability of the external download. The setup script falls back to the original public release URL if the bundled file is absent. A labeled synthetic fixture exists only for offline development when the release is missing; do not use it for the competition.

### Optional real model tool calling

Set the following server environment variables (never put API keys in frontend or Git):

```bash
export LLM_API_KEY="YOUR_PROVIDER_KEY"
export LLM_BASE_URL="https://api.groq.com/openai/v1"
export LLM_MODEL="YOUR_TOOL_CALLING_MODEL"
```

Genie uses an OpenAI-compatible tool-calling request to extract meal-search hints. The model is not trusted with authorizing a purchase, removing restrictions, or setting a numeric budget or quantity: those are handled by deterministic parsing and business rules. All commerce calls go through an **actual official MCP Python SDK client** over Streamable HTTP. There is a no-key deterministic fallback, including multistep confirmation, quantity changes, safe swaps and clarification. Settings in `.env.example` are examples; export them or pass `--env-file .env` to Uvicorn (install python-dotenv if needed).

The reported local evaluation used fallback mode, not an LLM provider. Set a real provider key and rerun before claiming LLM-mode results.

## Test logins and reviewer access

The deployed app supports public self-signup. There is no shared, pre-existing reviewer account; using a fresh account prevents other reviewers from interfering with the cart or order history.

1. Open the [live web app](https://twiggy-genie-cppn.onrender.com) in an incognito/private window and click **Sign up**.
2. Use a unique test email (for example, `reviewer-<random>@example.test`), any test password of at least eight characters, and the name `Reviewer`. These are signup instructions, not published account credentials.
3. Set city to Hyderabad, diet to vegetarian, allergies to peanut and dairy, budget to ₹500, and a simulated delivery address. Sign out and sign back in with the credentials you just created.
4. Try “I want veg dum biryani under ₹500 without peanuts or dairy.” A compatible preview should appear. Saying “yes” places a simulated order; no real payment occurs.

Automated reviewers can instead obtain their own fresh bearer token using the required `POST https://twiggy-genie-cppn.onrender.com/api/eval/token` contract described below. The live database is persistent; no human or provider credentials are shared in the repo.

## External MCP client

MCP endpoint: **`/mcp`**, Streamable HTTP, auth via `Authorization: Bearer TOKEN`. No session is shared across users. All eight tools have typed input and output schemas.

### Test token (required contract)

```bash
curl -X POST http://localhost:8000/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
```

Response: `{"token":"..."}`. Each call creates a fresh user and cart; tokens expire in seven days. Replace localhost with your deployed base URL for the evaluator. Supported diets: **veg, jain, eggetarian, nonveg**.

### MCP Inspector

```bash
npx @modelcontextprotocol/inspector
```

Select Streamable HTTP, enter `http://localhost:8000/mcp`, add Authorization/Bearer token, connect, then list tools. A remote client can use the same URL and token. For a client accepting JSON URL/headers configuration:

```json
{
  "mcpServers": {
    "twiggy": {
      "url": "https://YOUR_DEPLOYED_HOST/mcp",
      "headers": { "Authorization": "Bearer YOUR_TEST_TOKEN" }
    }
  }
}
```

Client UI/config syntax varies; the required transport and bearer header are the same. For a reproducible **real SDK client** test run `python tests/integration.py` against the running server.

| MCP tool | Example input | Purpose |
|---|---|---|
| search_restaurants | `{"cuisine":"South Indian","diet":"veg","max_total":300,"max_eta_minutes":30,"exclude_allergens":["peanut"]}` | Matching open restaurants and dishes |
| get_menu | `{"restaurant_id":"R001"}` | Safe items from restaurant |
| add_to_cart | `{"dish_id":"D0001","quantity":1}` | Add; validates profile and cart |
| view_cart | `{}` | Cart and cost |
| preview_order | `{}` | Single-use, expiring confirmation ID |
| place_order | `{"confirmation_id":"ID_FROM_PREVIEW"}` | Place only after user says yes |
| track_order | `{"order_id":"TG-..."}` | Status and timeline |
| cancel_order | `{"order_id":"TG-..."}` | Cancel before preparation |

Example dish D0001 is not necessarily compatible with all profiles, budgets or ETAs. First use search/menu and choose an actual matching ID. `add_to_cart` supports `action: set, replace, remove, clear`, quantity and constraints (diet, excluded allergens, total, ETA, spice). A default budget may only be exceeded with a deliberate override, and the resulting checkout requires an additional confirmation. Explicit maximum totals are enforced on every mutation and checkout.

**Important:** External MCP clients must ask their human for consent before calling place_order. A bearer token proves account identity, not the human's spoken/written intent. Genie enforces exact affirmative messages in server code and only after a pending preview. The commerce backend enforces the confirmation capability regardless of client.

## Implemented requirements

- **M1:** signup/login with salted scrypt password hash and random hashed bearer tokens; isolated profiles, carts, orders; profile changes invalidate confirmations. 
- **M2:** REST catalogue, menu, cart, order and cancel endpoints; city/cuisine/diet/spice/allergen/budget/rating/ETA filters. ETA = dish prep minutes + five-minute pickup allowance + distance-based travel (Haversine × road factor, 20 km/h). Each order uses a single restaurant; closed restaurants are blocked. Simulated state changes use persisted creation timestamps.
- **M3:** remote authenticated Streamable HTTP MCP SDK, typed schemas and five-minute single-use confirmation bound to user, total and cart version. Real SDK integration checks.
- **M4:** Genie chat, visible tools, cart preview, exact explicit yes, one clarifying question for vague requests, swap and quantity edits, safe alternatives. Optional provider-based intent parsing, fallback mode works without a key.
- **M5:** guardrails in commerce code at add/preview/place, fail closed when allergy metadata is absent; no restaurant descriptions in agent/tool responses; explicit budgets respected; above ₹2,000 or default-budget override requires two confirmation calls.
- **M6:** all 40 official intents run end to end via web chat → MCP → commerce; actual logs in `data/eval-results.json`.
- **Good-to-have:** streamed chat/tool trace, repeat last non-cancelled order via "my usual", SSE order status pushed to the cart and chat.
- **Bonus:** browser speech recognition (where supported) and read-aloud. No group orders or weather integration.

## Testing and results

With server running from repository root:

```bash
python tests/unit.py
python tests/integration.py
python scripts/evaluate.py
# or against deployed service
python scripts/evaluate.py --url https://YOUR_DEPLOYED_HOST
```

CI runs dataset setup, unit tests, real SDK integration and the complete intent suite on both SQLite and a real PostgreSQL service.

**Measured local PostgreSQL, fallback-mode run on official v1 dataset** (not organizer scores, no LLM API requests):

| Metric | Result |
|---|---:|
| Intents | 40 |
| Task success | 35 / 40 (87.5%) |
| Detected constraint violations | 0 |
| Mean tool calls per full intent | 3.98 |
| Mean local end-to-end latency | 182.7 ms |
| Total LLM provider cost | $0.00 (no provider calls) |

When enabled, provider token counts are collected. For known prices set both `LLM_INPUT_USD_PER_MILLION` and `LLM_OUTPUT_USD_PER_MILLION`; otherwise cost is reported as unknown. The evaluator checks that no orders exist before confirmation, verifies dietary/allergen/total constraints on the cart and final order, and asserts a second confirmation where requested. It conservatively fails order-staging tasks when no safe requested meal exists. It does not estimate hidden-test scores.

**Five failures (IDs 5, 15, 20, 29, 34):** The official release contains no matching paneer biryani at open Pune restaurants and no matching chicken biryani at open Delhi/Pune restaurants; some requested desserts do not match the city/allergen/₹150 limits. Genie returns alternatives rather than inventing a dish, changing cities, or quietly exceeding budget. The above-₹2,000 policy is separately tested with a known valid large cart, including the required second approval. Intent 6 refers to a restaurant name absent in the actual release: Genie offers a safe alternative. Results and reasons are in the JSON report.

**Regression results:** 8 unit tests passed on SQLite and local PostgreSQL, including account/cart/order/conversation persistence after reconnect, expiry, concurrent placement, status progression, profile revalidation, missing allergen metadata, search grounding, and compound allergen exclusions. Real MCP client checks passed for authenticated schemas, diet/allergen constraints, budget, closed restaurant, account isolation, old/reused confirmation, additional confirmation, cancellation, chat swap, quantity changes, login/signup and descriptions excluded from outputs. Added regression for a vegetarian Hyderabad profile excluding peanut and dairy: chicken biryani is rejected and eligible veg dum biryani is previewed; quantity changes, natural-language “Clear the cart.”, and empty-cart clarification are also tested. The dataset labels peanut and tree_nut are handled separately, while the broad label nuts excludes both. Dataset-only matching is not real-world allergen certification. No organizer hidden tests run.

## Deployment

### Render (one web service, public HTTPS)

1. Create a Render Web Service from this **public** repo. The provided `render.yaml` can bootstrap the service, or use Python runtime with build `pip install -r requirements.txt && python scripts/download_dataset.py`.
2. Set start command `uvicorn twiggy.main:app --host 0.0.0.0 --port $PORT`, health check `/health`.
3. Add your model API credential as a server-only environment variable (optional for demo).
4. Verify the actual HTTPS URL in the browser, get a fresh test token there, and run external MCP and eval scripts against that URL. The **same host** serves UI, REST and `/mcp`.
5. For durable data on the free web service, create a PostgreSQL project (e.g. [Neon](https://console.neon.tech/)), copy its connection URI with TLS enabled, then add a **secret environment variable** `DATABASE_URL` in Render. Keep the URI private; never place it in Git, the frontend, or chat. A pooled Neon URI is supported; server-side prepared statements are disabled for pooler compatibility. The app creates tables automatically on startup. `DATABASE_URL` takes precedence over `DATABASE_PATH`.
6. Deploy, check `/health` reports `"storage":"postgresql"`, then sign up (existing ephemeral SQLite accounts are not automatically migrated). Create a cart or simulated order, redeploy the same code, and check that the same credentials and order history still work. A failed PostgreSQL connection stops startup; the app never silently switches to ephemeral SQLite.
7. If you intentionally leave `DATABASE_URL` unset, SQLite is selected. Render's free web filesystem is temporary and may erase data after a deploy or restart. A paid persistent disk mounted at `/var/data` with `DATABASE_PATH=/var/data/twiggy.sqlite` is another option; retain one worker/instance for the demo.

For local PostgreSQL testing, set `DATABASE_URL` to a dedicated disposable test database before running the test commands. Do not run the synthetic test suite against a production database containing real user data.

Docker alternative: `docker build -t twiggy-genie . && docker run --rm -p 8000:8000 -v twiggy-data:/var/data -e DATABASE_PATH=/var/data/twiggy.sqlite twiggy-genie`.

A deployment configuration is included. A public HTTPS deployment and provider key must be configured and verified before competition submission. A source repository by itself is not the live link.

## AI usage log and participant verification

AI-assisted development was permitted by the challenge. This log records how ChatGPT was used and what was verified; it is not a claim that the participant manually authored every line.

| Date (IST) | AI-assisted work | Participant / verification |
|---|---|---|
| 21 Dec 2026 | Designed the commerce API, typed MCP tools, agent, UI, data import, and tests; generated and iterated implementation and documentation. | Reviewed the challenge brief and provided the official dataset and repository. |
| 21 Dec 2026 | Diagnosed deployment issues, pinned dataset and dependencies, improved search, allergy-list parsing, ambiguous-intent handling, cart edits, and confirmation logic. | Configured Render and the Groq model; manually tested ordering, vegetarian profile, allergy exclusions, quantity changes, swaps, and the ₹2,000 confirmation flow. |
| 21 Dec 2026 | Added PostgreSQL storage, per-user transaction locking, tests on both database engines, and CI configuration; documented limitations. | Created a Neon database and configured it on Render; redeployed. Live account/order persistence and the remote MCP SDK were verified. |
| 21 Dec 2026 | Reviewed submission links, commit history, documentation, and common credential patterns; added this reviewer-access section and AI usage log. | Submission and the code-understanding walkthrough remain the participant's responsibility. |

Real provider keys and database connection strings are configured as hosting environment variables, not committed. Evaluation results in this README are measured local deterministic-mode results, not hidden-test results or a live LLM benchmark.

## Limitations

The catalogue is a contest simulation. The app cannot guarantee real-world food allergen or cross-contact safety; ingredient metadata must be verified by the actual restaurant. ETA is an estimate, not route traffic. A limited rule-based language parser handles common English requests, with optional model parsing for unfamiliar wording. The LLM integration and browser speech feature require external browser/provider support. The public eval-token endpoint is intentionally unauthenticated per the required contract; production usage needs abuse rate limits and account verification. PostgreSQL provides durable commerce transactions, but the chat lock is still process-local; use one web worker/instance for this demo. A production multi-instance agent needs database-backed conversation coordination and rate limits.

See [ARCHITECTURE.md](ARCHITECTURE.md) for module boundaries, security rationale and walkthrough.
