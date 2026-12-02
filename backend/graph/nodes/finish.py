"""finish node: builds the customer reply, saves it and simulates the outgoing email."""
from backend.engine.helpers import save_reply
from backend.engine.language import tr
from backend.graph.state import SupportState


def _build_reply(state: SupportState) -> str:
    """Customer-facing reply according to the action (escalations / complaints never get an answer)."""
    d, result, lang, channel = state["decision"], state["result"], state["lang"], state["channel"]
    bot_reply = (d.customer_reply or "").strip()
    if d.action == "escalate":
        bot_reply = (tr("escalated_complaint", lang) if d.category == "Complaint"
                     else tr("escalated", lang, team=d.team))
    elif d.action == "ignore":
        bot_reply = "*(Ignored: spam / out-of-office / no reply needed)*"
    elif not bot_reply and d.create_ticket:
        bot_reply = tr("ticket_ack", lang, id=result["ticket_id"], team=d.team)
    elif not bot_reply:
        bot_reply = tr("need_details", lang)

    # (email/form get the ticket line below, which already names the team)
    if d.action == "auto_reply" and result.get("ticket_id") and channel == "chat":
        bot_reply += "\n\n" + tr("informed_team", lang, team=d.team, id=result["ticket_id"])

    if channel == "chat" and result.get("ticket_id"):
        bot_reply += "\n\n" + tr("badge_created", lang, id=result["ticket_id"], team=d.team, priority=d.priority)
    elif channel in ("email", "form") and result.get("ticket_id") and not bot_reply.startswith("*("):
        bot_reply += "\n\n" + tr("email_ticket_ref", lang, id=result["ticket_id"], team=d.team)
    return bot_reply


def finish(state: SupportState) -> dict:
    """Build the reply (unless quick_reply / a ticket merge already wrote it), save it, simulate the email."""
    reply = state.get("reply")
    if reply is None:
        reply = _build_reply(state)
    result = dict(state["result"])
    result["route"] = state.get("route")
    result["route_reason"] = state.get("route_reason")
    result["graph_path"] = state.get("graph_path", []) + ["finish"]
    result = save_reply(result, reply, state["session_id"], state["channel"],
                         state["sender_email"], state.get("subject"))
    return {
        "result": result, "reply": reply, "output": reply,
        "model": result.get("model"), "ticket_id": result.get("ticket_id"), "category": result.get("category"),
        "priority": result.get("priority"), "team": result.get("team"), "action": result.get("action"),
        "graph_path": ["finish"],
    }
