"""Groq LLMs: main decision model (with fallback chain) and the small router model."""
import os
import re
import time
from typing import Optional

from langchain_core.utils.json import parse_json_markdown
from langchain_groq import ChatGroq

from backend.engine.prompts import ROUTER_PROMPT
from backend.engine.schemas import AssistantDecision, RouteDecision


def _make_llm(model: str):
    # Plain ChatGroq in JSON mode, parsed by us (parse_structured). with_structured_output() would wrap it in a
    # RunnableSequence(ChatGroq | PydanticOutputParser), which shows up as extra runs in LangSmith.
    # "openai/gpt-oss-20b@low" = same model with reasoning_effort=low (fewer reasoning tokens).
    name, _, effort = model.partition("@")
    extra = {"reasoning_effort": effort} if effort else {}
    return ChatGroq(
        api_key=os.getenv("GROQ_API_KEY"),
        model_name=name,
        **extra,
        temperature=0,  # same input -> same decision, whichever model is configured
        max_retries=0,  # retries / fallback are handled in invoke_llm
    ).bind(response_format={"type": "json_object"})


def parse_structured(schema, message):
    """JSON text of an AIMessage -> pydantic object (raises on bad JSON -> the caller retries)."""
    return schema.model_validate(parse_json_markdown(message.content))


# ------------------------------------------------------------------ usage tracker (read by eval/run_eval.py)
# Every model call appends one dict: role, model, tokens, latency. The app never reads it; the eval clears it
# before a case (reset_usage) and collects it after (pop_usage). Kept small so it can't grow without bound.
USAGE: list = []
_USAGE_MAX = 500


def record_usage(role: str, model: str, message=None, latency_ms: float = 0.0, retries: int = 0,
                 sleep_sec: float = 0.0, input_tokens: int = None, output_tokens: int = None, error: str = None):
    """Store tokens + latency of one model call (tokens from AIMessage.usage_metadata / response_metadata)."""
    if message is not None and input_tokens is None:
        um = getattr(message, "usage_metadata", None) or {}
        tu = (getattr(message, "response_metadata", None) or {}).get("token_usage") or {}
        input_tokens = um.get("input_tokens", tu.get("prompt_tokens"))
        output_tokens = um.get("output_tokens", tu.get("completion_tokens"))
    if len(USAGE) >= _USAGE_MAX:
        del USAGE[: len(USAGE) - _USAGE_MAX + 1]
    USAGE.append({"role": role, "model": model, "input_tokens": int(input_tokens or 0),
                  "output_tokens": int(output_tokens or 0), "latency_ms": round(latency_ms, 1),
                  "retries": retries, "sleep_sec": round(sleep_sec, 2), "error": error})


def reset_usage():
    USAGE.clear()


def pop_usage() -> list:
    out = list(USAGE)
    USAGE.clear()
    return out


# Model chain: the primary model answers; if it is rate-limited (e.g. Groq daily token limit) or keeps failing,
# the next model takes over so the customer still gets an answer.
PRIMARY_MODEL = os.getenv("GROQ_MODEL_NAME", "openai/gpt-oss-120b")
FALLBACK_MODELS = [m.strip() for m in os.getenv("GROQ_FALLBACK_MODELS", "openai/gpt-oss-20b").split(",") if m.strip()]
MODEL_CHAIN = list(dict.fromkeys([PRIMARY_MODEL] + FALLBACK_MODELS))
LLMS = [(m, _make_llm(m)) for m in MODEL_CHAIN]
llm = LLMS[0][1]


def set_model_chain(models: list[str]):
    """Replace the agent model chain at runtime (the eval uses a one-model chain so no fallback can answer)."""
    global MODEL_CHAIN, LLMS, llm
    MODEL_CHAIN = list(dict.fromkeys(m for m in models if m))
    LLMS = [(m, _make_llm(m)) for m in MODEL_CHAIN]
    llm = LLMS[0][1]


ROUTER_MODEL = os.getenv("ROUTER_MODEL", "openai/gpt-oss-20b")  # small + fast; only says kb_answer / direct
ROUTER_LLM_ENABLED = os.getenv("ROUTER_LLM", "on").lower() not in ("off", "0", "false", "no")
_router_llm = None


def set_router_model(name: str, enabled: bool = True):
    """Switch the Groq router model at runtime (next call builds a new client)."""
    global ROUTER_MODEL, ROUTER_LLM_ENABLED, _router_llm
    ROUTER_MODEL, ROUTER_LLM_ENABLED, _router_llm = name, enabled, None


def route_with_llm(text: str, history_str: str = "") -> tuple[Optional[str], str]:
    """Small fast LLM decides kb_answer vs direct. Returns (None, why) when it is off or fails -> caller uses kb_answer."""
    global _router_llm
    if not ROUTER_LLM_ENABLED:
        return None, "Router LLM disabled."
    try:
        if _router_llm is None:
            extra = {"reasoning_effort": "low"} if "gpt-oss" in ROUTER_MODEL else {}
            _router_llm = ChatGroq(api_key=os.getenv("GROQ_API_KEY"), model_name=ROUTER_MODEL, temperature=0,
                                   max_retries=1, timeout=8, **extra
                                   ).bind(response_format={"type": "json_object"})
        recent = "\n".join((history_str or "").splitlines()[-4:])
        t0 = time.perf_counter()
        msg = _router_llm.invoke(
            [("system", ROUTER_PROMPT), ("human", f"Recent chat:\n{recent or '(none)'}\n\nLatest message:\n{text}")])
        record_usage("router", ROUTER_MODEL, msg, (time.perf_counter() - t0) * 1000)
        d = parse_structured(RouteDecision, msg)
        route = (d.route or "").strip().lower()
        return (route if route in ("kb_answer", "direct") else None), (d.reason or "").strip()
    except Exception as e:
        record_usage("router", ROUTER_MODEL, error=f"{type(e).__name__}: {str(e)[:120]}")
        return None, f"Router LLM failed ({type(e).__name__})."


# Longest Groq rate-limit wait (seconds) before switching to the next model. Short for live chat; the eval raises it
# so a model under test waits instead of failing (the wait is subtracted from its latency).
MAX_RATE_WAIT_SEC = 20.0


class _SkipModel(Exception):
    """This model can't answer right now (long rate limit) -> try the next model in the chain."""


def _invoke_one(client, messages, attempts: int = 3, model: str = ""):
    last_err = None
    slept = 0.0
    for attempt in range(attempts):
        t0 = time.perf_counter()
        try:
            msg = client.invoke(messages)
            record_usage("agent", model, msg, (time.perf_counter() - t0) * 1000, retries=attempt, sleep_sec=slept)
            return parse_structured(AssistantDecision, msg)
        except Exception as e:
            last_err = e
            record_usage("agent", model, latency_ms=(time.perf_counter() - t0) * 1000, retries=attempt,
                         error=f"{type(e).__name__}: {str(e)[:160]}")
            err_str = str(e).lower()
            is_rate_limit = "429" in err_str or "rate_limit" in err_str or "rate limit" in err_str
            # \b401\b: a rate-limit message like "Used 7401 tokens" must not count as an auth error
            if not is_rate_limit and ("api_key" in err_str or re.search(r"\b401\b", err_str)
                                      or "authentication" in err_str):
                raise
            if "404" in err_str or "model_not_found" in err_str or "decommissioned" in err_str:
                raise _SkipModel(f"model not available: {e}") from e  # retrying won't help
            if is_rate_limit:
                # Groq says e.g. "try again in 1m20.5s" or "try again in 850ms"
                m = re.search(r"try again in (?:(\d+)m(?!s))?([\d\.]+)(ms|s)", err_str)
                wait = (int(m.group(1) or 0) * 60 + float(m.group(2)) / (1000 if m.group(3) == "ms" else 1)) if m else 5.0
                if wait > MAX_RATE_WAIT_SEC:
                    # e.g. daily token limit -> don't freeze the chat, switch to the next model
                    raise _SkipModel(f"rate limit, retry after {wait:.0f}s") from e
                time.sleep(wait + 0.5)
                slept += wait + 0.5
            else:
                # bad JSON / validation / network hiccup -> short backoff, then retry the same model
                time.sleep(1.0 * (attempt + 1))
                slept += 1.0 * (attempt + 1)
    raise _SkipModel(f"failed after {attempts} attempts: {last_err}") from last_err


def invoke_llm(messages):
    """Returns (decision, model_name). Walks the model chain until one model answers."""
    errors = []
    for model, client in LLMS:
        try:
            return _invoke_one(client, messages, model=model), model
        except _SkipModel as e:
            errors.append(f"{model}: {e}")
    raise RuntimeError("All LLM models failed -> " + " | ".join(errors))
