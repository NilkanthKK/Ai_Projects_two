"""LangGraph workflow that every chat / email / form message goes through.

    START -> agent --quick------> quick_reply -----------------------------------> finish -> END
                   |--kb_answer--> retrieve_kb -> llm_decide --needs ticket--> ticket -> finish
                   '--direct-------------------> llm_decide --no ticket------------------> finish

state.py         graph state (input / output / internal keys)
nodes/           one file per node
routing.py       conditional edges
builder.py       StateGraph (nodes + edges), `graph` without checkpointer, mermaid diagram
checkpointer.py  PostgresSaver per database, thread ids
runner.py        runs the graph for one message (LangSmith parent trace) - process_message()
"""
