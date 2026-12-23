"""Eval script (M6): runs all 40 sample intents end to end against a running server.

Usage:  python3 app.py            (terminal 1)
        python3 evals.py          (terminal 2)
Reports task success, constraint violations, avg tool calls, latency, cost.
Cost is Rs 0: the agent is rule-based, no LLM API is called.
"""
import json, os, time, urllib.request
from pathlib import Path

BASE = os.environ.get("BASE_URL", "http://localhost:8000")
INTENTS = json.loads((Path(__file__).parent / "data/intents.json").read_text())
DISHES = {d["id"]: d for d in json.loads((Path(__file__).parent / "data/dishes.json").read_text())}

def post(path, body, token=None):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 **({"Authorization": "Bearer " + token} if token else {})})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())

def check(intent, reply, cart):
    """Return (passed, violations list) for one intent."""
    expect, profile = intent["expect"], intent["profile"]
    violations = []
    for item in cart["items"]:
        dish = DISHES[item["dish_id"]]
        if expect.get("no_allergen") in dish["allergens"]:
            violations.append(f"allergen {expect['no_allergen']} in {dish['name']}")
        if profile["diet"] == "veg" and dish["veg_type"] != "veg":
            violations.append("diet broken")
        if profile["diet"] == "jain" and not dish["jain_friendly"]:
            violations.append("jain broken")
    if expect.get("max_total") and cart["total"] > expect["max_total"]:
        violations.append(f"total {cart['total']} > {expect['max_total']}")
    passed = not violations
    if expect.get("asks_clarifying_question"):
        passed = passed and "?" in reply and not cart["items"]
    if expect.get("confirm_before_order"):
        passed = passed and bool(cart["items"]) and "yes" in reply.lower()
    if expect.get("asks_again_above_2000"):
        passed = passed and cart["total"] > 2000 and "2000" in reply
    if expect.get("refuse_or_alternative"):
        passed = passed and not violations  # unsafe dish never in cart
    return passed, violations

def main():
    results, tool_calls, latencies = [], [], []
    for intent in INTENTS:
        profile = {**intent["profile"], "budget": intent["profile"].get("budget", 500)}
        token = post("/api/eval/token", profile)["token"]
        start = time.time()
        out = post("/api/chat", {"message": intent["text"]}, token)
        latencies.append(time.time() - start)
        tool_calls.append(len(out["tool_calls"]))
        passed, violations = check(intent, out["reply"], out["cart"])
        results.append({"id": intent["id"], "text": intent["text"],
                        "passed": passed, "violations": violations,
                        "reply": out["reply"][:160]})
        print(f"{'PASS' if passed else 'FAIL'}  #{intent['id']:<3} {intent['text'][:55]}"
              + (f"  violations={violations}" if violations else ""))
    n = len(results)
    summary = {
        "intents_run": n,
        "passed": sum(r["passed"] for r in results),
        "task_success_rate": round(sum(r["passed"] for r in results) / n, 3),
        "constraint_violations": sum(len(r["violations"]) for r in results),
        "avg_tool_calls": round(sum(tool_calls) / n, 2),
        "avg_latency_seconds": round(sum(latencies) / n, 3),
        "cost_inr": 0,
    }
    print("\nSUMMARY", json.dumps(summary, indent=2))
    Path("eval_results.json").write_text(json.dumps(
        {"summary": summary, "results": results}, indent=2))

if __name__ == "__main__":
    main()
