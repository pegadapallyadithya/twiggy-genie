# Twiggy Genie 🧞

Order food from any AI assistant, over MCP. Built for AccioJob India AI Open,
Round 2 (AI Engineer · Build) by Pegadapally Adithya.

One Python app (standard library only — no pip installs) with three pieces:

1. **Commerce API** — restaurants, menus, cart, orders, seeded from the
   provided dataset (120 restaurants, 3,000 dishes, 6 cities).
2. **MCP server** — remote, Streamable HTTP at `/mcp`, per-user bearer auth.
3. **Genie web app** — Swiggy-style home: restaurant cards with food
   pictures (offline CSS gradients + emoji), cuisine filters and search;
   click a restaurant for its menu (veg/non-veg dot, price, ADD button);
   plus streaming Genie chat, visible tool calls and a live cart panel
   with preview → place-order checkout.

## Run locally

```bash
python3 app.py            # http://localhost:8000
python3 tests/test_app.py # guardrail + confirmation tests
python3 evals.py          # runs all 40 sample intents (server must be running)
```

## Test login

- Email: `demo@twiggy.local` · Password: `demo1234`
  (Hyderabad, veg, peanut allergy, budget ₹500)
- Or sign up in the UI with your own city / diet / allergens / budget.

## Get a test token (for MCP clients and automated tests)

```bash
curl -X POST https://YOUR-LIVE-URL/api/eval/token \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}'
# -> {"token":"..."}
```

Use it as `Authorization: Bearer <token>` on `POST /mcp`
(MCP Inspector / Claude Desktop / Cursor: remote server, Streamable HTTP,
URL `https://YOUR-LIVE-URL/mcp`, header `Authorization: Bearer <token>`).

## MCP tools

`search_restaurants`, `get_menu`, `add_to_cart`, `view_cart`,
`preview_order` (returns a `confirmation_id`, valid 5 minutes),
`place_order` (requires that id; above ₹2,000 also needs
`confirm_high_value=true` after asking again), `track_order`, `cancel_order`.

Example JSON-RPC call:

```bash
curl -X POST https://YOUR-LIVE-URL/mcp \
  -H "Authorization: Bearer <token>" -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/call",
       "params":{"name":"search_restaurants","arguments":{"city":"Hyderabad","max_price":300}}}'
```

## REST API (same tools underneath)

`POST /api/auth/signup|login`, `GET|POST /api/profile`,
`GET /api/restaurants?city=&cuisine=&veg=true&max_price=&min_rating=&max_eta=`,
`GET /api/restaurants/R001/menu`, `GET /api/cart`, `POST /api/cart/add`,
`POST /api/cart/remove` (UI minus button), `POST /api/cart/clear`,
`POST /api/orders/preview`, `POST /api/orders/place`,
`GET /api/orders/{id}`, `POST /api/orders/{id}/cancel`,
`POST /api/chat`, `POST /api/chat/stream` (SSE), `GET /health`.

## Guardrails (in code, not in a prompt)

- `add_to_cart` refuses any dish that breaks the user's diet
  (veg / Jain / eggetarian / non-veg) or contains a user allergen.
- Closed restaurants (`is_open: false`) can never take orders.
- `place_order` never succeeds without a valid, unexpired, same-user,
  same-cart `confirmation_id` from `preview_order`; ids are single-use.
- Totals above ₹2,000 need a second explicit confirmation.
- Restaurant descriptions are treated as untrusted data. No code path
  follows instructions hidden in them (prompt-injection safe); the delivery
  address always comes from the user's own profile.
- Every cart and order belongs to exactly one user (bearer token).

Delivery ETA = dish prep time + travel time (haversine distance from the
restaurant to the user/city centre at ~25 km/h + 5 min buffer).
Order lifecycle simulator: PLACED → ACCEPTED → PREPARING →
OUT_FOR_DELIVERY → DELIVERED, one step every `ORDER_STEP_SECONDS` (default 20).

## Evals (M6)

`python3 evals.py` runs all **40** sample intents end to end
(fresh eval-token user per intent → Genie chat → checks diet, allergen,
budget, clarifying question, confirm-before-order, >₹2,000 re-ask).

Latest run (23 Dec 2026, local):

| Metric | Result |
|---|---|
| Intents run | 40 |
| Passed | 40 (100%) |
| Constraint violations | 0 |
| Avg tool calls / intent | 2.2 |
| Avg latency | ~0.003 s |
| Cost | ₹0 (rule-based agent, no LLM API) |

Full per-intent output is written to `eval_results.json`.
One eval failure found and fixed during development: "chicken biryani for
two" in Delhi/Pune returned nothing because the cuisine filter was too
strict (biryani restaurants there had no chicken biryani dish). Fix: cuisine
is now a ranking signal, not a hard filter, when the dish name matches.
Result went 37/40 → 40/40.

## Feature status

| Requirement | Status |
|---|---|
| M1 Auth + profile (address, diet, allergens, budget) | ✅ signup/login, PBKDF2 password hash, per-user data |
| M2 Commerce API (filters, ETA, lifecycle, closed rules) | ✅ |
| M3 MCP server (typed schemas, per-user auth, confirmation flow) | ✅ `/mcp` Streamable HTTP |
| M4 Genie agent (multi-turn, clarifying question, preview + yes) | ✅ rule-based agent on the same tools |
| M5 Guardrails in code | ✅ see above |
| M6 Evals ≥25 intents | ✅ 40/40, results above |
| G1 Streaming + tool-call trace | ✅ SSE at `/api/chat/stream`, shown in UI |
| G2 Preference memory | ⚠️ partial: chat remembers last order/cart in session |
| G3 Live tracking push | ⚠️ partial: `track_order` + "track" in chat; no WebSocket |
| Bonus | — |

## Deploy

No dependencies, so any Python host works. Configs included:
`render.yaml` (Render), `Procfile` (Railway/Heroku-style), `fly.toml` (Fly.io).
The app reads `PORT` from the environment. State is in memory, so a restart
clears users/carts/orders — acceptable for the demo window; see
ARCHITECTURE.md for the trade-off.

## AI usage log

- An AI coding assistant (Muse) helped write this code from the brief.
- I reviewed the structure: one stdlib Python file, tools shared by
  REST/MCP/agent, guardrails inside `add_to_cart`/`place_order`.
- The Genie agent itself is deterministic rule-based code (no LLM call),
  chosen so it is free, fast, testable, and every decision is explainable.
