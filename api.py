"""
Backend API (FastAPI). Owns the database, the AI engine and the background chat workers.

    uv run uvicorn api:app --host 127.0.0.1 --port 8000 --reload

Interactive docs: http://127.0.0.1:8000/docs
"""
from contextlib import asynccontextmanager
from typing import Optional, List

import re

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, field_validator

from backend.database import (
    init_db,
    get_conversation,
    get_conversation_messages,
    list_conversations,
    rename_conversation,
    delete_conversation,
    get_all_tickets,
    get_ticket_status,
    get_ticket_messages,
    get_ticket_events,
    update_ticket_status,
    send_agent_reply,
    get_outbox,
    get_stats,
)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    from backend.graph.checkpointer import init_checkpointer
    init_checkpointer()  # LangGraph checkpoint tables in the same PostgreSQL database
    yield


app = FastAPI(title="Acme Cloud AI Support API", version="1.0.0", lifespan=lifespan)

# Heavy modules (embeddings, vector DB, LLM) load once, after the DB is ready
from backend import chat_worker  # noqa: E402
from backend.channels import process_all_emails, process_all_forms, process_email, process_form  # noqa: E402
from backend.test_runner import load_cases, run_tests  # noqa: E402


# ------------------------------------------------------------------ schemas

EMAIL_RE = re.compile(r"^[^@\s<>]+@[^@\s<>]+\.[a-zA-Z]{2,}$")
MAX_MESSAGE_CHARS = 4000   # keeps one message well inside the LLM token budget


def _clean_text(v: str) -> str:
    v = (v or "").strip()
    if not v:
        raise ValueError("Message cannot be empty")
    return v


def _clean_email(v: str) -> str:
    v = (v or "").strip().lower()
    if not EMAIL_RE.match(v):
        raise ValueError("Invalid email address")
    return v


class ChatMessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    sender_email: str = "user@chat.com"

    _text = field_validator("text")(_clean_text)
    _email = field_validator("sender_email")(_clean_email)


class RenameIn(BaseModel):
    title: str = Field(min_length=1, max_length=120)


class StatusIn(BaseModel):
    status: str = Field(pattern="^(Open|Pending|Closed)$")


class ReplyIn(BaseModel):
    reply: str = Field(min_length=1)


class EmailIn(BaseModel):
    sender: str
    subject: str = Field(default="(no subject)", max_length=300)
    body: str = Field(max_length=MAX_MESSAGE_CHARS)
    message_id: str = ""
    in_reply_to: str = ""

    _sender = field_validator("sender")(_clean_email)
    _body = field_validator("body")(_clean_text)


class FormIn(BaseModel):
    email: str
    subject: str = Field(default="(no subject)", max_length=300)
    message: str = Field(max_length=MAX_MESSAGE_CHARS)

    _email = field_validator("email")(_clean_email)
    _message = field_validator("message")(_clean_text)


class TestRunIn(BaseModel):
    ids: Optional[List[str]] = None
    delay_sec: float = 0.0


def _with_pending(conv: dict) -> dict:
    conv["pending"] = chat_worker.is_pending(conv["id"])
    return conv


# ------------------------------------------------------------------ health

@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/graph")
def api_graph():
    """The LangGraph workflow every message goes through (Mermaid diagram)."""
    from backend.graph.builder import graph_mermaid
    return {"mermaid": graph_mermaid()}


# ------------------------------------------------------------------ chat conversations

@app.get("/conversations")
def api_list_conversations(search: str = ""):
    return [_with_pending(c) for c in list_conversations(channel="chat", source="user", search=search)]


@app.get("/conversations/{conv_id}")
def api_get_conversation(conv_id: str):
    conv = get_conversation(conv_id)
    print("conv----------------", conv)
    if not conv:
        # A new chat that has no messages yet
        return {"conversation": None, "messages": [], "pending": chat_worker.is_pending(conv_id),
                "step": chat_worker.current_step(conv_id)}
    return {"conversation": conv, "messages": get_conversation_messages(conv_id), "pending": chat_worker.is_pending(conv_id),
            "step": chat_worker.current_step(conv_id)}


@app.post("/conversations/{conv_id}/messages", status_code=202)
def api_send_message(conv_id: str, body: ChatMessageIn):
    print("------------------------", body)
    """Saves the message and answers it in the background. Poll GET /conversations/{id} for the reply."""
    if chat_worker.is_pending(conv_id):
        raise HTTPException(409, "The assistant is still answering the previous message in this chat.")
    chat_worker.submit_chat_message(conv_id, body.text.strip(), sender_email=body.sender_email)
    return {"conversation_id": conv_id, "pending": True}


@app.patch("/conversations/{conv_id}")
def api_rename_conversation(conv_id: str, body: RenameIn):
    if not get_conversation(conv_id):
        raise HTTPException(404, "Conversation not found")
    rename_conversation(conv_id, body.title)
    return get_conversation(conv_id)


@app.delete("/conversations/{conv_id}")
def api_delete_conversation(conv_id: str):
    if chat_worker.is_pending(conv_id):
        raise HTTPException(409, "Wait until the assistant finishes answering before deleting this chat.")
    conv = get_conversation(conv_id) or {}
    delete_conversation(conv_id)
    from backend.graph.checkpointer import delete_thread_state
    # also drop the LangGraph checkpoint of this chat (same thread_id as when it was written)
    delete_thread_state(conv.get("channel") or "chat", conv.get("customer_email"), conv_id)
    return {"deleted": conv_id}


# ------------------------------------------------------------------ tickets (support team)

@app.get("/tickets")
def api_list_tickets():
    return get_all_tickets()


@app.get("/tickets/{ticket_id}")
def api_get_ticket(ticket_id: int):
    ticket = get_ticket_status(ticket_id)
    if not ticket:
        raise HTTPException(404, "Ticket not found")
    # Forms share one session per sender -> use ticket-linked messages; chat/email -> whole thread
    if ticket.get("channel") == "form":
        messages = get_ticket_messages(ticket_id=ticket_id, customer_email=ticket.get("customer_email"))
    else:
        messages = get_ticket_messages(customer_email=ticket.get("customer_email"),
                                       thread_id=ticket.get("session_id") or ticket.get("thread_id"))
    return {
        "ticket": ticket,
        "messages": messages,
        "events": get_ticket_events(ticket_id),
        "outbox": get_outbox(ticket_id=ticket_id),
    }


@app.patch("/tickets/{ticket_id}/status")
def api_update_status(ticket_id: int, body: StatusIn):
    if not get_ticket_status(ticket_id):
        raise HTTPException(404, "Ticket not found")
    update_ticket_status(ticket_id, body.status)
    return get_ticket_status(ticket_id)


@app.post("/tickets/{ticket_id}/reply")
def api_send_reply(ticket_id: int, body: ReplyIn):
    if not get_ticket_status(ticket_id):
        raise HTTPException(404, "Ticket not found")
    send_agent_reply(ticket_id, body.reply.strip())
    return get_ticket_status(ticket_id)


@app.get("/stats")
def api_stats():
    return get_stats()


@app.get("/outbox")
def api_outbox(limit: int = 100):
    return get_outbox(limit=limit)


# ------------------------------------------------------------------ email & form channels

@app.post("/channels/emails/process-samples")
def api_process_sample_emails():
    return process_all_emails()


@app.post("/channels/forms/process-samples")
def api_process_sample_forms():
    return process_all_forms()


@app.post("/channels/email")
def api_process_email(body: EmailIn):
    return process_email(sender=body.sender.strip().lower(), subject=body.subject, body=body.body,
                         message_id=body.message_id, in_reply_to=body.in_reply_to.strip())


@app.post("/channels/form")
def api_process_form(body: FormIn):
    return process_form({"email": body.email, "subject": body.subject, "message": body.message})


# ------------------------------------------------------------------ test cases

@app.get("/tests/cases")
def api_test_cases():
    return load_cases()


@app.post("/tests/run")
def api_run_tests(body: TestRunIn):
    """Runs on a fresh test database (real data untouched). Can take several minutes."""
    cases = load_cases()
    if body.ids:
        wanted = set(body.ids)
        cases = [c for c in cases if c["id"] in wanted]
    rows, _ = run_tests(cases, delay_sec=body.delay_sec)
    return rows
