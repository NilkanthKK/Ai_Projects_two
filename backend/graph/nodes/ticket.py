"""ticket node: merge into an existing ticket or create a new one (only when a team must act)."""
from backend.database import create_ticket, find_duplicate_ticket, get_thread_ticket, link_message_to_ticket, merge_into_ticket
from backend.engine.helpers import notify_team
from backend.engine.language import tr
from backend.graph.state import SupportState


def ticket(state: SupportState) -> dict:
    """Merge into an existing ticket (thread reply / duplicate) or create a new one."""
    d = state["decision"]
    result = dict(state["result"])
    channel, sender, lang = state["channel"], state["sender_email"], state["lang"]

    existing, merge_reason = None, ""
    thread_ticket = get_thread_ticket(state["effective_thread_id"])
    if thread_ticket and channel != "chat" and state.get("is_thread_reply"):
        existing, merge_reason = thread_ticket, "Customer replied in the same email thread -> added to existing ticket."
    elif thread_ticket and channel == "chat" and d.create_ticket and thread_ticket["category"] == d.category:
        existing, merge_reason = thread_ticket, "Same problem raised again in the same chat -> added to existing ticket."
    elif d.create_ticket:
        dup = find_duplicate_ticket(sender, d.category, d.summary or state["user_text"])
        if dup:
            existing, merge_reason = dup, f"Same customer sent the same problem again (ticket #{dup['id']}) -> merged, no new ticket."

    if existing:
        merge_into_ticket(existing, d.summary, f"{merge_reason} Message: {d.summary}", d.priority)
        d.category, d.team, d.priority = existing["category"], existing["team"], existing["priority"]
        result.update({
            "ticket_id": existing["id"], "merged": True, "create_ticket": False, "action": "update_ticket",
            "category": existing["category"], "team": existing["team"], "priority": existing["priority"],
            "reason": f"{merge_reason} {d.reason}".strip(),
        })
        link_message_to_ticket(state["user_msg_id"], existing["id"])
        notify_team(existing["id"], d, sender, channel, merged=True)
        status = existing["status"] if existing["status"] != "Pending" else "Open"
        reply = tr("merged", lang, id=existing["id"], team=existing["team"], status=status)
        if channel == "chat":
            reply += "\n\n" + tr("badge_updated", lang, id=existing["id"], team=existing["team"], priority=existing["priority"])
        return {"result": result, "reply": reply, "decision": d, "graph_path": ["ticket:merged"]}

    if d.create_ticket:
        ticket_id = create_ticket({
            "customer_email": sender, "channel": channel, "category": d.category, "priority": d.priority,
            "team": d.team, "action": d.action, "summary": d.summary, "reason": d.reason,
            "suggested_reply": d.suggested_reply, "thread_id": state["effective_thread_id"],
            "session_id": state["session_id"], "sentiment": d.sentiment,
        })
        result["ticket_id"] = ticket_id
        link_message_to_ticket(state["user_msg_id"], ticket_id)
        notify_team(ticket_id, d, sender, channel, merged=False)
        return {"result": result, "graph_path": [f"ticket:created#{ticket_id}"]}

    return {"result": result, "graph_path": ["ticket:none"]}
