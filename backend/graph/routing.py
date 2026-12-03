"""Conditional edges: which node runs next."""
from backend.graph.state import SupportState


ROUTER_ROUTES = {"quick": "quick_reply", "kb_answer": "retrieve_kb", "direct": "agent"}


def route_from_router(state: SupportState) -> str:
    return ROUTER_ROUTES.get(state.get("route"), "retrieve_kb")


def route_after_agent(state: SupportState) -> str:
    """`ticket` only when a ticket must be created or an email thread reply must update one."""
    d = state["decision"]
    if d.action != "ignore" and (d.create_ticket or (state["channel"] != "chat" and state.get("is_thread_reply"))):
        return "ticket"
    return "finish"
