"""router node: saves the message, loads the history and decides the route (quick / kb_answer / direct)."""
from backend.database import ensure_conversation, get_chat_history, save_message
import backend.engine.jev as jev_mod          # module attrs read at call time -> the eval can switch models
import backend.engine.llm as llm_mod
from backend.engine.language import detect_language
from backend.engine.rules import detect_status_query, direct_ticket_reason, is_prompt_injection, small_talk_kind
from backend.graph.state import SupportState


def router(state: SupportState) -> dict:
    """Save the message, load history, then decide which nodes are needed."""
    text, channel = state["input"], state["channel"]
    sender = (state.get("sender_email") or "user@chat.com").strip().lower()
    msg_id = state.get("user_msg_id")
    if msg_id is None:
        ensure_conversation(state["session_id"], channel, sender, state.get("source") or "user",
                            title_hint=state.get("subject") or text)
        msg_id = save_message(state["session_id"], channel, sender, "user", text)
    history = get_chat_history(state["session_id"], limit=20)[:-1]   # earlier messages, current one excluded
    history_str = "\n".join(f"{m['role']}: {m['content']}" for m in history) or "(no earlier messages)"

    route, quick, why = decide_route(text, channel, history_str, bool(state.get("is_auto_reply_header")))

    return {
        "user_text": text,
        "sender_email": sender,
        "user_msg_id": msg_id,
        "lang": detect_language(text),
        "is_first_message": not any(m["role"] == "user" for m in history),
        # For chat a whole session is one "thread"; for email it's the mail thread
        "effective_thread_id": state.get("thread_id") or (state["session_id"] if channel == "chat" else None),
        "prev_user_text": next((m["content"] for m in reversed(history) if m["role"] == "user"), ""),
        "history_str": history_str,
        # role/content only -> the agent sends them as separate user / AI messages to the LLM
        "history": [{"role": m["role"], "content": m["content"]} for m in history],
        "route": route, "quick_kind": quick, "route_reason": why,
        # The checkpointer restores the previous turn's state -> clear everything that belongs to one turn
        "context": "", "retrieved_sources": [], "decision": None, "reply": None, "result": {}, "model": None,
        "ticket_id": None, "output": "", "category": None, "priority": None, "team": None, "action": None,
        "graph_path": [f"router:{quick or route}"],
    }


def decide_route(text: str, channel: str = "chat", history_str: str = "", is_auto_reply_header: bool = False):
    """Returns (route, quick_kind, why). Rules first (no model), then Jev, then the Groq router, then kb_answer."""
    quick = None
    if is_auto_reply_header:
        quick, why = "ignore", "Email has an Auto-Submitted header (out-of-office / auto-reply)."
    elif is_prompt_injection(text):
        quick, why = "refuse", "Message tries to override the assistant's rules / perform admin actions."
    elif detect_status_query(text)[0]:
        quick, why = "ticket_status", "Customer asks about an existing ticket -> read it from the database."
    elif channel == "chat" and small_talk_kind(text):
        quick, why = "small_talk", f"Pure small talk ({small_talk_kind(text)}) -> template reply, no LLM / ticket."

    if quick:
        return "quick", quick, why
    if reason := direct_ticket_reason(text):
        return "direct", None, f"Rule: {reason}"
    route, why = None, ""
    if jev_mod.ROUTER_ENGINE == "jev":
        route, why = jev_mod.route_with_jev(text, history_str)          # 1) Jev decides (numbers, no text)
    if route is None:                                                 # 2) Jev off / failed -> Groq router
        llm_route, llm_why = llm_mod.route_with_llm(text, history_str)
        route = llm_route or "kb_answer"                                # 3) that failed too -> kb_answer
        llm_part = f"Router LLM ({llm_mod.ROUTER_MODEL}): {llm_why}" if llm_route else f"Default kb_answer. {llm_why}"
        why = f"{why} -> {llm_part}" if why else llm_part
    return route, None, why
