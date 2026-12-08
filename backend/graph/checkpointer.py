"""Checkpointer (PostgresSaver): the agent's working memory, one thread per conversation."""
import atexit
import threading
from typing import Optional

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from backend.database import _before_db_reset_hooks, conninfo, current_db_name, ensure_database
from backend.graph.builder import build_builder


# ------------------------------------------------------------------ checkpointer (PostgresSaver)
# The LangGraph tables (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`, ...) live in the SAME PostgreSQL
# database as the app tables (support_db, or the test database during tests) and use their OWN connection pool,
# so a slow app query never blocks a checkpoint write. PostgresSaver.setup() creates/migrates the tables.
# The checkpointer = the agent's working memory. The chat the UI shows still comes from the `messages` table.

_SERDE = JsonPlusSerializer(allowed_msgpack_modules=[("backend.engine.schemas", "AssistantDecision")])  # pydantic in state
_graphs: dict = {}            # database name -> (compiled graph, its connection pool)
_graphs_lock = threading.Lock()


def get_graph():
    """Compiled graph whose checkpointer writes into the database the app is using right now."""
    name = current_db_name()
    with _graphs_lock:
        if name not in _graphs:
            ensure_database(name)
            # autocommit + prepare_threshold=0 + dict_row: required by PostgresSaver
            pool = ConnectionPool(conninfo(name), min_size=1, max_size=10, open=True,
                                  kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
            saver = PostgresSaver(pool, serde=_SERDE)
            saver.setup()  # CREATE TABLE IF NOT EXISTS checkpoints / checkpoint_blobs / checkpoint_writes
            _graphs[name] = (build_builder().compile(checkpointer=saver), pool)
        return _graphs[name][0]


def _close_graph(name: str) -> None:
    """The database is about to be dropped (fresh test db) -> close our pool to it."""
    with _graphs_lock:
        entry = _graphs.pop(name, None)
    if entry:
        entry[1].close()


_before_db_reset_hooks.append(_close_graph)


def close_all_graphs() -> None:
    """Close the checkpointer pools before Python shuts down (avoids PythonFinalizationError on 3.14)."""
    with _graphs_lock:
        entries = list(_graphs.values())
        _graphs.clear()
    for _, pool in entries:
        try:
            pool.close()
        except Exception:
            pass


atexit.register(close_all_graphs)   # registered after database.py's -> runs first (LIFO)


def init_checkpointer() -> None:
    """Create the checkpoint tables at server start-up (called from the API's lifespan)."""
    get_graph()


def make_thread_id(channel: Optional[str], sender_email: Optional[str], session_id: Optional[str]) -> str:
    """channel:sender:session -> knowing only a session id is not enough to load someone else's state."""
    sender = (sender_email or "user@chat.com").strip().lower()
    return f"{channel or 'chat'}:{sender}:{session_id or 'default'}"


def delete_thread_state(channel: str, sender_email: str, session_id: str) -> None:
    """Remove the checkpointed state of a conversation (called when the conversation is deleted)."""
    try:
        get_graph().checkpointer.delete_thread(make_thread_id(channel, sender_email, session_id))
    except Exception:
        pass
