"""PostgreSQL storage: conversations, messages, tickets, ticket events, simulated outbox (.env -> POSTGRES_*)."""
import atexit
import re
import json
import os
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

# PostgreSQL connection - everything comes from .env
PG_HOST = os.getenv("POSTGRES_HOST", "localhost")
PG_PORT = int(os.getenv("POSTGRES_PORT", "5432"))
PG_USER = os.getenv("POSTGRES_USER", "postgres")
PG_PASSWORD = os.getenv("POSTGRES_PASSWORD", "")
DB_NAME = os.getenv("POSTGRES_DB", "support_db")
TEST_DB_NAME = os.getenv("POSTGRES_TEST_DB", f"{DB_NAME}_test")

# "Same customer sends the same problem again shortly after" -> merge window
DUPLICATE_WINDOW_HOURS = 72

# Anonymous web-chat visitors share this address, so they are only merged by session
ANONYMOUS_CHAT_EMAIL = "user@chat.com"

# Active database (per thread/context). Lets the test runner use a separate database
# without touching the real one.
_DB: ContextVar[str] = ContextVar("db_name", default=DB_NAME)

# Called with a database name right before that database is dropped (the LangGraph checkpointer closes its pool)
_before_db_reset_hooks = []

_pools: dict = {}             # database name -> ConnectionPool
_pools_lock = threading.Lock()


def conninfo(dbname: str = None) -> str:
    """libpq connection string for a database (default: the one in use right now)."""
    return psycopg.conninfo.make_conninfo(host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
                                          dbname=dbname or _DB.get())


def current_db_name() -> str:
    """The database the app is using right now (support_db, or the test database inside use_database)."""
    return _DB.get()


def ensure_database(name: str) -> None:
    """CREATE DATABASE if it does not exist yet (connects to the `postgres` maintenance database)."""
    with psycopg.connect(conninfo("postgres"), autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
            c.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))


def _drop_database(name: str) -> None:
    with psycopg.connect(conninfo("postgres"), autocommit=True) as c:
        c.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def _pool(name: str) -> ConnectionPool:
    with _pools_lock:
        if name not in _pools:
            ensure_database(name)
            _pools[name] = ConnectionPool(conninfo(name), min_size=1, max_size=10, open=True,
                                          kwargs={"autocommit": True, "row_factory": dict_row})
        return _pools[name]


def _close_pool(name: str) -> None:
    with _pools_lock:
        pool = _pools.pop(name, None)
    if pool:
        pool.close()


def close_all_pools() -> None:
    """Close every pool before Python shuts down (otherwise Python 3.14 prints PythonFinalizationError)."""
    with _pools_lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        try:
            pool.close()
        except Exception:
            pass


atexit.register(close_all_pools)


class _Conn:
    """Pooled connection with the small API the helpers below use: execute / commit / close.
    autocommit is on, so every statement is saved immediately (commit() is kept for readability)."""

    def __init__(self, pool: ConnectionPool):
        self._pool = pool
        self._c = pool.getconn()

    def execute(self, query, params=None):
        return self._c.execute(query, params)

    def cursor(self):
        return self

    def commit(self):
        pass

    def close(self):
        if self._c is not None:
            self._pool.putconn(self._c)
            self._c = None


def get_conn() -> _Conn:
    return _Conn(_pool(_DB.get()))


@contextmanager
def use_database(name: str, fresh: bool = False):
    """Temporarily point every DB helper to another database (used by the test runner)."""
    if fresh:
        for hook in _before_db_reset_hooks:
            hook(name)
        _close_pool(name)
        _drop_database(name)
    token = _DB.set(name)
    try:
        init_db()
        yield name
    finally:
        _DB.reset(token)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init_db():
    conn = get_conn()

    # Conversations (one row per chat / email thread / form sender) - like Claude's chat list
    conn.execute("""
    CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        title TEXT,
        channel TEXT,
        customer_email TEXT,
        source TEXT DEFAULT 'user',
        created_at TEXT,
        updated_at TEXT,
        deleted INTEGER DEFAULT 0
    )
    """)

    # Chat & Channel Messages Table
    conn.execute("""
    CREATE TABLE IF NOT EXISTS messages (
        id SERIAL PRIMARY KEY,
        session_id TEXT,
        channel TEXT,
        sender_email TEXT,
        role TEXT,
        content TEXT,
        created_at TEXT,
        meta TEXT,
        ticket_id INTEGER
    )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_session ON messages (session_id)")

    # Tickets Table
    conn.execute("""
    CREATE TABLE IF NOT EXISTS tickets (
        id SERIAL PRIMARY KEY,
        customer_email TEXT,
        channel TEXT,
        category TEXT,
        priority TEXT,
        team TEXT,
        action TEXT,
        status TEXT DEFAULT 'Open',
        summary TEXT,
        reason TEXT,
        suggested_reply TEXT,
        thread_id TEXT,
        created_at TEXT,
        sentiment TEXT,
        updated_at TEXT,
        session_id TEXT
    )
    """)

    # Audit trail: why/when something happened to a ticket
    conn.execute("""
    CREATE TABLE IF NOT EXISTS ticket_events (
        id SERIAL PRIMARY KEY,
        ticket_id INTEGER,
        event TEXT,
        detail TEXT,
        created_at TEXT
    )
    """)

    # Simulated outgoing emails / team notifications
    conn.execute("""
    CREATE TABLE IF NOT EXISTS outbox (
        id SERIAL PRIMARY KEY,
        ticket_id INTEGER,
        kind TEXT,
        recipient TEXT,
        subject TEXT,
        body TEXT,
        created_at TEXT
    )
    """)
    conn.close()


# ---------------------------------------------------------------- conversations

def make_title(text: str, max_len: int = 48) -> str:
    text = re.sub(r"^subject:\s*", "", (text or "").strip(), flags=re.IGNORECASE)
    text = re.sub(r"\s+", " ", text.split("\n")[0]).strip()
    if not text:
        return "New conversation"
    return text if len(text) <= max_len else text[: max_len - 1].rstrip() + "…"


def ensure_conversation(conv_id: str, channel: str, customer_email: str = None, source: str = "user", title_hint: str = ""):
    """Create the conversation row on the first message; otherwise just bump updated_at."""
    conn = get_conn()
    now = _now()
    conn.execute(
        """INSERT INTO conversations (id, title, channel, customer_email, source, created_at, updated_at)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (id) DO UPDATE SET updated_at = EXCLUDED.updated_at""",
        (conv_id, make_title(title_hint), channel, customer_email, source, now, now)
    )
    conn.close()


def list_conversations(channel: str = "chat", source: str = "user", search: str = ""):
    conn = get_conn()
    query = "SELECT * FROM conversations WHERE channel = %s AND source = %s AND COALESCE(deleted, 0) = 0"
    params = [channel, source]
    if search:
        query += " AND (LOWER(title) LIKE %s OR id IN (SELECT session_id FROM messages WHERE LOWER(content) LIKE %s))"
        like = f"%{search.strip().lower()}%"
        params += [like, like]
    query += " ORDER BY updated_at DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_conversation(conv_id: str):
    conn = get_conn()
    row = conn.execute("SELECT * FROM conversations WHERE id = %s AND COALESCE(deleted, 0) = 0", (conv_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def rename_conversation(conv_id: str, title: str):
    conn = get_conn()
    conn.execute("UPDATE conversations SET title = %s WHERE id = %s", (make_title(title, 80), conv_id))
    conn.close()


def delete_conversation(conv_id: str):
    """Hides the chat from the customer's list. Messages & tickets stay (the support team still needs them)."""
    conn = get_conn()
    conn.execute("UPDATE conversations SET deleted = 1 WHERE id = %s", (conv_id,))
    conn.close()


def get_conversation_messages(conv_id: str):
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, role, content, meta, ticket_id, created_at FROM messages WHERE session_id = %s ORDER BY id ASC",
        (conv_id,)
    ).fetchall()
    conn.close()
    out = []
    for r in rows:
        d = dict(r)
        d["meta"] = json.loads(d["meta"]) if d.get("meta") else {}
        out.append(d)
    return out


# ---------------------------------------------------------------- messages

def save_message(session_id, channel, sender_email, role, content, meta: dict = None, ticket_id: int = None):
    conn = get_conn()
    msg_id = conn.execute(
        """INSERT INTO messages (session_id, channel, sender_email, role, content, created_at, meta, ticket_id)
           VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id""",
        (session_id, channel, sender_email, role, content, _now(), json.dumps(meta) if meta else None, ticket_id)
    ).fetchone()["id"]
    conn.execute("UPDATE conversations SET updated_at = %s WHERE id = %s", (_now(), session_id))
    conn.close()
    return msg_id


def link_message_to_ticket(message_id: int, ticket_id: int):
    conn = get_conn()
    conn.execute("UPDATE messages SET ticket_id = %s WHERE id = %s", (ticket_id, message_id))
    conn.close()


def get_chat_history(session_id, limit=6):
    conn = get_conn()
    rows = conn.execute(
        "SELECT role, content, created_at FROM messages WHERE session_id = %s ORDER BY id DESC LIMIT %s",
        (session_id, limit)
    ).fetchall()
    conn.close()
    return list(reversed([dict(r) for r in rows]))


# ---------------------------------------------------------------- duplicate detection

def are_similar_issues(existing_summary: str, new_summary: str) -> bool:
    if not existing_summary or not new_summary:
        return False
    s1 = existing_summary.strip().lower()
    s2 = new_summary.strip().lower()
    if s1 in ["customer message", "customer request"] or s2 in ["customer message", "customer request"]:
        return False

    # Explicit follow-up phrases
    followup_cues = ["waiting", "any update", "follow up", "follow-up", "again", "remind", "still haven't", "any news", "in case you missed"]
    if any(cue in s2 for cue in followup_cues):
        return True

    # Topic domain signatures
    topics = {
        "double_charge": ["twice", "double", "duplicate", "deducted twice", "charged twice"],
        "refund": ["refund", "money back", "cancel plan"],
        "gstin": ["gstin", "gst", "tax id", "invoice gstin"],
        "api": ["500", "api", "endpoint", "rate limit"],
        "outage": ["down", "outage", "unreachable", "crash"],
        "2fa": ["2fa", "two-factor", "authenticator", "backup code"],
        "password": ["password", "login issue", "locked"],
        "restore_account": ["restore", "deleted account", "recover"]
    }

    t1 = {k for k, v in topics.items() if any(w in s1 for w in v)}
    t2 = {k for k, v in topics.items() if any(w in s2 for w in v)}

    # double charge + refund of the extra amount are the same problem
    if "double_charge" in t1 | t2:
        t1.discard("refund")
        t2.discard("refund")

    if t1 and t2:
        return bool(t1 & t2)

    # Word overlap fallback for other cases
    w1 = set(re.findall(r"\w{4,}", s1))
    w2 = set(re.findall(r"\w{4,}", s2))
    return len(w1 & w2) >= 2


def get_thread_ticket(thread_id: str):
    """Open/pending ticket that belongs to an email thread or chat session."""
    if not thread_id:
        return None
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM tickets WHERE thread_id = %s AND status != 'Closed' ORDER BY id DESC LIMIT 1",
        (thread_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def find_duplicate_ticket(customer_email: str, category: str, new_summary: str):
    """Same customer + same category + similar issue within DUPLICATE_WINDOW_HOURS."""
    clean_email = (customer_email or "").strip().lower()
    if not clean_email or clean_email == ANONYMOUS_CHAT_EMAIL or not category:
        return None
    since = (datetime.now() - timedelta(hours=DUPLICATE_WINDOW_HOURS)).isoformat(timespec="seconds")
    conn = get_conn()
    rows = conn.execute(
        """SELECT * FROM tickets WHERE LOWER(customer_email) = %s AND category = %s AND status != 'Closed'
           AND COALESCE(updated_at, created_at) >= %s ORDER BY id DESC""",
        (clean_email, category, since)
    ).fetchall()
    conn.close()
    for r in rows:
        existing = dict(r)
        if are_similar_issues(existing.get("summary", ""), new_summary):
            return existing
    return None


def find_existing_ticket(customer_email=None, thread_id=None, category=None, new_summary=""):
    """Kept for backwards compatibility: thread match first, then duplicate match."""
    return get_thread_ticket(thread_id) or find_duplicate_ticket(customer_email, category, new_summary)


# ---------------------------------------------------------------- tickets

def create_ticket(data: dict) -> int:
    now = _now()
    conn = get_conn()
    ticket_id = conn.execute("""
        INSERT INTO tickets (customer_email, channel, category, priority, team, action, status, summary, reason,
                             suggested_reply, thread_id, created_at, sentiment, updated_at, session_id)
        VALUES (%s, %s, %s, %s, %s, %s, 'Open', %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
    """, (
        (data.get("customer_email") or "web_user").strip().lower(),
        data.get("channel", "chat"),
        data.get("category") or "Other",
        data.get("priority") or "Low",
        data.get("team") or "Support",
        data.get("action") or "forward",
        data.get("summary") or "Customer message",
        data.get("reason") or "",
        data.get("suggested_reply") or "",
        data.get("thread_id"),
        now,
        data.get("sentiment"),
        now,
        data.get("session_id"),
    )).fetchone()["id"]
    conn.close()
    add_ticket_event(ticket_id, "created", data.get("reason") or "Ticket created")
    return ticket_id


def merge_into_ticket(ticket: dict, summary: str, reason: str, priority: str = None):
    """Add a follow-up / duplicate to an existing ticket. Re-opens Pending tickets and can raise priority."""
    rank = {"Low": 1, "Medium": 2, "High": 3}
    new_priority = ticket["priority"]
    if priority and rank.get(priority, 0) > rank.get(ticket["priority"], 0):
        new_priority = priority
    new_status = "Open" if ticket["status"] == "Pending" else ticket["status"]
    updated_summary = ticket["summary"]
    if summary and summary not in updated_summary:
        updated_summary = f"{updated_summary} | Update: {summary}"
    conn = get_conn()
    conn.execute(
        "UPDATE tickets SET summary = %s, priority = %s, status = %s, updated_at = %s WHERE id = %s",
        (updated_summary, new_priority, new_status, _now(), ticket["id"])
    )
    conn.close()
    add_ticket_event(ticket["id"], "merged", reason)


def create_or_update_ticket(data: dict):
    """Backwards compatible helper -> (ticket_id, merged)."""
    existing = find_existing_ticket(data.get("customer_email"), data.get("thread_id"), data.get("category"), data.get("summary", ""))
    if existing:
        merge_into_ticket(existing, data.get("summary", ""), data.get("reason") or "Follow-up added", data.get("priority"))
        return existing["id"], True
    return create_ticket(data), False


def add_ticket_event(ticket_id: int, event: str, detail: str = ""):
    conn = get_conn()
    conn.execute(
        "INSERT INTO ticket_events (ticket_id, event, detail, created_at) VALUES (%s, %s, %s, %s)",
        (ticket_id, event, detail, _now())
    )
    conn.close()


def get_ticket_events(ticket_id: int):
    conn = get_conn()
    rows = conn.execute("SELECT * FROM ticket_events WHERE ticket_id = %s ORDER BY id ASC", (ticket_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_latest_ticket(customer_email: str = None, session_id: str = None):
    conn = get_conn()
    row = None
    if session_id:
        row = conn.execute("SELECT * FROM tickets WHERE thread_id = %s ORDER BY id DESC LIMIT 1", (session_id,)).fetchone()
    if not row and customer_email:
        clean_email = customer_email.strip().lower()
        if clean_email != ANONYMOUS_CHAT_EMAIL:
            row = conn.execute("SELECT * FROM tickets WHERE LOWER(customer_email) = %s ORDER BY id DESC LIMIT 1", (clean_email,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_ticket_messages(customer_email: str = None, thread_id: str = None, ticket_id: int = None):
    conn = get_conn()
    try:
        if ticket_id:
            rows = conn.execute(
                "SELECT role, content, created_at, meta FROM messages WHERE ticket_id = %s ORDER BY id ASC", (ticket_id,)
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        if thread_id:
            rows = conn.execute(
                "SELECT role, content, created_at, meta FROM messages WHERE session_id = %s ORDER BY id ASC", (thread_id,)
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        if customer_email:
            clean_email = customer_email.strip().lower()
            rows = conn.execute(
                "SELECT role, content, created_at, meta FROM messages WHERE LOWER(sender_email) = %s ORDER BY id ASC", (clean_email,)
            ).fetchall()
            return [dict(r) for r in rows]
        return []
    finally:
        conn.close()


def get_ticket_status(ticket_id: int):
    conn = get_conn()
    row = conn.execute("SELECT * FROM tickets WHERE id = %s", (ticket_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_all_tickets():
    conn = get_conn()
    rows = conn.execute("SELECT * FROM tickets ORDER BY id DESC").fetchall()
    conn.close()
    return [dict(r) for r in rows]


def update_ticket_status(ticket_id: int, status: str):
    if status not in ("Open", "Pending", "Closed"):
        raise ValueError(f"Invalid status: {status}")
    conn = get_conn()
    conn.execute("UPDATE tickets SET status = %s, updated_at = %s WHERE id = %s", (status, _now(), ticket_id))
    conn.close()
    add_ticket_event(ticket_id, "status_changed", f"Status set to {status} by support agent")


# ---------------------------------------------------------------- simulated outbox

def queue_outbox(ticket_id, kind: str, recipient: str, subject: str, body: str):
    """kind: customer_email | team_notification | manager_alert | chat_reply"""
    conn = get_conn()
    conn.execute(
        "INSERT INTO outbox (ticket_id, kind, recipient, subject, body, created_at) VALUES (%s, %s, %s, %s, %s, %s)",
        (ticket_id, kind, recipient, subject, body, _now())
    )
    conn.close()


def get_outbox(ticket_id: int = None, limit: int = 200):
    conn = get_conn()
    if ticket_id:
        rows = conn.execute("SELECT * FROM outbox WHERE ticket_id = %s ORDER BY id DESC", (ticket_id,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT %s", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def send_agent_reply(ticket_id: int, reply: str):
    """Support agent approves the suggested reply -> 'send' it on the ticket's channel, mark Pending."""
    ticket = get_ticket_status(ticket_id)
    if not ticket:
        raise ValueError(f"Ticket #{ticket_id} not found")
    conn = get_conn()
    conn.execute(
        "UPDATE tickets SET suggested_reply = %s, status = 'Pending', updated_at = %s WHERE id = %s",
        (reply, _now(), ticket_id)
    )
    conn.close()

    if ticket["channel"] == "chat" and ticket.get("session_id"):
        # Shows up inside the customer's chat conversation
        save_message(ticket["session_id"], "chat", "agent", "assistant", reply,
                     meta={"by": "agent", "ticket_id": ticket_id}, ticket_id=ticket_id)
        queue_outbox(ticket_id, "chat_reply", ticket["customer_email"], f"Chat reply on ticket #{ticket_id}", reply)
    else:
        if ticket.get("session_id"):
            save_message(ticket["session_id"], ticket["channel"], "agent", "assistant", reply,
                         meta={"by": "agent", "ticket_id": ticket_id}, ticket_id=ticket_id)
        queue_outbox(ticket_id, "customer_email", ticket["customer_email"], f"Re: Ticket #{ticket_id}", reply)
    add_ticket_event(ticket_id, "reply_sent", "Suggested reply approved and sent by support agent")


# ---------------------------------------------------------------- stats

def get_stats():
    """Counts used by the dashboard, incl. questions solved WITHOUT a ticket."""
    conn = get_conn()
    rows = conn.execute("SELECT meta FROM messages WHERE role = 'assistant' AND meta IS NOT NULL").fetchall()
    total_user_msgs = conn.execute("SELECT COUNT(*) AS n FROM messages WHERE role = 'user'").fetchone()["n"]
    conn.close()
    stats = {"customer_messages": total_user_msgs, "solved_by_ai": 0, "tickets_or_updates": 0, "ignored": 0, "status_checks": 0}
    for r in rows:
        meta = json.loads(r["meta"])
        if meta.get("by") == "agent":
            continue
        action = meta.get("action")
        if meta.get("ticket_id"):
            stats["tickets_or_updates"] += 1
        elif action == "ignore":
            stats["ignored"] += 1
        elif meta.get("intent") == "status":
            stats["status_checks"] += 1
        else:
            stats["solved_by_ai"] += 1
    return stats
