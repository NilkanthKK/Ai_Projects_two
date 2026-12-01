"""
Background processing for chat messages.

The answer is produced in a worker thread and saved to the DB, so the customer can switch to another chat
(or start a new one) while the assistant is still thinking - the reply will be there when they come back.
"""
import threading
from concurrent.futures import ThreadPoolExecutor, Future

from database import ensure_conversation, save_message
from rag_engine import process_message, detect_language, tr

_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="chat-worker")
_jobs: dict[str, Future] = {}  # conversation id -> running job
_steps: dict[str, str] = {}     # conversation id -> what the assistant is doing right now (streamed from the graph)
_lock = threading.Lock()

# Shown in the chat while the graph streams: label for the step that comes AFTER the node that just finished
_NEXT_STEP = {
    "prepare": "Understanding your message…",
    "retrieve_kb": "Reading the help articles…",
    "llm_decide": "Checking our support rules…",
    "apply_rules": "Preparing your answer…",
    "ticket": "Writing the reply…",
    "build_reply": "Almost done…",
}
_AFTER_AGENT = {
    "kb_answer": "Searching the help articles…",
    "ticket_status": "Looking up your ticket…",
}


def _set_step(conv_id: str, node: str, update: dict):
    label = _AFTER_AGENT.get(update.get("route"), "Writing the reply…") if node == "agent" else _NEXT_STEP.get(node)
    if label:
        with _lock:
            _steps[conv_id] = label


def _run(conv_id: str, text: str, user_msg_id: int, sender_email: str):
    try:
        return process_message(text, session_id=conv_id, channel="chat", sender_email=sender_email, user_msg_id=user_msg_id,
                               on_step=lambda node, update: _set_step(conv_id, node, update))
    except Exception as e:
        # Never leave the customer without an answer in the saved conversation
        save_message(conv_id, "chat", "assistant", "assistant", tr("error", detect_language(text)),
                     meta={"action": "error", "reason": f"{type(e).__name__}: {e}"})
        raise


def submit_chat_message(conv_id: str, text: str, sender_email: str = "user@chat.com") -> None:
    """Save the customer's message right away, then answer it in the background."""
    ensure_conversation(conv_id, "chat", sender_email, "user", title_hint=text)
    user_msg_id = save_message(conv_id, "chat", sender_email, "user", text)
    future = _executor.submit(_run, conv_id, text, user_msg_id, sender_email)
    with _lock:
        _jobs[conv_id] = future
        _steps[conv_id] = "Thinking…"
    future.add_done_callback(lambda f, cid=conv_id: _cleanup(cid, f))


def _cleanup(conv_id: str, future: Future):
    with _lock:
        if _jobs.get(conv_id) is future:
            del _jobs[conv_id]
            _steps.pop(conv_id, None)


def is_pending(conv_id: str) -> bool:
    with _lock:
        f = _jobs.get(conv_id)
    return f is not None and not f.done()


def pending_ids() -> set[str]:
    with _lock:
        return {cid for cid, f in _jobs.items() if not f.done()}


def current_step(conv_id: str) -> str | None:
    """Live progress label for a chat that is being answered, else None."""
    with _lock:
        return _steps.get(conv_id) if conv_id in _jobs else None
