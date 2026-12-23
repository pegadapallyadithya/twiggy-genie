# Architecture — Twiggy Genie

## Diagram

```
  Claude / Cursor / MCP Inspector          Browser (Genie web app)
              |  POST /mcp (JSON-RPC,                |  GET /  (static UI)
              |  Bearer token)                       |  POST /api/chat/stream (SSE)
              v                                      v
  +---------------------------------------------------------------+
  |                     app.py (Python stdlib)                    |
  |                                                               |
  |  Auth: signup/login (PBKDF2) · eval token · bearer tokens     |
  |                                                               |
  |  8 tools (ONE implementation, three callers):                 |
  |  search_restaurants · get_menu · add_to_cart · view_cart      |
  |  preview_order · place_order · track_order · cancel_order     |
  |        ^                ^                    ^                |
  |     MCP layer        REST API           Genie agent           |
  |                                            (rule-based)       |
  |  Guardrails inside the tools: diet, allergen, closed          |
  |  restaurant, confirmation id, >Rs2000 re-confirm              |
  +---------------------------------------------------------------+
              |  in-memory store: users, carts, orders,
              |  confirmations, chat state
              v
  data/restaurants.json (120) · data/dishes.json (3,000)
```

## Why one file, stdlib only

- Deploys anywhere with zero installs; nothing to break before the deadline.
- Every line is explainable in the walkthrough.
- The important design point is not the framework: it is that REST, MCP and
  the agent all call the **same tool functions**, so guardrails cannot be
  bypassed by choosing a different client.

## Data model

- **User**: id, email, salt + PBKDF2 password hash, profile
  (name, address, city, diet, allergens, budget, optional lat/lng),
  cart (list of {dish_id, qty}), orders (dict by order_id).
- **Token**: opaque random string → user_id. Eval tokens create a fresh
  user from the posted profile, exactly per the required contract.
- **Confirmation**: id → {user_id, cart_hash, total, expiry}. The cart hash
  binds the confirmation to the exact cart that was previewed.
- **Order**: id, items snapshot, total, address (from user profile),
  placed_at, cancelled flag. Status is derived from elapsed time
  (simulator), so no background thread is needed.

## Key decisions / trade-offs

1. **Confirmation id lives in code, not in the prompt.** An LLM can be
   talked into skipping a step; `place_order` cannot. It checks the id
   exists, belongs to this user, is unexpired, matches the current cart
   hash, and deletes it after use (no replay). Above ₹2,000 it also
   requires `confirm_high_value=true`, which the agent only sends after
   asking again.
2. **Guardrails in `add_to_cart`.** Diet/allergen/closed checks run at the
   moment a dish enters the cart, for every client (MCP, REST, agent).
   Search also only surfaces restaurants with at least one safe dish.
3. **Restaurant text is data, never instructions.** Descriptions are
   returned for display; no logic reads them. The delivery address only
   ever comes from the user's profile, so injected text cannot change it.
4. **Rule-based agent instead of an LLM.** Free, ~3 ms, deterministic,
   40/40 on the sample intents, and every decision can be explained.
   It parses budget/quantity/cuisine/dish words, ranks safe dishes
   (rating + name match + spice − ETA), asks one clarifying question when
   the request is vague, supports "make it two" / "swap, less spicy",
   always previews, and waits for "yes". Trade-off: less flexible language
   understanding than an LLM; the tool layer is LLM-ready if swapped later.
5. **In-memory state.** Simple and fast; resets on restart. For production
   this becomes Postgres (users/orders) + Redis (tokens/confirmations)
   with the same tool functions. Dataset (120 + 3,000 rows) is loaded once
   at startup and indexed by id and restaurant.
6. **ETA** = prep_minutes + haversine distance / 25 km/h + 5 min.
   User location = profile lat/lng, else the city centre.

## Ask vs act (agent)

- **Ask** when: request is vague ("something nice"), cart is empty and the
  user says "make it two", total > ₹2,000, or before placing any order
  (preview + wait for "yes").
- **Act** when: a safe dish clearly matches; then add + preview in one turn
  and show the tool calls so the user sees exactly what happened.
- **Refuse + alternative** when the asked dish breaks diet/allergen rules.
