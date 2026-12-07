"""Jev (Gemini Decisions API): the router's kb_answer / direct decision as calibrated yes/no questions.

Jev does not write text. It answers typed questions with numbers in one call:
  NoulQuestion  -> .noul  = probability of "yes" (0.01 - 0.99)
  ScoreQuestion -> .score = expected rubric level (0 .. len(criteria)-1)
The Groq LLM still writes every reply (agent node). If Jev is off or fails, route_with_jev returns None and the
router falls back to the Groq router (route_with_llm), then to kb_answer - same as before Jev.
"""
import os
import time
from typing import Optional

from langsmith import traceable

JEV_MODEL = os.getenv("JEV_MODEL", "models/gemini-decision-1")
JEV_THRESHOLD = float(os.getenv("JEV_THRESHOLD", "0.5"))
ROUTER_ENGINE = os.getenv("ROUTER_ENGINE", "jev").strip().lower()   # jev = Jev first | llm = Groq router only
JEV_TIMEOUT_MS = int(os.getenv("JEV_TIMEOUT_MS", "8000"))

_client = None
_questions = None


def set_jev(model: str = None, threshold: float = None, engine: str = None):
    """Change Jev model / threshold / router engine at runtime (used by eval/run_eval.py)."""
    global JEV_MODEL, JEV_THRESHOLD, ROUTER_ENGINE
    if model:
        JEV_MODEL = model
    if threshold is not None:
        JEV_THRESHOLD = float(threshold)
    if engine:
        ROUTER_ENGINE = engine.strip().lower()


def _record(resp=None, latency_ms: float = 0.0, error: str = None):
    """Tokens + latency of one Jev call into the shared usage tracker (never breaks routing)."""
    try:
        from backend.engine.llm import record_usage
        um = (getattr(resp, "usage", None) or getattr(resp, "usage_metadata", None)) if resp is not None else None
        get = (lambda k: (um.get(k) if isinstance(um, dict) else getattr(um, k, None))) if um else (lambda k: None)
        record_usage("jev", JEV_MODEL, latency_ms=latency_ms,
                     input_tokens=get("total_input_tokens") or get("input_tokens") or 0,
                     output_tokens=get("total_output_tokens") or get("output_tokens") or 0, error=error)
    except Exception:
        pass


def _get_client():
    """One client for the whole app (created on first use)."""
    global _client
    if _client is None:
        from google import genai
        _client = genai.Client(http_options={
            "api_version": "v1beta",
            "timeout": JEV_TIMEOUT_MS,
            "retry_options": {"attempts": 1},   # no SDK retries: on failure the Groq router answers instead
        })
    return _client


def _get_questions() -> dict:
    """The 4 questions sent to Jev with every message (keys come back in response.answers)."""
    global _questions
    if _questions is None:
        from google.genai.decisions import NoulQuestion, ScoreQuestion
        _questions = {
            "needs_kb": NoulQuestion(instructions=(
                "Does answering the LATEST customer message need facts from the company's help articles "
                "(how-to steps, pricing, plans, GST, invoices, refunds, payment-failed steps, discounts, enterprise, "
                "2FA, password reset, login, errors, storage limits, file upload, team members, account settings, "
                "data security), or is it a follow-up question about any of these?")),
            "team_must_act": NoulQuestion(instructions=(
                "Must a human support team simply take action on the LATEST customer message "
                "(charged twice, account hacked or unknown login, service outage, customer asks for a human, "
                "angry complaint or legal threat, data lost)?")),
            "off_topic": NoulQuestion(instructions=(
                "Is the LATEST customer message unrelated to the cloud storage company's product (e.g. cricket, "
                "weather), or only about the conversation itself (e.g. 'what is my name?', 'my name is Rahul')?")),
            "urgency": ScoreQuestion(
                instructions="How urgent is the LATEST customer message for the support team?",
                criteria=["Low: general question, no harm if answered later",
                          "Medium: something is not working for the customer",
                          "High: money lost, security risk, outage or data loss"]),
        }
    return _questions


@traceable(name="jev_router", run_type="chain")
def route_with_jev(text: str, history_str: str = "") -> tuple[Optional[str], str]:
    """Returns (route, why). route is "kb_answer" / "direct", or None when Jev is not available
    (no key / error / timeout) -> the caller uses the Groq router instead."""
    if not (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")):
        return None, "Jev skipped (GOOGLE_API_KEY not set)."
    try:
        recent = "\n".join((history_str or "").splitlines()[-4:])   # last few lines are enough context
        t0 = time.perf_counter()
        resp = _get_client().decisions.create(
            model=JEV_MODEL,
            input=f"Recent chat:\n{recent or '(none)'}\n\nLatest customer message:\n{text}",
            questions=_get_questions(),
        )
        _record(resp, (time.perf_counter() - t0) * 1000)
        a = resp.answers or {}
        needs_kb, act, off = a["needs_kb"].noul, a["team_must_act"].noul, a["off_topic"].noul
        scores = (f"needs_kb={needs_kb:.2f} team_must_act={act:.2f} off_topic={off:.2f} "
                  f"urgency={a['urgency'].score:.1f}/2")
        if needs_kb >= JEV_THRESHOLD:
            route = "kb_answer"     # help articles needed -> always load them (a ticket can still be created later)
        elif act >= JEV_THRESHOLD or off >= JEV_THRESHOLD:
            route = "direct"        # a team must act / off-topic / chat memory -> skip the KB search
        else:
            route = "kb_answer"     # unsure -> safe default (same as the Groq router prompt)
        return route, f"Jev ({JEV_MODEL.split('/')[-1]}): {scores}"
    except Exception as e:
        _record(error=f"{type(e).__name__}: {str(e)[:120]}")
        return None, f"Jev failed ({type(e).__name__}: {str(e)[:120]})."
