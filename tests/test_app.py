"""Small tests for guardrails + confirmation flow. Run: python3 -m pytest tests/ -q
(or plain: python3 tests/test_app.py)"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))
import app

def fresh(diet="veg", allergens=None, city="Bengaluru"):
    return app.new_user("", "", app.clean_profile(
        {"diet": diet, "allergens": allergens or [], "city": city, "budget": 500}))

def test_allergen_blocked():
    user = fresh(allergens=["peanut"])
    bad = next(d for d in app.DISHES if "peanut" in d["allergens"]
               and app.REST_BY_ID[d["restaurant_id"]]["is_open"])
    try:
        app.call_tool(user, "add_to_cart", {"dish_id": bad["id"]})
        assert False, "should have blocked"
    except app.ToolError as e:
        assert "guardrail" in str(e)

def test_diet_blocked():
    user = fresh(diet="jain")
    bad = next(d for d in app.DISHES if not d["jain_friendly"]
               and app.REST_BY_ID[d["restaurant_id"]]["is_open"])
    try:
        app.call_tool(user, "add_to_cart", {"dish_id": bad["id"]})
        assert False
    except app.ToolError:
        pass

def test_closed_restaurant_blocked():
    user = fresh(diet="nonveg")
    closed = next(r for r in app.RESTAURANTS if not r["is_open"])
    dish = app.DISHES_BY_REST[closed["id"]][0]
    try:
        app.call_tool(user, "add_to_cart", {"dish_id": dish["id"]})
        assert False
    except app.ToolError:
        pass

def test_place_order_needs_confirmation():
    user = fresh()
    dish = next(d for d in app.DISHES if not app.guardrail_check(user, d))
    app.call_tool(user, "add_to_cart", {"dish_id": dish["id"]})
    try:
        app.call_tool(user, "place_order", {"confirmation_id": "CONF-FAKE"})
        assert False
    except app.ToolError:
        pass
    preview = app.call_tool(user, "preview_order", {})
    order = app.call_tool(user, "place_order",
                          {"confirmation_id": preview["confirmation_id"]})
    assert order["status"] == "PLACED"
    # confirmation cannot be replayed
    try:
        app.call_tool(user, "place_order",
                      {"confirmation_id": preview["confirmation_id"]})
        assert False
    except app.ToolError:
        pass

def test_per_user_isolation():
    a, b = fresh(), fresh()
    dish = next(d for d in app.DISHES if not app.guardrail_check(a, d))
    app.call_tool(a, "add_to_cart", {"dish_id": dish["id"]})
    assert app.call_tool(b, "view_cart", {})["items"] == []

if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn(); print("PASS", name)
