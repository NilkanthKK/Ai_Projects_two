"""Helper functions shared by the graph nodes: result dict, ticket status text, team notification, saving the reply."""
from typing import Optional

from backend.database import add_ticket_event, queue_outbox, save_message
from backend.engine.constants import TEAM_INBOX
from backend.engine.language import tr
from backend.engine.schemas import AssistantDecision


def format_ticket_status(ticket: dict, prefix_key: str, lang: str) -> str:
    return tr("status", lang, prefix=tr(prefix_key, lang), id=ticket["id"], summary=ticket["summary"].split(" | ")[0],
              status=ticket["status"], team=ticket["team"], priority=ticket["priority"])


def owns_ticket(ticket: dict, sender_email: str, session_id: str, thread_id: str) -> bool:
    """Same chat session / email thread, or same (non-anonymous) customer email."""
    if ticket.get("session_id") == session_id or (thread_id and ticket.get("thread_id") == thread_id):
        return True
    email = (sender_email or "").lower()
    return email not in ("", "user@chat.com") and (ticket.get("customer_email") or "").lower() == email


def notify_team(ticket_id: int, d: AssistantDecision, customer_email: str, channel: str, merged: bool):
    """Simulated routing: team inbox gets summary + suggested reply. Escalations also alert the Manager."""
    header = "Customer follow-up on" if merged else "New ticket"
    body = (f"{header} #{ticket_id}\nCustomer: {customer_email} (via {channel})\nCategory: {d.category} | "
            f"Priority: {d.priority} | Action: {d.action}\nSummary: {d.summary}\nWhy: {d.reason}\n\n"
            f"Suggested reply:\n{d.suggested_reply}")
    team = d.team or "Support"
    queue_outbox(ticket_id, "team_notification", TEAM_INBOX.get(team, TEAM_INBOX["Support"]),
                 f"[{d.priority}] {header} #{ticket_id}: {d.summary}", body)
    if d.action == "escalate" and team != "Manager" and not merged:
        queue_outbox(ticket_id, "manager_alert", TEAM_INBOX["Manager"],
                     f"[ESCALATION] Ticket #{ticket_id}: {d.summary}", body)
    if d.action == "escalate" and not merged:
        add_ticket_event(ticket_id, "escalated", "Manager informed immediately; no automatic reply sent")


def make_result(d: Optional[AssistantDecision] = None, **overrides) -> dict:
    base = d.model_dump() if d else {
        "intent": None, "category": None, "priority": None, "sentiment": "Neutral", "create_ticket": False,
        "action": "reply", "team": None, "summary": "", "reason": "", "customer_reply": "",
        "suggested_reply": "", "kb_sources": [],
    }
    base.update({"sources": [], "ticket_id": None, "merged": False})
    base.update(overrides)
    return base


def save_reply(result: dict, reply: str, session_id: str, channel: str, sender_email: str, subject: str = None):
    """Save assistant reply (with decision meta) and simulate the outbound email for email/form customers."""
    meta = {k: result.get(k) for k in ("intent", "category", "priority", "sentiment", "action", "team",
                                       "ticket_id", "merged", "sources", "reason", "summary", "create_ticket",
                                       "graph_path", "route", "model")}
    save_message(session_id, channel, "assistant", "assistant", reply, meta=meta, ticket_id=result.get("ticket_id"))
    is_real_reply = bool(reply) and not reply.startswith("*(")
    if channel in ("email", "form") and is_real_reply:
        email_subject = f"Re: {subject}" if subject else "Your Acme Cloud support request"
        if result.get("ticket_id"):
            email_subject += f" [Ticket #{result['ticket_id']}]"
        queue_outbox(result.get("ticket_id"), "customer_email", sender_email, email_subject, reply)
    result["reply"] = reply
    return result
