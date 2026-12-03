"""Graph state: what the graph receives (input), returns (output) and keeps between nodes."""
from typing import Annotated, Optional, TypedDict

from backend.engine.schemas import AssistantDecision


class SupportInput(TypedDict, total=False):
    """What the graph receives (this is what LangSmith shows as the run's Input)."""
    input: str                      # the customer's message
    channel: str                    # chat | email | form
    sender_email: str
    session_id: str
    subject: Optional[str]
    thread_id: Optional[str]
    is_thread_reply: bool
    is_auto_reply_header: bool
    source: str
    user_msg_id: Optional[int]


class SupportOutput(TypedDict, total=False):
    """What the graph returns (this is what LangSmith shows as the run's Output)."""
    output: str                     # the reply sent to the customer
    route: str                      # what the router decided
    model: Optional[str]            # which LLM answered (None = no LLM needed)
    ticket_id: Optional[int]
    category: Optional[str]
    priority: Optional[str]
    team: Optional[str]
    action: Optional[str]
    graph_path: list
    result: dict                    # full decision (used by the API / UI / tests)


def _path_reducer(old: list, new: list) -> list:
    """Append node names; a new turn (starts with "router:") resets the list - the checkpointer keeps old state."""
    if new and str(new[0]).startswith("router:"):
        return list(new)
    return (old or []) + (new or [])


class SupportState(SupportInput, SupportOutput, total=False):
    user_text: str
    lang: str
    is_first_message: bool
    effective_thread_id: Optional[str]
    quick_kind: Optional[str]       # ignore | refuse | ticket_status | small_talk (route == "quick")
    route_reason: str
    history_str: str
    history: list                   # earlier messages [{"role", "content"}] -> separate user / AI messages
    prev_user_text: str
    context: str
    retrieved_sources: list
    decision: Optional[AssistantDecision]
    reply: Optional[str]
    graph_path: Annotated[list, _path_reducer]  # which nodes ran this turn (shown to the support team)
