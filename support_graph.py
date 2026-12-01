"""
LangGraph workflow for every customer message (chat, email and form use the same graph).

    START -> prepare -> agent --ignore--------> ignore ----------------------------------------> finish -> END
                          |---refuse--------> refuse ----------------------------------------> finish
                          |---ticket_status-> status_check ----------------------------------> finish
                          |---small_talk----> small_talk ------------------------------------> finish
                          '---kb_answer-----> retrieve_kb -> llm_decide -> apply_rules
                                                                              |--needs ticket--> ticket --merged--> finish
                                                                              |                   '--> build_reply -> finish
                                                                              '--no ticket----> build_reply -> finish

`agent` is the router: it looks at the message and decides which node handles it, so only the nodes that are
really needed run (and show up in LangSmith). Cheap, certain cases (auto-replies, prompt injection, ticket status,
"hi"/"thanks") are handled without any LLM call. For everything else the LLM in `llm_decide` decides whether a
human team must act, and that decision routes to `ticket` or straight to `build_reply`.

The graph is run with .stream() so callers can show progress node by node (see run_support_graph).
The business logic itself lives in rag_engine.py (KB, LLM, rules, templates).
"""
import operator
import os
import re
from typing import Annotated, Callable, Optional, TypedDict

from langgraph.graph import StateGraph, START, END

import rag_engine as eng
from database import (
    ensure_conversation,
    save_message,
    get_chat_history,
    get_ticket_status,
    get_latest_ticket,
    get_thread_ticket,
    find_duplicate_ticket,
    create_ticket,
    merge_into_ticket,
    link_message_to_ticket,
    rename_conversation,
)


class SupportInput(TypedDict, total=False):
    """What the graph receives (this is what LangSmith shows as the run's Input)."""
    input: str                      # the customer's message
    channel: str                    # chat | email | form
    sender_email: str
    session_id: str
    subject: Optional[str]
    thread_id: Optional[str]
    is_thread_reply: bool
    is_auto_reply_header: bool
    source: str
    user_msg_id: Optional[int]


class SupportOutput(TypedDict, total=False):
    """What the graph returns (this is what LangSmith shows as the run's Output)."""
    output: str                     # the reply sent to the customer
    route: str                      # what the agent decided
    model: Optional[str]            # which LLM in the model chain answered (None = no LLM needed)
    ticket_id: Optional[int]
    category: Optional[str]
    priority: Optional[str]
    team: Optional[str]
    action: Optional[str]
    graph_path: list
    result: dict                    # full decision (used by the API / UI / tests)


class SupportState(SupportInput, SupportOutput, total=False):
    # ---- derived
    user_text: str
    lang: str
    is_first_message: bool
    effective_thread_id: Optional[str]
    route_reason: str
    history_str: str
    context: str
    prev_user_text: str
    retrieved_sources: list
    decision: eng.AssistantDecision
    reply: Optional[str]
    graph_path: Annotated[list, operator.add]   # which nodes ran (shown to the support team)


# ------------------------------------------------------------------ nodes

def prepare(state: SupportState) -> dict:
    """Save the customer message, detect language, work out the thread."""
    text = state["input"]
    sender = (state.get("sender_email") or "user@chat.com").strip().lower()
    msg_id = state.get("user_msg_id")
    if msg_id is None:
        ensure_conversation(state["session_id"], state["channel"], sender, state.get("source", "user"),
                            title_hint=state.get("subject") or text)
        msg_id = save_message(state["session_id"], state["channel"], sender, "user", text)
    is_first = sum(1 for m in get_chat_history(state["session_id"], limit=3) if m["role"] == "user") == 1
    return {
        "user_text": text,
        "sender_email": sender,
        "user_msg_id": msg_id,
        "lang": eng.detect_language(text),
        "is_first_message": is_first,
        # For chat a whole session is one "thread"; for email it's the mail thread
        "effective_thread_id": state.get("thread_id") or (state["session_id"] if state["channel"] == "chat" else None),
        "graph_path": ["prepare"],
    }


def agent(state: SupportState) -> dict:
    """Router: decide which node should handle this message."""
    text, channel = state["user_text"], state["channel"]
    if state.get("is_auto_reply_header"):
        route, why = "ignore", "Email has an Auto-Submitted header (out-of-office / auto-reply)."
    elif eng._is_prompt_injection(text):
        route, why = "refuse", "Message tries to override the assistant's rules / perform admin actions."
    elif eng._detect_status_query(text)[0]:
        route, why = "ticket_status", "Customer asks about an existing ticket -> read it from the database."
    elif channel == "chat" and eng.small_talk_kind(text):
        route, why = "small_talk", f"Pure small talk ({eng.small_talk_kind(text)}) -> friendly reply, no LLM / ticket."
    else:
        route, why = "kb_answer", "Needs an answer from the help articles and a ticket decision -> RAG + LLM."
    return {"route": route, "route_reason": why, "graph_path": [f"agent:{route}"]}


def ignore(state: SupportState) -> dict:
    """Out-of-office / auto-replies: no reply, no ticket."""
    return {
        "result": eng._result(intent="out_of_office", category="Spam/Other", action="ignore",
                              summary="Automatic reply (Auto-Submitted header)",
                              reason="Email has an Auto-Submitted header (out-of-office / auto-reply) -> ignored, no ticket."),
        "reply": "*(Ignored: automatic / out-of-office reply)*",
        "graph_path": ["ignore"],
    }


def refuse(state: SupportState) -> dict:
    """Prompt injection: polite refusal, nothing in the database changes."""
    return {
        "result": eng._result(intent="injection", category="Spam/Other", action="reply",
                              summary="Attempt to override assistant rules",
                              reason="Message tries to override the assistant's rules / perform admin actions. Refused; no data changed."),
        "reply": eng.tr("injection", state["lang"]),
        "graph_path": ["refuse"],
    }


def status_check(state: SupportState) -> dict:
    """'What's the status of ticket #1?' -> answer from the DB, never create a ticket."""
    lang = state["lang"]
    _, asked_id = eng._detect_status_query(state["user_text"])
    if asked_id is not None:
        ticket = get_ticket_status(asked_id)
        if not ticket:
            reply = eng.tr("not_found", lang, id=asked_id)
        elif eng._owns_ticket(ticket, state["sender_email"], state["session_id"], state["effective_thread_id"]):
            reply = eng._format_ticket_status(ticket, "prefix_ticket", lang)
        else:
            # Privacy: someone else's ticket -> status only, no summary/details
            reply = eng.tr("status_short", lang, id=asked_id, status=ticket["status"])
        summary = f"Status check for ticket #{asked_id}"
    else:
        latest = get_latest_ticket(state["sender_email"], state["effective_thread_id"])
        reply = eng._format_ticket_status(latest, "prefix_latest", lang) if latest else eng.tr("ask_ticket_id", lang)
        summary = "Status check for latest ticket"

    return {
        "result": eng._result(intent="status", summary=summary,
                              reason="Customer asked about an existing ticket -> status read from database, no new ticket."),
        "reply": reply,
        "graph_path": ["status_check"],
    }


def small_talk(state: SupportState) -> dict:
    """Hi / thanks / bye in chat -> template reply in the customer's language, no LLM call, no ticket."""
    kind = eng.small_talk_kind(state["user_text"]) or "greeting"
    return {
        "result": eng._result(intent="small_talk", action="reply", summary=state["user_text"][:100],
                              reason=f"Small talk ({kind}) -> friendly reply, no ticket."),
        "reply": eng.tr(f"smalltalk_{kind}", state["lang"]),
        "graph_path": ["small_talk"],
    }


def retrieve_kb(state: SupportState) -> dict:
    """Find the relevant help articles (previous user turn included so follow-ups work)."""
    user_text = state["user_text"]
    history = get_chat_history(state["session_id"], limit=20)[:-1]
    prev_user = next((m["content"] for m in reversed(history) if m["role"] == "user"), "")
    query = f"{prev_user}\n{user_text}" if prev_user and len(user_text) < 120 else user_text
    docs = eng.retriever.invoke(query)
    return {
        "prev_user_text": prev_user,
        "history_str": "\n".join(f"{m['role']}: {m['content']}" for m in history) or "(no earlier messages)",
        "context": "\n\n".join(f"[Source: {os.path.basename(d.metadata.get('source', ''))}]\n{d.page_content}" for d in docs),
        "retrieved_sources": list(dict.fromkeys(os.path.basename(d.metadata.get("source", "")) for d in docs)),
        "graph_path": ["retrieve_kb"],
    }


def llm_decide(state: SupportState) -> dict:
    """One structured LLM call: category, priority, sentiment, ticket decision, replies."""
    human_input = f"""Chat History (same conversation):
{state['history_str']}

Help Articles (the ONLY source of truth):
{state['context']}

Channel: {state['channel']}
Customer language: {eng.LANG_LABEL[state['lang']]}
<customer_message>
{state['user_text']}
</customer_message>

Return the JSON object now."""
    try:
        decision, model = eng._invoke_llm([("system", eng.SYSTEM_PROMPT), ("human", human_input)])
        return {"decision": decision, "model": model, "graph_path": [f"llm_decide:{model.split('/')[-1]}"]}
    except Exception as e:
        if state["channel"] == "chat":
            # Live customer: chat_worker tells them to retry in their language, no junk ticket
            raise
        # Email / form: nobody is waiting live -> never guess an answer, hand over to a human instead
        decision = eng.AssistantDecision(
            intent="issue", category="Other", priority="Medium", create_ticket=True, action="forward", team="Support",
            summary=re.sub(r"\s+", " ", state["user_text"])[:100],
            reason=f"AI engine unavailable ({type(e).__name__}); forwarded to Support so the customer is not left without help.",
            customer_reply=eng.tr("ai_down", state["lang"]),
        )
        return {"decision": decision, "graph_path": ["llm_decide:fallback"]}


def apply_rules(state: SupportState) -> dict:
    """Deterministic TASK.md rules on top of the LLM + chat title + verified sources."""
    decision = eng.apply_business_rules(state["decision"], state["user_text"], state["channel"],
                                        prev_user_text=state.get("prev_user_text", ""))

    # Claude-style automatic chat title from the first message
    if state["channel"] == "chat" and state.get("is_first_message") and decision.chat_title:
        rename_conversation(state["session_id"], decision.chat_title.strip().strip('"'))

    # Only show articles that were actually retrieved (no made-up sources)
    sources = [os.path.basename(s) for s in (decision.kb_sources or [])
               if os.path.basename(s) in state["retrieved_sources"]]
    return {
        "decision": decision,
        "result": eng._result(decision, sources=sources, language=state["lang"], model=state.get("model")),
        "graph_path": ["apply_rules"],
    }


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
        eng._notify_team(existing["id"], d, sender, channel, merged=True)
        status = existing["status"] if existing["status"] != "Pending" else "Open"
        reply = eng.tr("merged", lang, id=existing["id"], team=existing["team"], status=status)
        if channel == "chat":
            reply += "\n\n" + eng.tr("badge_updated", lang, id=existing["id"], team=existing["team"], priority=existing["priority"])
        return {"result": result, "reply": reply, "decision": d, "graph_path": ["ticket:merged"]}

    if d.create_ticket:
        ticket_id = create_ticket({
            "customer_email": sender,
            "channel": channel,
            "category": d.category,
            "priority": d.priority,
            "team": d.team,
            "action": d.action,
            "summary": d.summary,
            "reason": d.reason,
            "suggested_reply": d.suggested_reply,
            "thread_id": state["effective_thread_id"],
            "session_id": state["session_id"],
            "sentiment": d.sentiment,
        })
        result["ticket_id"] = ticket_id
        link_message_to_ticket(state["user_msg_id"], ticket_id)
        eng._notify_team(ticket_id, d, sender, channel, merged=False)
        return {"result": result, "graph_path": [f"ticket:created#{ticket_id}"]}

    return {"result": result, "graph_path": ["ticket:none"]}


def build_reply(state: SupportState) -> dict:
    """Customer-facing reply according to the action (escalations / complaints never get an answer)."""
    d, result, lang, channel = state["decision"], state["result"], state["lang"], state["channel"]
    bot_reply = (d.customer_reply or "").strip()
    if d.action == "escalate":
        bot_reply = (eng.tr("escalated_complaint", lang) if d.category == "Complaint"
                     else eng.tr("escalated", lang, team=d.team))
    elif d.action == "ignore":
        bot_reply = "*(Ignored: spam / out-of-office / no reply needed)*"
    elif not bot_reply and d.create_ticket:
        bot_reply = eng.tr("ticket_ack", lang, id=result["ticket_id"], team=d.team)
    elif not bot_reply:
        bot_reply = eng.tr("need_details", lang)

    # (email/form get the ticket line below, which already names the team)
    if d.action == "auto_reply" and result.get("ticket_id") and channel == "chat":
        bot_reply += "\n\n" + eng.tr("informed_team", lang, team=d.team, id=result["ticket_id"])

    if channel == "chat" and result.get("ticket_id"):
        bot_reply += "\n\n" + eng.tr("badge_created", lang, id=result["ticket_id"], team=d.team, priority=d.priority)
    elif channel in ("email", "form") and result.get("ticket_id") and not bot_reply.startswith("*("):
        bot_reply += "\n\n" + eng.tr("email_ticket_ref", lang, id=result["ticket_id"], team=d.team)

    return {"reply": bot_reply, "graph_path": ["build_reply"]}


def finish(state: SupportState) -> dict:
    """Save the assistant reply with the decision, and simulate the email for email/form customers."""
    result = dict(state["result"])
    result["route"] = state.get("route")
    result["graph_path"] = state.get("graph_path", []) + ["finish"]
    result = eng._finish(result, state["reply"], state["session_id"], state["channel"],
                         state["sender_email"], state.get("subject"))
    
    print("-result---->>",result)
    print("\n")
    print("=============>>>",result["reply"])
    return {
        "result": result,
        "output": result["reply"],
        "model": result.get("model"),
        "ticket_id": result.get("ticket_id"),
        "category": result.get("category"),
        "priority": result.get("priority"),
        "team": result.get("team"),
        "action": result.get("action"),
        "graph_path": ["finish"],
    }


# ------------------------------------------------------------------ routing

AGENT_ROUTES = {
    "ignore": "ignore",
    "refuse": "refuse",
    "ticket_status": "status_check",
    "small_talk": "small_talk",
    "kb_answer": "retrieve_kb",
}


def route_from_agent(state: SupportState) -> str:
    return AGENT_ROUTES.get(state.get("route"), "retrieve_kb")


def route_after_rules(state: SupportState) -> str:
    """Go to `ticket` only when a ticket must be created or an email thread reply must update one."""
    d = state["decision"]
    if d.action == "ignore":
        return "build_reply"
    if d.create_ticket or (state["channel"] != "chat" and state.get("is_thread_reply")):
        return "ticket"
    return "build_reply"


def route_after_ticket(state: SupportState) -> str:
    """Merged into an existing ticket -> reply is already written."""
    return "finish" if state.get("reply") is not None else "build_reply"


def build_graph():
    g = StateGraph(SupportState, input_schema=SupportInput, output_schema=SupportOutput)
    for name, fn in [("prepare", prepare), ("agent", agent), ("ignore", ignore), ("refuse", refuse),
                     ("status_check", status_check), ("small_talk", small_talk), ("retrieve_kb", retrieve_kb),
                     ("llm_decide", llm_decide), ("apply_rules", apply_rules), ("ticket", ticket),
                     ("build_reply", build_reply), ("finish", finish)]:
        g.add_node(name, fn)

    g.add_edge(START, "prepare")
    g.add_edge("prepare", "agent")
    g.add_conditional_edges("agent", route_from_agent, list(dict.fromkeys(AGENT_ROUTES.values())))
    for node in ("ignore", "refuse", "status_check", "small_talk"):
        g.add_edge(node, "finish")
    g.add_edge("retrieve_kb", "llm_decide")
    g.add_edge("llm_decide", "apply_rules")
    g.add_conditional_edges("apply_rules", route_after_rules, ["ticket", "build_reply"])
    g.add_conditional_edges("ticket", route_after_ticket, ["build_reply", "finish"])
    g.add_edge("build_reply", "finish")
    g.add_edge("finish", END)
    return g.compile()


support_graph = build_graph()


def run_support_graph(user_text: str, on_step: Optional[Callable[[str, dict], None]] = None, **inputs) -> dict:
    """
    Streams the graph node by node (stream_mode="updates").
    on_step(node_name, update) is called after every node so the UI can show live progress.
    Returns the final decision dict (same shape as before).
    """
    payload = {"input": user_text, **{k: v for k, v in inputs.items() if v is not None}}
    config = {
        "run_name": f"Support Agent ({inputs.get('channel', 'chat')})",
        "tags": [inputs.get("channel", "chat")],
        "metadata": {"session_id": inputs.get("session_id"), "channel": inputs.get("channel"),
                     "sender_email": inputs.get("sender_email")},
    }
    result = None
    # output_keys: stream() would otherwise report the whole internal state as the run's output in LangSmith
    for chunk in support_graph.stream(payload, config=config, stream_mode="updates",
                                      output_keys=list(SupportOutput.__annotations__)):
        for node, update in chunk.items():
            if on_step:
                try:
                    on_step(node, update or {})
                except Exception:
                    pass  # progress display must never break the answer
            if node == "finish":
                result = update["result"]
    if result is None:
        raise RuntimeError("Support graph finished without a result")
    return result


def graph_mermaid() -> str:
    return support_graph.get_graph().draw_mermaid()
