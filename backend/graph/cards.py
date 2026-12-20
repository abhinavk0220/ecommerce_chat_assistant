"""
Structured UI cards built from a turn's tool results.

Only successful (already authorised) tool results are used, so a card can never
show data the ownership checks refused. Order cards re-read the order to add
product names and prices; the order is the caller's by construction.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

from tools.order_tool import find_order_by_id
from tools.product_tool import load_products


@lru_cache(maxsize=1)
def _catalog() -> dict[str, dict[str, Any]]:
    return {p["product_id"]: p for p in load_products()}


def _order_card(order_id: str) -> dict[str, Any] | None:
    order = find_order_by_id(order_id)
    if not order:
        return None
    items = []
    for item in order.get("items", []):
        product = _catalog().get(item.get("product_id"), {})
        items.append({"product_id": item.get("product_id"), "name": product.get("name", item.get("product_id")),
                      "category": product.get("category"), "price": product.get("price"),
                      "quantity": item.get("quantity", 1)})
    return {"order_id": order["order_id"], "status": order.get("status"), "order_date": order.get("order_date"),
            "delivery_date": order.get("delivery_date"), "items": items,
            "total": sum((i["price"] or 0) * (i["quantity"] or 1) for i in items)}


def _product_card(p: dict[str, Any]) -> dict[str, Any]:
    keys = ("product_id", "name", "category", "brand", "price", "rating", "tags", "specs")
    return {k: p.get(k) for k in keys}


def build_cards(tool_results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    cards: dict[tuple, dict[str, Any]] = {}   # keyed to drop duplicates, latest wins

    for r in tool_results:
        if not r.get("ok"):
            continue
        tool, res = r["tool"], r["result"]

        if tool == "find_my_orders":
            orders = [c for c in (_order_card(o["order_id"]) for o in res.get("orders", [])) if c]
            if orders:
                cards[("orders",)] = {"type": "orders", "orders": orders}
        elif tool == "get_order_status" and res.get("found"):
            card = _order_card(res["order_id"])
            if card:
                cards[("order", card["order_id"])] = {"type": "orders", "orders": [card]}
        elif tool == "check_return_eligibility" and res.get("found"):
            cards[("return", res["order_id"])] = {
                "type": "verdict", "kind": "Return", "order_id": res["order_id"], "positive": bool(res.get("eligible")),
                "headline": "Eligible for return" if res.get("eligible") else "Not eligible for return",
                "detail": res.get("reason", "")}
        elif tool == "check_refund_possibility" and res.get("found"):
            cards[("refund", res["order_id"])] = {
                "type": "verdict", "kind": "Refund", "order_id": res["order_id"], "positive": bool(res.get("refundable")),
                "headline": "Refund possible" if res.get("refundable") else "Refund not possible",
                "detail": res.get("expected_refund_timeline") or res.get("reason", "")}
        elif tool == "check_warranty_status" and res.get("found_order") and res.get("found_product"):
            cards[("warranty", res["order_id"], res["product_id"])] = {
                "type": "verdict", "kind": "Warranty", "order_id": res["order_id"],
                "positive": bool(res.get("in_warranty")),
                "headline": (f"Under warranty until {res.get('warranty_end_date')}" if res.get("in_warranty")
                             else f"Warranty ended {res.get('warranty_end_date')}"),
                "detail": res.get("reason", "")}
        elif tool == "search_products":
            products = [_product_card(_catalog().get(p.get("product_id"), p)) for p in res.get("products", [])][:6]
            if products:
                cards[("products",)] = {"type": "products", "products": products, "count": res.get("count")}
        elif tool == "search_policy_docs":
            sources = cards.get(("sources",), {"type": "sources", "sources": []})["sources"]
            seen = {s["source"] for s in sources}
            for chunk in res.get("chunks", []):
                if chunk["source"] not in seen:
                    seen.add(chunk["source"])
                    sources.append({"source": chunk["source"], "preview": chunk["text"][:220],
                                    "cached": bool(res.get("cached"))})
            cards[("sources",)] = {"type": "sources", "sources": sources}
        elif tool == "get_troubleshooting_steps":
            steps = res.get("steps") or []
            if steps:
                cards[("steps",)] = {"type": "steps", "title": (res.get("message") or "Troubleshooting steps").split("\n")[0].rstrip(":"),
                                     "steps": steps}

    order = {"verdict": 0, "orders": 1, "products": 2, "steps": 3, "sources": 4}
    return sorted(cards.values(), key=lambda c: order.get(c["type"], 9))
