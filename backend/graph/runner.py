"""Runs the graph for one customer message (with the LangSmith parent trace) - entry point for every channel."""
from datetime import datetime  # noqa: F401 - used by _date_tag (commented out for now)
from typing import Callable, Optional

from langchain_core.messages import AIMessage, HumanMessage
from langsmith import trace

from backend.database import get_chat_history
from backend.graph.checkpointer import get_graph, make_thread_id
from backend.graph.state import SupportInput, SupportOutput


def run_support_graph(user_text: str, on_step: Optional[Callable[[str, dict], None]] = None, **inputs) -> dict:
    """
    Streams the graph node by node (stream_mode="updates").
    on_step(node_name, update) is called after every node so the UI can show live progress.
    Returns the final decision dict.
    """
    # Every input key is sent (None included): with a checkpointer, a missing key would keep the previous turn's value
    payload = {k: None for k in SupportInput.__annotations__}
    payload.update({"is_thread_reply": False, "is_auto_reply_header": False, "source": "user"})
    payload.update({k: v for k, v in inputs.items() if k in SupportInput.__annotations__ and v is not None})
    payload["input"] = user_text
    channel = inputs.get("channel") or "chat"
    config = {
        "configurable": {"thread_id": make_thread_id(inputs.get("channel"), inputs.get("sender_email"),
                                                     inputs.get("session_id"))},
    }
    metadata = {"session_id": inputs.get("session_id"), "channel": channel,
                "sender_email": inputs.get("sender_email"), "thread_id": config["configurable"]["thread_id"]}
    result, reply = None, None
    # Parent LangSmith run in chat format: Input = the customer's message,
    # Output = the whole conversation (earlier user/AI turns + this reply). The graph run is nested under it.
    with trace(name=f"Support Agent ({channel})", run_type="chain",
               # inputs={"messages": [HumanMessage(content=f"{_date_tag(None)}\n{user_text}")]},  # date tag disabled
               inputs={"messages": [HumanMessage(content=user_text)]},
               tags=[channel], metadata=metadata) as root_run:
        # output_keys: stream() would otherwise report the whole internal state as the run's output in LangSmith
        for chunk in get_graph().stream(payload, config=config, stream_mode="updates",
                                          output_keys=list(SupportOutput.__annotations__)):
            for node, update in chunk.items():
                if on_step:
                    try:
                        on_step(node, update or {})
                    except Exception:
                        pass  # progress display must never break the answer
                if node == "finish":
                    result = update["result"]
                    reply = update.get("reply")
        if result is None:
            raise RuntimeError("Support graph finished without a result")
        ai_text = reply or f"(no reply sent - action: {result.get('action')})"
        # Only "messages" in the outputs - any other key (e.g. action="reply") would be shown in
        # LangSmith's Output column instead of the AI reply. action/route/ticket go into metadata (filterable).
        root_run.add_metadata({"action": result.get("action"), "route": result.get("route"),
                               "ticket_id": result.get("ticket_id")})
        root_run.end(outputs={"messages": _conversation_messages(inputs.get("session_id"), ai_text)})
    return result


# Date tag on user messages in the trace - disabled for now (kept for later)
# def _date_tag(created_at: Optional[str]) -> str:
#     """'2026-12-02T14:17:05' (or None = now) -> '[2026-12-02 (Wednesday)]'."""
#     try:
#         dt = datetime.fromisoformat(created_at) if created_at else datetime.now()
#     except ValueError:
#         dt = datetime.now()
#     return f"[{dt:%Y-%m-%d} ({dt:%A})]"


def _conversation_messages(session_id: Optional[str], ai_text: str, limit: int = 40) -> list:
    """The conversation as LangChain messages for the LangSmith trace (user / AI turns in order)."""
    msgs = []
    try:
        for m in get_chat_history(session_id, limit=limit):
            if m["role"] == "user":
                # msgs.append(HumanMessage(content=f"{_date_tag(m.get('created_at'))}\n{m['content']}"))  # date tag disabled
                msgs.append(HumanMessage(content=m["content"]))
            else:
                msgs.append(AIMessage(content=m["content"] or ""))
    except Exception:
        msgs = []  # tracing must never break the answer
    if not msgs or not isinstance(msgs[-1], AIMessage):
        msgs.append(AIMessage(content=ai_text))
    return msgs


def process_message(user_text: str, session_id: str = "default", channel: str = "chat", sender_email: str = "user@chat.com",
                    thread_id: str = None, is_auto_reply_header: bool = False, source: str = "user", subject: str = None,
                    is_thread_reply: bool = False, user_msg_id: int = None, on_step=None):
    """
    Same pipeline for chat, email and form - runs the LangGraph workflow (backend/graph).
      session_id      -> conversation id (chat session / email thread / form sender)
      thread_id       -> email thread root (Message-ID of the first mail)
      is_thread_reply -> email has In-Reply-To/References (reply to a mail we already have)
      user_msg_id     -> the UI already saved the customer message (background chat jobs)
      on_step         -> optional callback(node_name, update) called as each graph node finishes (streaming)
    """

    return run_support_graph(
        user_text=user_text, session_id=session_id, channel=channel, sender_email=sender_email,
        thread_id=thread_id, is_auto_reply_header=is_auto_reply_header, source=source, subject=subject,
        is_thread_reply=is_thread_reply, user_msg_id=user_msg_id, on_step=on_step,
    )
