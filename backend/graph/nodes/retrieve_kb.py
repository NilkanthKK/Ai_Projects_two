"""retrieve_kb node: finds the relevant help articles (only for the kb_answer route)."""
import os

import backend.engine.knowledge_base as kb  # kb.retriever read at call time (the eval can swap it)
from backend.graph.state import SupportState


def retrieve_kb(state: SupportState) -> dict:
    """Find the relevant help articles (previous user turn included so follow-ups work)."""
    user_text, prev_user = state["user_text"], state.get("prev_user_text", "")
    query = f"{prev_user}\n{user_text}" if prev_user and len(user_text) < 120 else user_text
    docs = kb.retriever.invoke(query)
    return {
        "context": "\n\n".join(f"[Source: {os.path.basename(d.metadata.get('source', ''))}]\n{d.page_content}" for d in docs),
        "retrieved_sources": list(dict.fromkeys(os.path.basename(d.metadata.get("source", "")) for d in docs)),
        "graph_path": ["retrieve_kb"],
    }
