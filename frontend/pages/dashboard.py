import pandas as pd
import streamlit as st

from frontend import api_client as api
from frontend.ui_components import render_team_message, metric_cards

tickets = api.list_tickets()
stats = api.get_stats()

total_tickets = len(tickets)
open_tickets = sum(1 for t in tickets if t.get("status") == "Open")
pending_tickets = sum(1 for t in tickets if t.get("status") == "Pending")
closed_tickets = sum(1 for t in tickets if t.get("status") == "Closed")

st.markdown("### Support Overview")
st.caption("Monitor customer queries and support ticket performance.")
st.divider()

# KPI CARDS
answered = stats["solved_by_ai"] + stats["tickets_or_updates"] + stats["status_checks"]
solved_pct = f"{(stats['solved_by_ai'] / answered * 100):.0f}%" if answered else "—"
metric_cards([
    ("Customer Messages", stats["customer_messages"], "💬"),
    (f"Solved by AI ({solved_pct})", stats["solved_by_ai"], "⚡"),
    ("Total Tickets", total_tickets, "🎫"),
    ("Open Tickets", open_tickets, "📂"),
    ("Pending Tickets", pending_tickets, "⏳"),
    ("Closed Tickets", closed_tickets, "✅"),
])
st.caption(f"Ignored (spam / out-of-office): {stats['ignored']} · Status checks answered: {stats['status_checks']}")
st.write("")

# TICKET TABLE
st.markdown("### Ticket Management")
if not tickets:
    st.info("No tickets created yet. Start a customer chat or process sample emails and forms.")
    st.stop()

df = pd.DataFrame(tickets)
f1, f2, f3, f4 = st.columns(4)
with f1:
    status_filter = st.selectbox("Filter Status", ["All", "Open", "Pending", "Closed"])
with f2:
    channel_filter = st.selectbox("Filter Channel", ["All"] + sorted(df["channel"].dropna().unique().tolist()))
with f3:
    cat_filter = st.selectbox("Filter Category", ["All"] + sorted(df["category"].dropna().unique().tolist()))
with f4:
    team_filter = st.selectbox("Filter Team", ["All"] + sorted(df["team"].dropna().unique().tolist()))

filtered_df = df.copy()
if status_filter != "All":
    filtered_df = filtered_df[filtered_df["status"] == status_filter]
if channel_filter != "All":
    filtered_df = filtered_df[filtered_df["channel"].str.lower() == channel_filter.lower()]
if cat_filter != "All":
    filtered_df = filtered_df[filtered_df["category"] == cat_filter]
if team_filter != "All":
    filtered_df = filtered_df[filtered_df["team"] == team_filter]

st.caption(f"Showing {len(filtered_df)} of {total_tickets} tickets")
display_columns = ["id", "channel", "customer_email", "category", "priority", "team", "action", "status", "summary", "updated_at"]
st.dataframe(filtered_df[[c for c in display_columns if c in filtered_df.columns]], hide_index=True)
st.divider()

# TICKET DETAILS
st.markdown("### Manage Ticket")
if filtered_df.empty:
    st.info("No tickets found for the selected filters.")
    st.stop()

selected_id = int(st.selectbox("Select Ticket ID", filtered_df["id"].tolist()))
detail = api.get_ticket(selected_id)
ticket = detail["ticket"]

c1, c2, c3, c4 = st.columns(4)
c1.metric("Ticket ID", f"#{ticket['id']}")
c2.metric("Priority", ticket.get("priority") or "N/A")
c3.metric("Status", ticket.get("status") or "N/A")
c4.metric("Sentiment", ticket.get("sentiment") or "N/A")

st.divider()
info_col, why_col = st.columns(2)
with info_col:
    st.markdown("**Customer Information**")
    st.write(f"Customer: {ticket.get('customer_email', 'N/A')}")
    st.write(f"Channel: {ticket.get('channel', 'N/A')}")
    st.write(f"Assigned Team: {ticket.get('team', 'N/A')}")
    st.write(f"Category: {ticket.get('category', 'N/A')}")
    st.write(f"Action: {ticket.get('action', 'N/A')}")
with why_col:
    st.markdown("**AI Decision Reason**")
    st.info(ticket.get("reason") or "No reason available.")
    st.markdown("**Ticket Summary**")
    st.write(ticket.get("summary") or "No summary available.")
st.divider()

st.markdown("**Conversation History**")
if detail["messages"]:
    with st.container(height=380):
        for cm in detail["messages"]:
            render_team_message("user" if cm.get("role") == "user" else "assistant", cm.get("content") or "", cm.get("meta"))
else:
    st.caption("No historical messages stored for this ticket.")

hist_col, out_col = st.columns(2)
with hist_col:
    with st.expander("Ticket timeline"):
        for ev in detail["events"]:
            st.markdown(f"`{ev['created_at'].replace('T', ' ')}` **{ev['event']}** — {ev['detail']}")
with out_col:
    with st.expander("Sent emails / notifications"):
        for ob in detail["outbox"]:
            st.markdown(f"`{ob['created_at'].replace('T', ' ')}` **{ob['kind']}** → {ob['recipient']}")
            st.caption(ob["subject"])
st.divider()

# Suggested reply
edited_reply = st.text_area(
    "Suggested Reply",
    value=ticket.get("suggested_reply") or "",
    height=130,
    key=f"reply_{selected_id}"
)

b1, b2, b3 = st.columns([2, 2, 1], vertical_alignment="bottom")
with b1:
    if st.button("✅ Approve & Send Reply", width="stretch", type="primary", disabled=not edited_reply.strip()):
        try:
            api.send_ticket_reply(selected_id, edited_reply.strip())
            st.toast(f"Reply sent on ticket #{selected_id} and marked Pending")
            st.rerun()
        except api.BackendError as e:
            st.error(str(e))
with b2:
    status_options = ["Open", "Pending", "Closed"]
    current_status = ticket.get("status", "Open")
    new_status = st.selectbox(
        "Change Status",
        status_options,
        index=status_options.index(current_status) if current_status in status_options else 0,
        key=f"status_{selected_id}"
    )
with b3:
    if st.button("💾 Update", width="stretch"):
        try:
            api.update_ticket_status(selected_id, new_status)
            st.toast("Ticket status updated!")
            st.rerun()
        except api.BackendError as e:
            st.error(str(e))
