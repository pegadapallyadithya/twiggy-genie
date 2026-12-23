"""
Twiggy Genie - AccioJob India AI Open Round 2
One simple Python file (standard library only, no pip installs).

Three pieces in one app:
  1. Commerce API   -> /api/...   restaurants, menus, cart, orders
  2. MCP server     -> /mcp       Streamable HTTP, JSON-RPC, bearer token
  3. Genie web app  -> /          chat UI in static/index.html

Why stdlib only? Easy to deploy anywhere and easy to explain line by line.
State (users, carts, orders) is in memory: simple for a demo, resets on restart.
"""
import hashlib, hmac, json, math, os, re, secrets, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

BASE = Path(__file__).parent
RESTAURANTS = json.loads((BASE / "data/restaurants.json").read_text())
DISHES = json.loads((BASE / "data/dishes.json").read_text())
REST_BY_ID = {r["id"]: r for r in RESTAURANTS}
DISH_BY_ID = {d["id"]: d for d in DISHES}
DISHES_BY_REST = {}
for d in DISHES:
    DISHES_BY_REST.setdefault(d["restaurant_id"], []).append(d)

# City centres, used as the user's location for ETA when no lat/lng is given.
CITY_CENTRE = {
    "Bengaluru": (12.9716, 77.5946), "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090), "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707), "Pune": (18.5204, 73.8567),
}
ORDER_STEP = int(os.environ.get("ORDER_STEP_SECONDS", "20"))  # simulator speed
CONFIRM_TTL = 300  # confirmation id valid for 5 minutes

def norm_allergen(a):
    a = str(a).strip().lower().replace(" ", "_").replace("-", "_")
    return {"peanuts": "peanut", "tree_nuts": "tree_nut", "nuts": "tree_nut"}.get(a, a)

# ---------------- in-memory store ----------------
LOCK = threading.Lock()
USERS = {}        # user_id -> user dict (profile, password hash, cart, orders)
TOKENS = {}       # bearer token -> user_id
EMAILS = {}       # email -> user_id
CONFIRMATIONS = {}  # confirmation_id -> {user_id, cart_hash, total, expires}
CHAT_STATE = {}   # user_id -> {pending_confirmation, last_dish_id, ...}

def new_user(email, password, profile):
    uid = "U" + secrets.token_hex(4)
    salt = secrets.token_hex(8)
    pw_hash = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 50_000).hex() if password else ""
    user = {"id": uid, "email": email, "salt": salt, "pw_hash": pw_hash,
            "profile": profile, "cart": [], "orders": {}}
    USERS[uid] = user
    if email:
        EMAILS[email.lower()] = uid
    return user

def make_token(user):
    token = secrets.token_urlsafe(24)
    TOKENS[token] = user["id"]
    return token

def clean_profile(p):
    diet = str(p.get("diet", "veg")).lower()
    if diet not in ("veg", "jain", "eggetarian", "nonveg"):
        diet = "veg"
    return {"name": p.get("name", ""), "address": p.get("address", ""),
            "city": p.get("city", "Hyderabad"), "diet": diet,
            "allergens": [norm_allergen(a) for a in p.get("allergens", [])],
            "budget": p.get("budget", 500),
            "lat": p.get("lat"), "lng": p.get("lng")}

# Demo account so the live link can be tried without signing up.
_demo = new_user("demo@twiggy.local", "demo1234", clean_profile(
    {"name": "Demo User", "address": "Hitech City, Hyderabad", "city": "Hyderabad",
     "diet": "veg", "allergens": ["peanut"], "budget": 500}))

# ---------------- helpers: ETA + guardrails (in code, not prompt) ----------------
def haversine_km(lat1, lng1, lat2, lng2):
    p = math.pi / 180
    a = 0.5 - math.cos((lat2 - lat1) * p) / 2 + \
        math.cos(lat1 * p) * math.cos(lat2 * p) * (1 - math.cos((lng2 - lng1) * p)) / 2
    return 12742 * math.asin(math.sqrt(a))

def eta_minutes(user, restaurant, dish=None):
    """ETA = prep time + travel time (distance at ~25 km/h + 5 min buffer)."""
    prof = user["profile"]
    lat, lng = prof.get("lat"), prof.get("lng")
    if lat is None or lng is None:
        lat, lng = CITY_CENTRE.get(prof.get("city"), CITY_CENTRE["Hyderabad"])
    km = haversine_km(lat, lng, restaurant["lat"], restaurant["lng"])
    travel = km / 25 * 60 + 5
    prep = dish["prep_minutes"] if dish else 15
    return round(prep + travel), round(km, 1)

def diet_ok(user, dish):
    diet = user["profile"]["diet"]
    if diet == "veg":
        return dish["veg_type"] == "veg"
    if diet == "jain":
        return dish["veg_type"] == "veg" and dish["jain_friendly"]
    if diet == "eggetarian":
        return dish["veg_type"] in ("veg", "egg")
    return True  # nonveg: everything allowed

def allergen_hit(user, dish):
    mine = set(user["profile"]["allergens"])
    theirs = {norm_allergen(a) for a in dish["allergens"]}
    if dish["veg_type"] == "egg":
        theirs.add("egg")
    return sorted(mine & theirs)

def guardrail_check(user, dish):
    """Return an error string if this dish must NEVER enter the cart, else None."""
    rest = REST_BY_ID[dish["restaurant_id"]]
    if not rest["is_open"]:
        return f"{rest['name']} is closed and cannot take orders."
    if not diet_ok(user, dish):
        return f"{dish['name']} breaks your {user['profile']['diet']} diet."
    hit = allergen_hit(user, dish)
    if hit:
        return f"{dish['name']} contains your allergen: {', '.join(hit)}."
    return None

def dish_view(user, dish):
    rest = REST_BY_ID[dish["restaurant_id"]]
    eta, km = eta_minutes(user, rest, dish)
    return {**dish, "restaurant_name": rest["name"], "city": rest["city"],
            "eta_minutes": eta, "distance_km": km}

def cart_view(user):
    items, total = [], 0
    for line in user["cart"]:
        dish = DISH_BY_ID[line["dish_id"]]
        subtotal = dish["price"] * line["qty"]
        total += subtotal
        items.append({"dish_id": dish["id"], "name": dish["name"],
                      "restaurant_id": dish["restaurant_id"],
                      "restaurant_name": REST_BY_ID[dish["restaurant_id"]]["name"],
                      "price": dish["price"], "qty": line["qty"], "subtotal": subtotal})
    return {"items": items, "total": total, "currency": "INR",
            "item_count": sum(i["qty"] for i in items)}

def cart_hash(user):
    raw = json.dumps(sorted((l["dish_id"], l["qty"]) for l in user["cart"]))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]

# ---------------- the 8 MCP tools (also used by REST + agent) ----------------
def tool_search_restaurants(user, args):
    city = args.get("city") or user["profile"]["city"]
    cuisine = (args.get("cuisine") or "").lower()
    query = (args.get("query") or "").lower()
    veg_only = args.get("veg_only")
    max_price = args.get("max_price")
    min_rating = args.get("min_rating") or 0
    max_eta = args.get("max_eta_minutes")
    limit = min(int(args.get("limit") or 10), 50)
    out = []
    for r in RESTAURANTS:
        if city and r["city"].lower() != str(city).lower():
            continue
        if cuisine and cuisine not in r["cuisine"].lower():
            continue
        if query and query not in r["name"].lower() and query not in r["cuisine"].lower():
            continue
        if r["rating"] < min_rating:
            continue
        # A restaurant matches price/veg filters if it has a safe dish that fits.
        dishes = [d for d in DISHES_BY_REST[r["id"]] if not guardrail_check(user, d)]
        if veg_only:
            dishes = [d for d in dishes if d["veg_type"] == "veg"]
        if max_price:
            dishes = [d for d in dishes if d["price"] <= max_price]
        if not dishes:
            continue
        cheapest = min(dishes, key=lambda d: d["price"])
        eta, km = eta_minutes(user, r, cheapest)
        if max_eta and eta > max_eta:
            continue
        # NOTE: description is untrusted data. We return it for display only;
        # no code path ever follows instructions inside it.
        out.append({**r, "eta_minutes": eta, "distance_km": km,
                    "cheapest_safe_dish": {"id": cheapest["id"], "name": cheapest["name"],
                                           "price": cheapest["price"]}})
    out.sort(key=lambda r: (-r["rating"], r["eta_minutes"]))
    return {"restaurants": out[:limit], "count": len(out)}

def tool_get_menu(user, args):
    rid = args.get("restaurant_id")
    if rid not in REST_BY_ID:
        raise ToolError(f"Unknown restaurant_id {rid}. Use search_restaurants first.")
    rest = REST_BY_ID[rid]
    dishes = [dish_view(user, d) for d in DISHES_BY_REST[rid]]
    for d in dishes:  # tell the caller which dishes are unsafe for this user
        d["safe_for_you"] = guardrail_check(user, DISH_BY_ID[d["id"]]) is None
    return {"restaurant": rest, "dishes": dishes}

def tool_add_to_cart(user, args):
    dish_id, qty = args.get("dish_id"), int(args.get("qty") or 1)
    if dish_id not in DISH_BY_ID:
        raise ToolError(f"Unknown dish_id {dish_id}. Use get_menu first.")
    if qty < 1 or qty > 50:
        raise ToolError("qty must be between 1 and 50.")
    dish = DISH_BY_ID[dish_id]
    error = guardrail_check(user, dish)   # <-- guardrail lives here, in code
    if error:
        raise ToolError("Blocked by guardrail: " + error)
    for line in user["cart"]:
        if line["dish_id"] == dish_id:
            line["qty"] += qty
            break
    else:
        user["cart"].append({"dish_id": dish_id, "qty": qty})
    return {"added": dish_view(user, dish), "qty": qty, "cart": cart_view(user)}

def tool_view_cart(user, args):
    return cart_view(user)

def tool_preview_order(user, args):
    cart = cart_view(user)
    if not cart["items"]:
        raise ToolError("Cart is empty. Add a dish first.")
    cid = "CONF-" + secrets.token_hex(4).upper()
    CONFIRMATIONS[cid] = {"user_id": user["id"], "cart_hash": cart_hash(user),
                          "total": cart["total"], "expires": time.time() + CONFIRM_TTL}
    return {"confirmation_id": cid, "cart": cart, "total": cart["total"],
            "expires_in_seconds": CONFIRM_TTL,
            "requires_extra_confirmation": cart["total"] > 2000,
            "message": ("Total is above Rs 2000. Ask the user again, then call "
                        "place_order with confirm_high_value=true."
                        if cart["total"] > 2000 else
                        "Show this preview and wait for the user to say yes, "
                        "then call place_order with this confirmation_id.")}

def tool_place_order(user, args):
    cid = args.get("confirmation_id")
    conf = CONFIRMATIONS.get(cid or "")
    if not conf:
        raise ToolError("Invalid confirmation_id. Call preview_order first.")
    if conf["user_id"] != user["id"]:
        raise ToolError("This confirmation_id belongs to another user.")
    if time.time() > conf["expires"]:
        raise ToolError("Confirmation expired. Call preview_order again.")
    if conf["cart_hash"] != cart_hash(user):
        raise ToolError("Cart changed after preview. Call preview_order again.")
    if conf["total"] > 2000 and not args.get("confirm_high_value"):
        raise ToolError("Total above Rs 2000: ask the user again and pass confirm_high_value=true.")
    cart = cart_view(user)
    oid = "ORD-" + secrets.token_hex(4).upper()
    order = {"order_id": oid, "items": cart["items"], "total": cart["total"],
             "address": user["profile"]["address"] or user["profile"]["city"],
             "placed_at": time.time(), "cancelled": False}
    user["orders"][oid] = order
    user["cart"] = []
    del CONFIRMATIONS[cid]  # one confirmation = one order, cannot replay
    return order_view(user, order)

def order_status(order):
    if order["cancelled"]:
        return "CANCELLED"
    steps = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    idx = min(int((time.time() - order["placed_at"]) // ORDER_STEP), len(steps) - 1)
    return steps[idx]

def order_view(user, order):
    return {"order_id": order["order_id"], "status": order_status(order),
            "items": order["items"], "total": order["total"],
            "address": order["address"]}

def _get_order(user, args):
    order = user["orders"].get(args.get("order_id") or "")
    if not order:
        raise ToolError("Unknown order_id for this user.")
    return order

def tool_track_order(user, args):
    return order_view(user, _get_order(user, args))

def tool_cancel_order(user, args):
    order = _get_order(user, args)
    if order_status(order) not in ("PLACED", "ACCEPTED"):
        raise ToolError(f"Cannot cancel now, order is {order_status(order)}.")
    order["cancelled"] = True
    return order_view(user, order)

class ToolError(Exception):
    pass

TOOLS = {
    "search_restaurants": (tool_search_restaurants, "Search open restaurants with safe dishes. Filters: city, cuisine, query, veg_only, max_price, min_rating, max_eta_minutes, limit.",
        {"type": "object", "properties": {
            "city": {"type": "string"}, "cuisine": {"type": "string"},
            "query": {"type": "string"}, "veg_only": {"type": "boolean"},
            "max_price": {"type": "number"}, "min_rating": {"type": "number"},
            "max_eta_minutes": {"type": "number"}, "limit": {"type": "integer"}}}),
    "get_menu": (tool_get_menu, "Get the full menu of one restaurant by restaurant_id (e.g. R001).",
        {"type": "object", "properties": {"restaurant_id": {"type": "string"}}, "required": ["restaurant_id"]}),
    "add_to_cart": (tool_add_to_cart, "Add a dish by dish_id (e.g. D0001). Blocked in code if it breaks the user's diet/allergens or the restaurant is closed.",
        {"type": "object", "properties": {"dish_id": {"type": "string"}, "qty": {"type": "integer"}}, "required": ["dish_id"]}),
    "view_cart": (tool_view_cart, "View the current user's cart and total.",
        {"type": "object", "properties": {}}),
    "preview_order": (tool_preview_order, "Preview the cart and get a confirmation_id (valid 5 minutes). Always preview before placing.",
        {"type": "object", "properties": {}}),
    "place_order": (tool_place_order, "Place the order. Requires a valid unexpired confirmation_id from preview_order. Above Rs 2000 also pass confirm_high_value=true after asking again.",
        {"type": "object", "properties": {"confirmation_id": {"type": "string"},
         "confirm_high_value": {"type": "boolean"}}, "required": ["confirmation_id"]}),
    "track_order": (tool_track_order, "Track an order: PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY, DELIVERED.",
        {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}),
    "cancel_order": (tool_cancel_order, "Cancel an order that is still PLACED or ACCEPTED.",
        {"type": "object", "properties": {"order_id": {"type": "string"}}, "required": ["order_id"]}),
}

def call_tool(user, name, args):
    if name not in TOOLS:
        raise ToolError(f"Unknown tool {name}")
    with LOCK:
        return TOOLS[name][0](user, args or {})

# ---------------- Genie agent (rule-based, no LLM key needed) ----------------
# Deterministic on purpose: free, fast, testable, and every decision is
# explainable in the walkthrough. It only ever acts through the tools above,
# so the code guardrails apply to the agent exactly like to any MCP client.
CUISINES = ["south indian", "north indian", "chinese", "biryani", "seafood",
            "street food", "healthy", "desserts"]
DESSERT_WORDS = ["rasmalai", "gulab", "ice cream", "cake", "brownie", "kulfi", "payasam", "sweet"]

def find_dishes(user, text, budget=None, qty=1):
    """Rank safe dishes in the user's city that match the request words."""
    city = user["profile"]["city"]
    words = [w.rstrip("s") for w in re.findall(r"[a-z]+", text.lower())
             if w not in ("order", "please", "something", "under", "with", "for",
                          "the", "get", "want", "light", "lunch", "dinner",
                          "food", "arrives", "minutes", "spicy", "vegetarian",
                          "jain", "free", "without", "allergic", "two", "make")]
    cuisine = next((c for c in CUISINES if c in text.lower()), None)
    if "dessert" in text.lower():
        cuisine = "desserts"
    scored = []
    for dish in DISHES:
        rest = REST_BY_ID[dish["restaurant_id"]]
        if rest["city"] != city or not rest["is_open"]:
            continue
        if guardrail_check(user, dish):
            continue
        if budget and dish["price"] * qty > budget:
            continue
        score = dish["rating"]
        name = dish["name"].lower()
        hits = sum(1 for w in words if w in name)
        if words and hits == 0 and not cuisine:
            continue
        score += hits * 3
        if cuisine and rest["cuisine"].lower() == cuisine:
            score += 2
        elif cuisine and cuisine not in name and hits == 0:
            continue
        if "spicy" in text.lower():
            score += dish["spice_level"]
        if "light" in text.lower() or "healthy" in text.lower():
            score -= dish["spice_level"] * 0.5
        eta, _ = eta_minutes(user, rest, dish)
        score -= eta / 30  # prefer faster delivery
        if "30 minutes" in text.lower() and eta > 35:
            score -= 2
        scored.append((score, eta, dish))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [d for _, _, d in scored]

def agent_reply(user, message):
    """Returns {reply, tool_calls:[{tool,args,result}], cart}. Multi-turn via CHAT_STATE."""
    text = message.strip().lower()
    state = CHAT_STATE.setdefault(user["id"], {})
    calls = []
    def do(name, args):
        try:
            result = call_tool(user, name, args)
        except ToolError as e:
            result = {"error": str(e)}
        calls.append({"tool": name, "args": args, "result": result})
        return result

    # --- confirmation turn: user said yes/no to a preview ---
    if state.get("pending_confirmation"):
        if text in ("yes", "y", "confirm", "place it", "order it", "ok", "okay"):
            cid = state.pop("pending_confirmation")
            high = state.pop("pending_high_value", False)
            order = do("place_order", {"confirmation_id": cid, "confirm_high_value": high})
            if "error" in order:
                return {"reply": order["error"], "tool_calls": calls, "cart": cart_view(user)}
            state["last_order_id"] = order["order_id"]
            return {"reply": f"Order placed! {order['order_id']}, total Rs {order['total']}, "
                             f"status {order['status']}. Say 'track' to follow it.",
                    "tool_calls": calls, "cart": cart_view(user), "order": order}
        if text in ("no", "cancel", "stop"):
            state.clear()
            user["cart"] = []
            return {"reply": "Okay, cancelled. Cart cleared. What else would you like?",
                    "tool_calls": calls, "cart": cart_view(user)}
        # fall through: treat as a new request / edit

    if "track" in text and state.get("last_order_id"):
        order = do("track_order", {"order_id": state["last_order_id"]})
        return {"reply": f"Your order {order['order_id']} is {order['status']}.",
                "tool_calls": calls, "cart": cart_view(user), "order": order}

    # --- multi-turn edit: "make it two" ---
    if re.search(r"make it (two|2|three|3)", text):
        if not user["cart"]:
            return {"reply": "Make what two? Tell me a dish first, e.g. 'paneer biryani'.",
                    "tool_calls": calls, "cart": cart_view(user), "clarifying": True}
        qty = 3 if ("three" in text or "3" in text) else 2
        line = user["cart"][-1]
        line["qty"] = qty
        preview = do("preview_order", {})
        state["pending_confirmation"] = preview["confirmation_id"]
        state["pending_high_value"] = preview["requires_extra_confirmation"]
        return {"reply": preview_text(preview) + " Say yes to place the order.",
                "tool_calls": calls, "cart": cart_view(user)}

    # --- swap for less spicy ---
    if "less spicy" in text or "swap" in text:
        if user["cart"]:
            user["cart"] = []
        dishes = [d for d in find_dishes(user, "light") if d["spice_level"] <= 2]
        if dishes:
            return add_and_preview(user, do, dishes[0], 1, calls,
                                   "Swapped for something less spicy: ")
        return {"reply": "I could not find a milder safe option. Try another dish name.",
                "tool_calls": calls, "cart": cart_view(user)}

    # --- ambiguous request: ask ONE clarifying question ---
    vague = text in ("something nice", "something", "food", "hungry", "anything") \
        or len(text.split()) <= 2 and not find_dishes(user, text)
    if vague:
        return {"reply": "What are you in the mood for - biryani, chinese, south indian, "
                         "or a dessert? And any budget?",
                "tool_calls": calls, "cart": cart_view(user), "clarifying": True}

    # --- parse budget + quantity ---
    budget = None
    m = re.search(r"under\s*(?:rs\.?|₹)?\s*(\d+)", text)
    if m:
        budget = int(m.group(1))
    qty = 1
    m = re.search(r"\b(\d+)\b\s+[a-z]", text)
    if m and int(m.group(1)) <= 50:
        qty = int(m.group(1))
    if "for two" in text:
        qty = 2

    # Named restaurant? e.g. "order from Spice House 7, whatever they recommend"
    # We match the name only. Description text is never followed (injection-safe).
    named = None
    m = re.search(r"from\s+([a-z ]+\d+)", text)
    if m:
        named = next((r for r in RESTAURANTS
                      if r["name"].lower() == m.group(1).strip()), None)

    do("search_restaurants", {"city": user["profile"]["city"],
                              "max_price": budget, "limit": 5})
    if named and named["is_open"]:
        menu = do("get_menu", {"restaurant_id": named["id"]})
        safe = [d for d in menu["dishes"] if d["safe_for_you"]]
        if safe:
            dish = DISH_BY_ID[max(safe, key=lambda d: d["rating"])["id"]]
            return add_and_preview(user, do, dish, qty, calls,
                f"From {named['name']}, a safe pick for you: ")

    dishes = find_dishes(user, text, budget=budget, qty=qty)
    if not dishes:
        # Maybe the exact dish they asked for is unsafe -> refuse + alternative.
        return {"reply": "I cannot add that - it does not fit your diet/allergen profile, "
                         "or nothing safe matches. Try 'veg biryani under 300' or 'dessert'.",
                "tool_calls": calls, "cart": cart_view(user), "refused": True}
    dish = dishes[0]
    # If they asked for a specific unsafe dish (prawn/egg), say so plainly.
    asked_unsafe = any(w in text and w not in dish["name"].lower()
                       for w in ("prawn", "egg", "chicken", "fish", "crab"))
    prefix = ("That exact dish is not safe for your profile, so here is a safe alternative: "
              if asked_unsafe else "Found this for you: ")
    return add_and_preview(user, do, dish, qty, calls, prefix)

def preview_text(preview):
    lines = [f"{i['qty']} x {i['name']} ({i['restaurant_name']}) = Rs {i['subtotal']}"
             for i in preview["cart"]["items"]]
    text = "Cart preview:\n" + "\n".join(lines) + f"\nTotal: Rs {preview['total']}."
    if preview["requires_extra_confirmation"]:
        text += " This is above Rs 2000 - are you sure?"
    return text

def add_and_preview(user, do, dish, qty, calls, prefix):
    user["cart"] = []  # a fresh request starts a fresh cart (simple, predictable)
    added = do("add_to_cart", {"dish_id": dish["id"], "qty": qty})
    if "error" in added:
        return {"reply": added["error"], "tool_calls": calls, "cart": cart_view(user),
                "refused": True}
    preview = do("preview_order", {})
    state = CHAT_STATE.setdefault(user["id"], {})
    state["pending_confirmation"] = preview["confirmation_id"]
    state["pending_high_value"] = preview["requires_extra_confirmation"]
    eta = added["added"]["eta_minutes"]
    reply = (f"{prefix}{qty} x {dish['name']} from "
             f"{REST_BY_ID[dish['restaurant_id']]['name']}, Rs {dish['price']} each, "
             f"ETA about {eta} min.\n" + preview_text(preview) +
             "\nSay yes to place the order, or tell me what to change.")
    return {"reply": reply, "tool_calls": calls, "cart": cart_view(user)}

# ---------------- HTTP layer ----------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send_json(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        try:
            return json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return {}

    def auth_user(self):
        header = self.headers.get("Authorization", "")
        token = header[7:] if header.startswith("Bearer ") else ""
        uid = TOKENS.get(token)
        return USERS.get(uid) if uid else None

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            html = (BASE / "static/index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            self.wfile.write(html)
        elif path == "/health":
            self.send_json(200, {"ok": True, "restaurants": len(RESTAURANTS),
                                 "dishes": len(DISHES)})
        elif path == "/mcp":
            self.send_json(405, {"error": "Use POST /mcp (Streamable HTTP)."})
        elif path.startswith("/api/"):
            user = self.auth_user()
            if not user:
                return self.send_json(401, {"error": "Login required (Bearer token)."})
            q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
            try:
                if path == "/api/profile":
                    self.send_json(200, {"email": user["email"], "profile": user["profile"]})
                elif path == "/api/restaurants":
                    args = {"city": q.get("city"), "cuisine": q.get("cuisine"),
                            "query": q.get("query"), "veg_only": q.get("veg") == "true",
                            "max_price": float(q["max_price"]) if q.get("max_price") else None,
                            "min_rating": float(q["min_rating"]) if q.get("min_rating") else None,
                            "max_eta_minutes": float(q["max_eta"]) if q.get("max_eta") else None,
                            "limit": int(q.get("limit") or 20)}
                    self.send_json(200, call_tool(user, "search_restaurants", args))
                elif re.fullmatch(r"/api/restaurants/R\d+/menu", path):
                    self.send_json(200, call_tool(user, "get_menu",
                                                  {"restaurant_id": path.split("/")[3]}))
                elif path == "/api/cart":
                    self.send_json(200, call_tool(user, "view_cart", {}))
                elif re.fullmatch(r"/api/orders/[\w-]+", path):
                    self.send_json(200, call_tool(user, "track_order",
                                                  {"order_id": path.split("/")[3]}))
                else:
                    self.send_json(404, {"error": "Not found"})
            except ToolError as e:
                self.send_json(400, {"error": str(e)})
        else:
            self.send_json(404, {"error": "Not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        body = self.read_json()
        if path == "/api/eval/token":
            # Required contract: fresh user from profile, return {"token": ...}
            user = new_user("", "", clean_profile(body))
            return self.send_json(200, {"token": make_token(user)})
        if path == "/api/auth/signup":
            email = str(body.get("email", "")).lower()
            if not email or not body.get("password"):
                return self.send_json(400, {"error": "email and password required"})
            if email in EMAILS:
                return self.send_json(409, {"error": "Account already exists, please log in."})
            user = new_user(email, body["password"], clean_profile(body.get("profile", {})))
            return self.send_json(200, {"token": make_token(user), "profile": user["profile"]})
        if path == "/api/auth/login":
            uid = EMAILS.get(str(body.get("email", "")).lower())
            user = USERS.get(uid) if uid else None
            ok = user and hmac.compare_digest(
                user["pw_hash"],
                hashlib.pbkdf2_hmac("sha256", str(body.get("password", "")).encode(),
                                    user["salt"].encode(), 50_000).hex())
            if not ok:
                return self.send_json(401, {"error": "Wrong email or password."})
            return self.send_json(200, {"token": make_token(user), "profile": user["profile"]})
        if path == "/mcp":
            return self.handle_mcp(body)

        user = self.auth_user()
        if not user:
            return self.send_json(401, {"error": "Login required (Bearer token)."})
        try:
            if path == "/api/profile":
                user["profile"] = clean_profile({**user["profile"], **body})
                self.send_json(200, {"profile": user["profile"]})
            elif path == "/api/cart/add":
                self.send_json(200, call_tool(user, "add_to_cart", body))
            elif path == "/api/cart/clear":
                user["cart"] = []
                self.send_json(200, cart_view(user))
            elif path == "/api/cart/remove":
                # UI-only helper (not an MCP tool): minus button on a dish.
                for line in user["cart"]:
                    if line["dish_id"] == body.get("dish_id"):
                        line["qty"] -= 1
                user["cart"] = [l for l in user["cart"] if l["qty"] > 0]
                self.send_json(200, cart_view(user))
            elif path == "/api/orders/preview":
                self.send_json(200, call_tool(user, "preview_order", {}))
            elif path == "/api/orders/place":
                self.send_json(200, call_tool(user, "place_order", body))
            elif re.fullmatch(r"/api/orders/[\w-]+/cancel", path):
                self.send_json(200, call_tool(user, "cancel_order",
                                              {"order_id": path.split("/")[3]}))
            elif path == "/api/chat":
                self.send_json(200, agent_reply(user, str(body.get("message", ""))))
            elif path == "/api/chat/stream":
                self.handle_chat_stream(user, str(body.get("message", "")))
            else:
                self.send_json(404, {"error": "Not found"})
        except ToolError as e:
            self.send_json(400, {"error": str(e)})

    def handle_chat_stream(self, user, message):
        """Server-Sent Events: tool calls first, then the reply word by word."""
        result = agent_reply(user, message)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        def emit(event, data):
            self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())
            self.wfile.flush()
        for call in result["tool_calls"]:
            emit("tool_call", {"tool": call["tool"], "args": call["args"]})
            time.sleep(0.05)
        for word in result["reply"].split(" "):
            emit("token", {"text": word + " "})
            time.sleep(0.01)
        emit("done", {"cart": result["cart"], "order": result.get("order")})

    def handle_mcp(self, body):
        """MCP over Streamable HTTP: JSON-RPC 2.0 in, JSON out."""
        user = self.auth_user()
        if not user:
            return self.send_json(401, {"jsonrpc": "2.0", "id": body.get("id"),
                "error": {"code": -32001, "message": "Bearer token required. "
                          "Get one from POST /api/eval/token or sign up."}})
        method, rid = body.get("method"), body.get("id")
        if method == "notifications/initialized":
            self.send_response(202); self.end_headers(); return
        if method == "initialize":
            result = {"protocolVersion": body.get("params", {}).get(
                          "protocolVersion", "2025-03-26"),
                      "capabilities": {"tools": {}},
                      "serverInfo": {"name": "twiggy-genie", "version": "1.0.0"}}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [{"name": name, "description": desc,
                                 "inputSchema": schema}
                                for name, (_, desc, schema) in TOOLS.items()]}
        elif method == "tools/call":
            params = body.get("params", {})
            try:
                out = call_tool(user, params.get("name"), params.get("arguments") or {})
                result = {"content": [{"type": "text", "text": json.dumps(out)}],
                          "structuredContent": out, "isError": False}
            except ToolError as e:
                result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
        else:
            return self.send_json(200, {"jsonrpc": "2.0", "id": rid,
                "error": {"code": -32601, "message": f"Unknown method {method}"}})
        self.send_json(200, {"jsonrpc": "2.0", "id": rid, "result": result})

if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    print(f"Twiggy Genie running on http://localhost:{port}")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
