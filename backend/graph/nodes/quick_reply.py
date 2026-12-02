"""quick_reply node: rules-only answers (no LLM, no ticket)."""
from backend.database import get_latest_ticket, get_ticket_status
from backend.engine.helpers import format_ticket_status, make_result, owns_ticket
from backend.engine.language import tr
from backend.engine.rules import detect_status_query, small_talk_kind
from backend.graph.state import SupportState


def quick_reply(state: SupportState) -> dict:
    """Rules-only answers (no LLM, no ticket): auto-reply, prompt injection, ticket status, small talk."""
    kind, lang, text = state["quick_kind"], state["lang"], state["user_text"]
    if kind == "ignore":
        result = make_result(intent="out_of_office", category="Spam/Other", action="ignore",
                             summary="Automatic reply (Auto-Submitted header)",
                             reason="Email has an Auto-Submitted header (out-of-office / auto-reply) -> ignored, no ticket.")
        reply = "*(Ignored: automatic / out-of-office reply)*"
    elif kind == "refuse":
        result = make_result(intent="injection", category="Spam/Other", action="reply",
                             summary="Attempt to override assistant rules",
                             reason="Message tries to override the assistant's rules / perform admin actions. Refused; no data changed.")
        reply = tr("injection", lang)
    elif kind == "ticket_status":
        _, asked_id = detect_status_query(text)
        if asked_id is not None:
            t = get_ticket_status(asked_id)
            if not t:
                reply = tr("not_found", lang, id=asked_id)
            elif owns_ticket(t, state["sender_email"], state["session_id"], state["effective_thread_id"]):
                reply = format_ticket_status(t, "prefix_ticket", lang)
            else:
                # Privacy: someone else's ticket -> status only, no summary/details
                reply = tr("status_short", lang, id=asked_id, status=t["status"])
            summary = f"Status check for ticket #{asked_id}"
        else:
            latest = get_latest_ticket(state["sender_email"], state["effective_thread_id"])
            reply = format_ticket_status(latest, "prefix_latest", lang) if latest else tr("ask_ticket_id", lang)
            summary = "Status check for latest ticket"
        result = make_result(intent="status", summary=summary,
                             reason="Customer asked about an existing ticket -> status read from database, no new ticket.")
    else:  # small_talk
        st = small_talk_kind(text) or "greeting"
        result = make_result(intent="small_talk", action="reply", summary=text[:100],
                             reason=f"Small talk ({st}) -> friendly reply, no ticket.")
        reply = tr(f"smalltalk_{st}", lang)
    return {"result": result, "reply": reply, "graph_path": [f"quick_reply:{kind}"]}
