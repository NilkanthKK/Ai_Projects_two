"""Builds the StateGraph (nodes + edges)."""
from langgraph.graph import END, START, StateGraph

from backend.graph.nodes import agent, finish, llm_decide, quick_reply, retrieve_kb, ticket
from backend.graph.routing import AGENT_ROUTES, route_after_llm, route_from_agent
from backend.graph.state import SupportInput, SupportOutput, SupportState


def build_builder() -> StateGraph:
    g = StateGraph(SupportState, input_schema=SupportInput, output_schema=SupportOutput)
    for name, fn in [("agent", agent), ("quick_reply", quick_reply), ("retrieve_kb", retrieve_kb),
                     ("llm_decide", llm_decide), ("ticket", ticket), ("finish", finish)]:
        g.add_node(name, fn)
    g.add_edge(START, "agent")
    g.add_conditional_edges("agent", route_from_agent, list(AGENT_ROUTES.values()))
    g.add_edge("quick_reply", "finish")
    g.add_edge("retrieve_kb", "llm_decide")
    g.add_conditional_edges("llm_decide", route_after_llm, ["ticket", "finish"])
    g.add_edge("ticket", "finish")
    g.add_edge("finish", END)
    return g


# Without a checkpointer: for LangGraph Studio (`langgraph dev` attaches its own) and the mermaid diagram
graph = build_builder().compile()


def graph_mermaid() -> str:
    return graph.get_graph().draw_mermaid()
