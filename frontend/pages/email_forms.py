import uuid
import pandas as pd
import streamlit as st

from frontend import api_client as api

st.markdown("### Automated Support Processing")
st.caption("Emails and contact forms follow exactly the same rules as chat. Replies are sent by (simulated) email.")
st.divider()

col1, col2 = st.columns(2)
result_columns = ["category", "priority", "create_ticket", "action", "team", "ticket_id", "merged", "summary"]

# EMAIL PROCESSOR
with col1:
    st.markdown("""
        <div class="content-card">
            <div style="font-size:30px;">📧</div>
            <h3>Email Processor</h3>
            <p>
                Process incoming .eml files, classify customer
                queries, identify priority and generate tickets.
            </p>
        </div>
    """, unsafe_allow_html=True)

    st.write("")
    if st.button("Process All Sample Emails", width="stretch", type="primary"):
        with st.spinner("Processing emails..."):
            try:
                email_res = api.process_sample_emails()
                st.success(f"Processed {len(email_res)} emails successfully!")
                if email_res:
                    email_df = pd.DataFrame(email_res)
                    available = [c for c in ["file"] + result_columns if c in email_df.columns]
                    st.dataframe(email_df[available], hide_index=True)
            except api.BackendError as e:
                st.error(f"Email processing failed: {e}")

# FORM PROCESSOR
with col2:
    st.markdown("""
        <div class="content-card">
            <div style="font-size:30px;">📝</div>
            <h3>Contact Form Processor</h3>
            <p>
                Process customer contact forms, classify requests,
                identify priority and automatically route tickets.
            </p>
        </div>
    """, unsafe_allow_html=True)

    st.write("")
    if st.button("Process All Sample Forms", width="stretch", type="primary"):
        with st.spinner("Processing forms..."):
            try:
                form_res = api.process_sample_forms()
                st.success(f"Processed {len(form_res)} forms successfully!")
                if form_res:
                    form_df = pd.DataFrame(form_res)
                    available = [c for c in ["form_id"] + result_columns if c in form_df.columns]
                    st.dataframe(form_df[available], hide_index=True)
            except api.BackendError as e:
                st.error(f"Form processing failed: {e}")

st.divider()

# Send one custom email / form (useful for demos)
st.markdown("### Simulate a new message")
with st.form("simulate_form", clear_on_submit=True):
    s1, s2 = st.columns(2)
    with s1:
        sim_channel = st.segmented_control("Channel", ["email", "form"], default="email")
        sim_email = st.text_input("Customer email", placeholder="customer@example.com")
        sim_reply_to = st.text_input("In-Reply-To (optional)", placeholder="<message-id of an earlier email>")
    with s2:
        sim_subject = st.text_input("Subject")
        sim_body = st.text_area("Message", height=140)
    sim_submit = st.form_submit_button("Process message", type="primary")

if sim_submit:
    if not (sim_email.strip() and sim_body.strip()):
        st.warning("Customer email and message are required.")
    else:
        with st.spinner("Processing..."):
            try:
                if sim_channel == "form":
                    res = api.process_form(sim_email.strip(), sim_subject or "(no subject)", sim_body)
                else:
                    res = api.process_email(
                        sender=sim_email.strip().lower(),
                        subject=sim_subject or "(no subject)",
                        body=sim_body,
                        message_id=f"<sim.{uuid.uuid4().hex[:8]}@acmecloud.local>",
                        in_reply_to=sim_reply_to.strip(),
                    )
                st.success(f"Action: {res['action']} | Category: {res.get('category')} | Ticket: {res.get('ticket_id') or '—'}")
                st.markdown(res.get("reply") or "")
                st.caption(f"Why: {res.get('reason')}")
            except api.BackendError as e:
                st.error(f"Processing failed: {e}")

st.divider()
st.markdown("### Outbox (simulated emails & team notifications)")
outbox = api.get_outbox(limit=100)
if outbox:
    st.dataframe(
        pd.DataFrame(outbox)[["id", "created_at", "kind", "recipient", "ticket_id", "subject", "body"]],
        hide_index=True
    )
else:
    st.caption("Nothing sent yet.")
