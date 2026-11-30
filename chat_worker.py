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
_lock = threading.Lock()


def _run(conv_id: str, text: str, user_msg_id: int, sender_email: str):
    try:
        return process_message(text, session_id=conv_id, channel="chat", sender_email=sender_email, user_msg_id=user_msg_id)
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
    future.add_done_callback(lambda f, cid=conv_id: _cleanup(cid, f))


def _cleanup(conv_id: str, future: Future):
    with _lock:
        if _jobs.get(conv_id) is future:
            del _jobs[conv_id]


def is_pending(conv_id: str) -> bool:
    with _lock:
        f = _jobs.get(conv_id)
    return f is not None and not f.done()


def pending_ids() -> set[str]:
    with _lock:
        return {cid for cid, f in _jobs.items() if not f.done()}
