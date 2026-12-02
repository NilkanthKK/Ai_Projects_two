"""Graph nodes - one file per node.

agent        saves the message, loads history, and ROUTES (only the needed nodes run, and only they show in LangSmith):
               1. no LLM: auto-reply header / prompt injection / ticket status / "hi", "thanks" -> quick
               2. no LLM: a team must act and the help articles add nothing (charged twice, hacked, wants a human,
                  outage, legal threat, data lost) -> direct
               3. otherwise a small fast LLM picks kb_answer vs direct (any failure -> kb_answer, the safe default)
quick_reply  answers the rules-only cases from templates / the DB (ignore, refuse, ticket status, small talk)
retrieve_kb  help articles - ONLY for kb_answer
llm_decide   one structured LLM call + the deterministic TASK.md business rules
ticket       create a ticket or merge into an existing one - ONLY when a team must act
finish       build the customer reply, save it, simulate the outgoing email
"""
from backend.graph.nodes.agent import agent
from backend.graph.nodes.finish import finish
from backend.graph.nodes.llm_decide import llm_decide
from backend.graph.nodes.quick_reply import quick_reply
from backend.graph.nodes.retrieve_kb import retrieve_kb
from backend.graph.nodes.ticket import ticket

__all__ = ["agent", "quick_reply", "retrieve_kb", "llm_decide", "ticket", "finish"]
