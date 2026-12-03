"""Builds the StateGraph (nodes + edges)."""
from langgraph.graph import END, START, StateGraph

from backend.graph.nodes import agent, finish, quick_reply, retrieve_kb, router, ticket
from backend.graph.routing import ROUTER_ROUTES, route_after_agent, route_from_router
from backend.graph.state import SupportInput, SupportOutput, SupportState


def build_builder() -> StateGraph:
    g = StateGraph(SupportState, input_schema=SupportInput, output_schema=SupportOutput)
    for name, fn in [("router", router), ("quick_reply", quick_reply), ("retrieve_kb", retrieve_kb),
                     ("agent", agent), ("ticket", ticket), ("finish", finish)]:
        g.add_node(name, fn)
    g.add_edge(START, "router")
    g.add_conditional_edges("router", route_from_router, list(ROUTER_ROUTES.values()))
    g.add_edge("quick_reply", "finish")
    g.add_edge("retrieve_kb", "agent")
    g.add_conditional_edges("agent", route_after_agent, ["ticket", "finish"])
    g.add_edge("ticket", "finish")
    g.add_edge("finish", END)
    return g


# Without a checkpointer: for LangGraph Studio (`langgraph dev` attaches its own) and the mermaid diagram
graph = build_builder().compile()


def graph_mermaid() -> str:
    return graph.get_graph().draw_mermaid()
