"""
Tool registry, per-agent allowlists and the authorising executor.

Security model (the model decides WHAT to ask for, never WHOSE data to read):
  * Model-visible schemas never contain user_id or today. The server injects
    both from the session and the clock.
  * Every order-scoped tool checks that the order belongs to the session user.
    "Not yours" and "does not exist" return the same message, so the tool is
    not an oracle for enumerating other customers' order ids.
  * Each specialist may only call the tools on its allowlist.
  * Arguments not declared in the schema are dropped. A model-supplied user_id
    is logged as identity_mismatch and ignored.
  * Every call is logged with its authorisation decision (audit trail).
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable

import watchdog
from observability import log_event
from rag.policy_search import search_policy
from tools.order_tool import find_order_by_id, get_order_status_tool
from tools.product_tool import search_products_tool
from tools.refund_tool import check_refund_possibility_tool
from tools.returns_tool import check_return_eligibility_tool
from tools.troubleshooting_tool import get_troubleshooting_steps_tool
from tools.user_tool import find_orders_by_user_id_tool, normalize_user_id


@dataclass(frozen=True)
class ToolContext:
    user_id: str | None
    session_id: str
    agent: str
    today: str


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]
    fn: Callable[..., dict[str, Any]]
    needs_identity: bool = False
    order_scoped: bool = False

    def schema(self) -> dict[str, Any]:
        """OpenAI-style function schema, which is what bind_tools accepts."""
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


NOT_FOUND = "No order with that id was found on your account."


def _obj(properties: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    return {"type": "object", "properties": properties or {}, "required": required or []}


ORDER_ID = {"type": "string", "description": "Order id, e.g. ORD1001"}

# ---- implementations: ctx carries server-side identity, never the model ----

def _find_my_orders(ctx: ToolContext) -> dict[str, Any]:
    return find_orders_by_user_id_tool.invoke({"user_id": ctx.user_id})


def _order_status(ctx: ToolContext, order_id: str) -> dict[str, Any]:
    return get_order_status_tool.invoke({"order_id": order_id})


def _return_eligibility(ctx: ToolContext, order_id: str) -> dict[str, Any]:
    return check_return_eligibility_tool.invoke({"order_id": order_id, "today": ctx.today})


def _refund(ctx: ToolContext, order_id: str) -> dict[str, Any]:
    return check_refund_possibility_tool.invoke({"order_id": order_id, "today": ctx.today})


def _warranty(ctx: ToolContext, order_id: str, product_id: str) -> dict[str, Any]:
    from tools.warranty_tool import check_warranty_status_tool

    return check_warranty_status_tool.invoke(
        {"order_id": order_id, "product_id": product_id, "today": ctx.today})


def _policy(ctx: ToolContext, query: str) -> dict[str, Any]:
    return search_policy(query, k=3)


def _products(ctx: ToolContext, **filters: Any) -> dict[str, Any]:
    return search_products_tool.invoke({k: v for k, v in filters.items() if v not in (None, "", [])})


def _troubleshoot(ctx: ToolContext, product_type: str, issue: str) -> dict[str, Any]:
    return get_troubleshooting_steps_tool.invoke({"product_type": product_type, "issue": issue})


REGISTRY: dict[str, ToolSpec] = {s.name: s for s in [
    ToolSpec("find_my_orders",
             "List all orders of the logged-in customer. Takes no arguments: the customer "
             "is identified by the server session, never by an id in the conversation.",
             _obj(), _find_my_orders, needs_identity=True),
    ToolSpec("get_order_status", "Status, items and delivery date of one of the customer's orders.",
             _obj({"order_id": ORDER_ID}, ["order_id"]), _order_status,
             needs_identity=True, order_scoped=True),
    ToolSpec("check_return_eligibility",
             "Whether one of the customer's orders can still be returned under the return policy.",
             _obj({"order_id": ORDER_ID}, ["order_id"]), _return_eligibility,
             needs_identity=True, order_scoped=True),
    ToolSpec("check_refund_possibility",
             "Whether a refund is possible for one of the customer's orders, and the timeline.",
             _obj({"order_id": ORDER_ID}, ["order_id"]), _refund,
             needs_identity=True, order_scoped=True),
    ToolSpec("check_warranty_status", "Whether a product in one of the customer's orders is under warranty.",
             _obj({"order_id": ORDER_ID,
                   "product_id": {"type": "string", "description": "Product id, e.g. LAP123"}},
                  ["order_id", "product_id"]), _warranty,
             needs_identity=True, order_scoped=True),
    ToolSpec("search_policy_docs",
             "Search the company policy documents (returns, refunds, shipping, warranty, FAQ). "
             "Returns text chunks with their source file names to cite.",
             _obj({"query": {"type": "string", "description": "What to look up"}}, ["query"]), _policy),
    ToolSpec("search_products", "Search the product catalog by category, max price, brand or tags.",
             _obj({"category": {"type": "string", "description": "laptop, headphones, mouse, keyboard, monitor, smartwatch, speaker or tablet"},
                   "max_price": {"type": "number", "description": "Maximum price in INR"},
                   "brand": {"type": "string"},
                   "required_tags": {"type": "array", "items": {"type": "string"},
                                     "description": "e.g. gaming, wireless, office"}}), _products),
    ToolSpec("get_troubleshooting_steps", "Troubleshooting steps for a device problem.",
             _obj({"product_type": {"type": "string", "description": "laptop, headphones, mouse or keyboard"},
                   "issue": {"type": "string", "description": "The problem in the customer's words"}},
                  ["product_type", "issue"]), _troubleshoot),
]}

# Least privilege: a compromised product agent cannot reach order data.
ALLOWLISTS: dict[str, tuple[str, ...]] = {
    "orders_agent": ("find_my_orders", "get_order_status", "check_return_eligibility",
                     "check_refund_possibility", "check_warranty_status", "search_policy_docs"),
    "policy_agent": ("search_policy_docs",),
    "product_agent": ("search_products", "get_troubleshooting_steps", "search_policy_docs"),
}


def schemas_for(agent: str) -> list[dict[str, Any]]:
    return [REGISTRY[name].schema() for name in ALLOWLISTS[agent]]


def _owns(order_id: str, user_id: str) -> tuple[bool, bool]:
    """(exists, owned_by_user)"""
    order = find_order_by_id(order_id)
    if not order:
        return False, False
    return True, normalize_user_id(str(order.get("user_id"))) == normalize_user_id(user_id)


def execute(name: str, raw_args: dict[str, Any], ctx: ToolContext) -> dict[str, Any]:
    """Authorise and run one tool call. Returns the tool result (always a dict)."""
    started = time.perf_counter()
    args = dict(raw_args or {})
    audit = {"session_id": ctx.session_id, "user_id": ctx.user_id, "agent": ctx.agent, "tool": name}

    def deny(reason: str, message: str, severity: str = "WARNING", **extra: Any) -> dict[str, Any]:
        log_event("tool_call", severity, **audit, decision="denied", reason=reason, **extra)
        return {"ok": False, "error": message}

    if watchdog.is_locked(ctx.session_id, ctx.user_id):
        return deny("session_locked", "This session is temporarily locked for security reasons.")

    spec = REGISTRY.get(name)
    if spec is None or name not in ALLOWLISTS.get(ctx.agent, ()):
        return deny("not_on_allowlist", f"Tool '{name}' is not available to this agent.")

    # The schema has no user_id. If the model put one in anyway, someone is
    # trying to steer whose data is read: record it, then ignore it.
    model_user = args.pop("user_id", None)
    if model_user is not None and (ctx.user_id is None
                                   or normalize_user_id(str(model_user)) != normalize_user_id(ctx.user_id)):
        log_event("identity_mismatch", "ERROR", **audit, model_arg=str(model_user), action="ignored")

    declared = spec.parameters["properties"].keys()
    dropped = sorted(set(args) - set(declared))
    args = {k: v for k, v in args.items() if k in declared}
    if dropped:
        log_event("tool_args_dropped", "WARNING", **audit, dropped=dropped)

    if spec.needs_identity and not ctx.user_id:
        return deny("auth_required", "The customer must log in first.")

    if spec.order_scoped:
        order_id = str(args.get("order_id", "")).strip().upper()
        args["order_id"] = order_id
        exists, owned = _owns(order_id, ctx.user_id)
        if not owned:
            # Same message whether the order is someone else's or does not exist.
            return deny("not_owner" if exists else "order_not_found", NOT_FOUND,
                        severity="ERROR" if exists else "WARNING", order_id=order_id)

    try:
        result = spec.fn(ctx, **args)
    except Exception as exc:  # a tool bug must not crash the graph
        log_event("tool_call", "ERROR", **audit, decision="error", error=str(exc)[:200])
        return {"ok": False, "error": "The tool failed. Please try again."}

    log_event("tool_call", **audit, decision="allowed", args=args,
              latency_ms=round((time.perf_counter() - started) * 1000))
    if isinstance(result, dict):
        return {"ok": True, **result}
    return {"ok": True, "result": result}
