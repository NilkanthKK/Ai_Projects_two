import sqlite3
import re
import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timedelta

DB_NAME = os.getenv("SUPPORT_DB", "support.db")
TEST_DB_NAME = "test_support.db"

# "Same customer sends the same problem again shortly after" -> merge window
DUPLICATE_WINDOW_HOURS = 72

# Anonymous web-chat visitors share this address, so they are only merged by session
ANONYMOUS_CHAT_EMAIL = "user@chat.com"

# Active DB path (per thread/context). Lets the test runner use a separate DB
# without touching the real support.db.
_DB_PATH: ContextVar[str] = ContextVar("db_path", default=DB_NAME)


def get_conn():
    conn = sqlite3.connect(_DB_PATH.get(), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


@contextmanager
def use_database(path: str, fresh: bool = False):
    """Temporarily point every DB helper to another sqlite file (used by the test runner)."""
    if fresh and os.path.exists(path):
        os.remove(path)
    token = _DB_PATH.set(path)
    try:
        init_db()
        yield path
    finally:
        _DB_PATH.reset(token)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _add_column_if_missing(conn, table: str, column: str, col_type: str):
    cols = [r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_type}")


def init_db():
    conn = get_conn()
    cur = conn.cursor()

    # Conversations (one row per chat / email thread / form sender) - like Claude's chat list
    cur.execute("""
    CREATE TABLE IF NOT EXISTS conversations (
        id TEXT PRIMARY KEY,
        title TEXT,
        channel TEXT,
        customer_email TEXT,
        source TEXT DEFAULT 'user',
        created_at TEXT,
        updated_at TEXT
    )
    """)
    _add_column_if_missing(conn, "conversations", "deleted", "INTEGER DEFAULT 0")

    # Chat & Channel Messages Table
    cur.execute("""
    CREATE TABLE IF NOT EXISTS messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id TEXT,
        channel TEXT,
        sender_email TEXT,
        role TEXT,
        content TEXT,
        created_at TEXT
    )
    """)
    _add_column_if_missing(conn, "messages", "meta", "TEXT")
    _add_column_if_missing(conn, "messages", "ticket_id", "INTEGER")

    # Tickets Table
    cur.execute("""
    CREATE TABLE IF NOT EXISTS tickets (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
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
        created_at TEXT
    )
    """)
    _add_column_if_missing(conn, "tickets", "sentiment", "TEXT")
    _add_column_if_missing(conn, "tickets", "updated_at", "TEXT")
    _add_column_if_missing(conn, "tickets", "session_id", "TEXT")

    # Audit trail: why/when something happened to a ticket
    cur.execute("""
    CREATE TABLE IF NOT EXISTS ticket_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id INTEGER,
        event TEXT,
        detail TEXT,
        created_at TEXT
    )
    """)

    # Simulated outgoing emails / team notifications
    cur.execute("""
    CREATE TABLE IF NOT EXISTS outbox (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        ticket_id INTEGER,
        kind TEXT,
        recipient TEXT,
        subject TEXT,
        body TEXT,
        created_at TEXT
    )
    """)

    # Backfill conversations for chat sessions created before the conversations table existed
    orphan_sessions = conn.execute("""
        SELECT m.session_id, m.channel, MIN(m.created_at) AS created_at, MAX(m.created_at) AS updated_at
        FROM messages m LEFT JOIN conversations c ON c.id = m.session_id
        WHERE c.id IS NULL AND m.session_id IS NOT NULL
        GROUP BY m.session_id, m.channel
    """).fetchall()
    for row in orphan_sessions:
        first = conn.execute(
            "SELECT content, sender_email FROM messages WHERE session_id = ? AND role = 'user' ORDER BY id ASC LIMIT 1",
            (row["session_id"],)
        ).fetchone()
        title = make_title(first["content"]) if first else "Conversation"
        conn.execute(
            "INSERT OR IGNORE INTO conversations (id, title, channel, customer_email, source, created_at, updated_at) VALUES (?, ?, ?, ?, 'user', ?, ?)",
            (row["session_id"], title, row["channel"], first["sender_email"] if first else None, row["created_at"], row["updated_at"])
        )
    conn.execute("UPDATE tickets SET updated_at = created_at WHERE updated_at IS NULL")

    conn.commit()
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
    row = conn.execute("SELECT id FROM conversations WHERE id = ?", (conv_id,)).fetchone()
    now = _now()
    if row:
        conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (now, conv_id))
    else:
        print("Creating conversation", conv_id, title_hint)
        conn.execute(
            "INSERT INTO conversations (id, title, channel, customer_email, source, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (conv_id, make_title(title_hint), channel, customer_email, source, now, now)
        )
    conn.commit()
    conn.close()


def list_conversations(channel: str = "chat", source: str = "user", search: str = ""):
    conn = get_conn()
    query = "SELECT * FROM conversations WHERE channel = ? AND source = ? AND COALESCE(deleted, 0) = 0"
    params = [channel, source]
    if search:
        query += " AND (LOWER(title) LIKE ? OR id IN (SELECT session_id FROM messages WHERE LOWER(content) LIKE ?))"
        like = f"%{search.strip().lower()}%"
        params += [like, like]
    query += " ORDER BY updated_at DESC"
    rows = conn.execute(query, params).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_conversation(conv_id: str):
    conn = get_conn()
    row = conn.execute("SELECT * FROM conversations WHERE id = ? AND COALESCE(deleted, 0) = 0", (conv_id,)).fetchone()
    conn.close()
    return dict(row) if row else None


def rename_conversation(conv_id: str, title: str):
    conn = get_conn()
    conn.execute("UPDATE conversations SET title = ? WHERE id = ?", (make_title(title, 80), conv_id))
    conn.commit()
    conn.close()


def delete_conversation(conv_id: str):
    """Hides the chat from the customer's list. Messages & tickets stay (the support team still needs them)."""
    conn = get_conn()
    conn.execute("UPDATE conversations SET deleted = 1 WHERE id = ?", (conv_id,))
    conn.commit()
    conn.close()


def get_conversation_messages(conv_id: str):
    conn = get_conn()
    rows = conn.execute(
        "SELECT id, role, content, meta, ticket_id, created_at FROM messages WHERE session_id = ? ORDER BY id ASC",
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
    cur = conn.execute(
        "INSERT INTO messages (session_id, channel, sender_email, role, content, created_at, meta, ticket_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, channel, sender_email, role, content, _now(), json.dumps(meta) if meta else None, ticket_id)
    )
    msg_id = cur.lastrowid
    conn.execute("UPDATE conversations SET updated_at = ? WHERE id = ?", (_now(), session_id))
    conn.commit()
    conn.close()
    return msg_id


def link_message_to_ticket(message_id: int, ticket_id: int):
    conn = get_conn()
    conn.execute("UPDATE messages SET ticket_id = ? WHERE id = ?", (ticket_id, message_id))
    conn.commit()
    conn.close()


def get_chat_history(session_id, limit=6):
    conn = get_conn()
    rows = conn.execute(
        "SELECT role, content FROM messages WHERE session_id = ? ORDER BY id DESC LIMIT ?",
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
        "SELECT * FROM tickets WHERE thread_id = ? AND status != 'Closed' ORDER BY id DESC LIMIT 1",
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
        """SELECT * FROM tickets WHERE LOWER(customer_email) = ? AND category = ? AND status != 'Closed'
           AND COALESCE(updated_at, created_at) >= ? ORDER BY id DESC""",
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
    cur = conn.execute("""
        INSERT INTO tickets (customer_email, channel, category, priority, team, action, status, summary, reason,
                             suggested_reply, thread_id, created_at, sentiment, updated_at, session_id)
        VALUES (?, ?, ?, ?, ?, ?, 'Open', ?, ?, ?, ?, ?, ?, ?, ?)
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
    ))
    ticket_id = cur.lastrowid
    conn.commit()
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
        "UPDATE tickets SET summary = ?, priority = ?, status = ?, updated_at = ? WHERE id = ?",
        (updated_summary, new_priority, new_status, _now(), ticket["id"])
    )
    conn.commit()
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
        "INSERT INTO ticket_events (ticket_id, event, detail, created_at) VALUES (?, ?, ?, ?)",
        (ticket_id, event, detail, _now())
    )
    conn.commit()
    conn.close()


def get_ticket_events(ticket_id: int):
    conn = get_conn()
    rows = conn.execute("SELECT * FROM ticket_events WHERE ticket_id = ? ORDER BY id ASC", (ticket_id,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def get_latest_ticket(customer_email: str = None, session_id: str = None):
    conn = get_conn()
    row = None
    if session_id:
        row = conn.execute("SELECT * FROM tickets WHERE thread_id = ? ORDER BY id DESC LIMIT 1", (session_id,)).fetchone()
    if not row and customer_email:
        clean_email = customer_email.strip().lower()
        if clean_email != ANONYMOUS_CHAT_EMAIL:
            row = conn.execute("SELECT * FROM tickets WHERE LOWER(customer_email) = ? ORDER BY id DESC LIMIT 1", (clean_email,)).fetchone()
    conn.close()
    return dict(row) if row else None


def get_ticket_messages(customer_email: str = None, thread_id: str = None, ticket_id: int = None):
    conn = get_conn()
    try:
        if ticket_id:
            rows = conn.execute(
                "SELECT role, content, created_at, meta FROM messages WHERE ticket_id = ? ORDER BY id ASC", (ticket_id,)
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        if thread_id:
            rows = conn.execute(
                "SELECT role, content, created_at, meta FROM messages WHERE session_id = ? ORDER BY id ASC", (thread_id,)
            ).fetchall()
            if rows:
                return [dict(r) for r in rows]
        if customer_email:
            clean_email = customer_email.strip().lower()
            rows = conn.execute(
                "SELECT role, content, created_at, meta FROM messages WHERE LOWER(sender_email) = ? ORDER BY id ASC", (clean_email,)
            ).fetchall()
            return [dict(r) for r in rows]
        return []
    finally:
        conn.close()


def get_ticket_status(ticket_id: int):
    conn = get_conn()
    row = conn.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,)).fetchone()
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
    conn.execute("UPDATE tickets SET status = ?, updated_at = ? WHERE id = ?", (status, _now(), ticket_id))
    conn.commit()
    conn.close()
    add_ticket_event(ticket_id, "status_changed", f"Status set to {status} by support agent")


# ---------------------------------------------------------------- simulated outbox

def queue_outbox(ticket_id, kind: str, recipient: str, subject: str, body: str):
    """kind: customer_email | team_notification | manager_alert | chat_reply"""
    conn = get_conn()
    conn.execute(
        "INSERT INTO outbox (ticket_id, kind, recipient, subject, body, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (ticket_id, kind, recipient, subject, body, _now())
    )
    conn.commit()
    conn.close()


def get_outbox(ticket_id: int = None, limit: int = 200):
    conn = get_conn()
    if ticket_id:
        rows = conn.execute("SELECT * FROM outbox WHERE ticket_id = ? ORDER BY id DESC", (ticket_id,)).fetchall()
    else:
        rows = conn.execute("SELECT * FROM outbox ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    return [dict(r) for r in rows]


def send_agent_reply(ticket_id: int, reply: str):
    """Support agent approves the suggested reply -> 'send' it on the ticket's channel, mark Pending."""
    ticket = get_ticket_status(ticket_id)
    if not ticket:
        raise ValueError(f"Ticket #{ticket_id} not found")
    conn = get_conn()
    conn.execute(
        "UPDATE tickets SET suggested_reply = ?, status = 'Pending', updated_at = ? WHERE id = ?",
        (reply, _now(), ticket_id)
    )
    conn.commit()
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
    total_user_msgs = conn.execute("SELECT COUNT(*) FROM messages WHERE role = 'user'").fetchone()[0]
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
