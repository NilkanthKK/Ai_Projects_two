"""
Thin HTTP client used by the Streamlit frontend. The frontend never touches the DB or the AI directly.
Backend URL: env API_URL (default http://127.0.0.1:8000).
"""
import os
from urllib.parse import quote

import requests
from dotenv import load_dotenv

load_dotenv()

API_URL = os.getenv("API_URL", "http://127.0.0.1:8000").rstrip("/")
_session = requests.Session()


class BackendError(Exception):
    pass


def _request(method: str, path: str, timeout: float = 30, **kwargs):
    try:
        resp = _session.request(method, f"{API_URL}{path}", timeout=timeout, **kwargs)
    except requests.ConnectionError as e:
        raise BackendError(
            f"Backend is not running at {API_URL}. Start it with: uv run uvicorn api:app --port 8000"
        ) from e
    except requests.Timeout as e:
        raise BackendError("Backend took too long to respond. Please try again.") from e
    if resp.status_code >= 400:
        try:
            detail = resp.json().get("detail")
        except ValueError:
            detail = resp.text
        if isinstance(detail, list):  # FastAPI validation errors -> "email: Invalid email address"
            detail = "; ".join(f"{d.get('loc', ['', ''])[-1]}: {d.get('msg', '').replace('Value error, ', '')}" for d in detail)
        raise BackendError(f"{resp.status_code}: {detail}")
    return resp.json()


def _id(value) -> str:
    return quote(str(value), safe="")


# ---------------- health
def health():
    return _request("GET", "/health", timeout=3)


# ---------------- chat conversations
def list_conversations(search: str = ""):
    return _request("GET", "/conversations", params={"search": search})


def get_conversation(conv_id: str):
    return _request("GET", f"/conversations/{_id(conv_id)}")


def send_message(conv_id: str, text: str):
    return _request("POST", f"/conversations/{_id(conv_id)}/messages", json={"text": text})


def rename_conversation(conv_id: str, title: str):
    return _request("PATCH", f"/conversations/{_id(conv_id)}", json={"title": title})


def delete_conversation(conv_id: str):
    return _request("DELETE", f"/conversations/{_id(conv_id)}")


# ---------------- tickets
def list_tickets():
    return _request("GET", "/tickets")


def get_ticket(ticket_id: int):
    return _request("GET", f"/tickets/{int(ticket_id)}")


def update_ticket_status(ticket_id: int, status: str):
    return _request("PATCH", f"/tickets/{int(ticket_id)}/status", json={"status": status})


def send_ticket_reply(ticket_id: int, reply: str):
    return _request("POST", f"/tickets/{int(ticket_id)}/reply", json={"reply": reply})


def get_stats():
    return _request("GET", "/stats")


def get_outbox(limit: int = 100):
    return _request("GET", "/outbox", params={"limit": limit})


# ---------------- channels (AI calls -> long timeouts)
def process_sample_emails():
    return _request("POST", "/channels/emails/process-samples", timeout=900)


def process_sample_forms():
    return _request("POST", "/channels/forms/process-samples", timeout=900)


def process_email(sender: str, subject: str, body: str, message_id: str = "", in_reply_to: str = ""):
    return _request("POST", "/channels/email", timeout=180, json={
        "sender": sender, "subject": subject, "body": body, "message_id": message_id, "in_reply_to": in_reply_to,
    })


def process_form(email: str, subject: str, message: str):
    return _request("POST", "/channels/form", timeout=180, json={"email": email, "subject": subject, "message": message})


# ---------------- tests
def list_test_cases():
    return _request("GET", "/tests/cases")


def run_tests(ids=None, delay_sec: float = 0.0):
    return _request("POST", "/tests/run", timeout=3600, json={"ids": ids, "delay_sec": delay_sec})
