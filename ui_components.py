import json
import streamlit as st

# DARK THEME CSS (same look as before + chat input pinned at the bottom like Claude)
THEME_CSS = """
<style>

/* ================= MAIN APP ================= */

.stApp,
[data-testid="stAppViewContainer"],
[data-testid="stHeader"] {
    background: #0e1117 !important;
    color: #e5e7eb !important;
}

.block-container {
    padding-top: 2.5rem;
    padding-bottom: 2rem;
}

/* ================= SIDEBAR ================= */

[data-testid="stSidebar"],
[data-testid="stSidebar"] > div {
    background: #151922 !important;
}

[data-testid="stSidebar"] {
    border-right: 1px solid #292f3a;
}

[data-testid="stSidebar"] * {
    color: #e5e7eb !important;
}

.brand {
    font-size: 23px;
    font-weight: 800;
    color: #ffffff !important;
}

.brand-sub {
    color: #8994a6 !important;
    font-size: 11px;
    letter-spacing: 1px;
}

/* Chat list items: left aligned, one line, like Claude's sidebar */
[data-testid="stSidebar"] .stButton > button {
    justify-content: flex-start !important;
    text-align: left !important;
    min-height: 36px;
}

[data-testid="stSidebar"] .stButton > button p {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}

/* ================= HEADINGS ================= */

h1, h2, h3, h4 {
    color: #f9fafb !important;
}

p {
    color: #cbd5e1;
}

/* ================= METRIC CARDS ================= */

.metric-card {
    background: #191e28;
    border: 1px solid #2b3240;
    border-radius: 9px;
    padding: 17px;
    min-height: 115px;
}

.metric-icon {
    font-size: 21px;
    margin-bottom: 7px;
}

.metric-label {
    color: #9ca3af !important;
    font-size: 13px;
}

.metric-value {
    color: #ffffff !important;
    font-size: 28px;
    font-weight: 750;
    margin-top: 5px;
}

/* ================= CONTENT CARDS ================= */

.content-card {
    background: #191e28;
    border: 1px solid #2b3240;
    border-radius: 9px;
    padding: 18px;
    min-height: 175px;
}

.content-card h3 {
    color: #ffffff !important;
    font-size: 19px;
}

.content-card p {
    color: #9ca3af !important;
    font-size: 13px;
}

/* ================= BUTTONS ================= */

.stButton > button {
    background: #222936 !important;
    color: #ffffff !important;
    border: 1px solid #374151 !important;
    border-radius: 7px !important;
    font-weight: 600;
    min-height: 40px;
}

.stButton > button:hover {
    background: #303b4d !important;
    border-color: #3b82f6 !important;
    color: #ffffff !important;
}

.stButton > button[kind="primary"] {
    background: #2563eb !important;
    color: #ffffff !important;
    border: 1px solid #2563eb !important;
}

.stButton > button[kind="primary"]:hover {
    background: #1d4ed8 !important;
}

/* ================= INPUT FIELDS ================= */

.stTextInput input,
.stTextArea textarea {
    background: #191e28 !important;
    color: #ffffff !important;
    border: 1px solid #374151 !important;
    border-radius: 7px !important;
}

.stTextInput input::placeholder,
.stTextArea textarea::placeholder {
    color: #8994a6 !important;
}

.stSelectbox [data-baseweb="select"] {
    background: #191e28 !important;
    border-radius: 7px !important;
}

.stSelectbox [data-baseweb="select"] * {
    color: #ffffff !important;
}

[data-baseweb="popover"],
[data-baseweb="menu"] {
    background: #191e28 !important;
}

[data-baseweb="menu"] * {
    color: #ffffff !important;
}

/* ================= CHAT ================= */

[data-testid="stChatMessage"] {
    background: transparent !important;
    padding: 6px 4px;
    margin-bottom: 4px;
}

/* User messages get a bubble, like Claude */
[data-testid="stChatMessage"]:has([data-testid="stChatMessageAvatarUser"]) {
    background: #1f2533 !important;
    border-radius: 12px !important;
}

/* Bottom bar that holds the pinned chat input */
[data-testid="stBottom"],
[data-testid="stBottom"] > div,
[data-testid="stBottomBlockContainer"] {
    background: #0e1117 !important;
}

[data-testid="stChatInput"] {
    background: #191e28 !important;
    border: 1px solid #374151 !important;
    border-radius: 14px !important;
}

[data-testid="stChatInput"] textarea {
    color: #ffffff !important;
}

/* ================= MISC ================= */

[data-testid="stDataFrame"] {
    border: 1px solid #2b3240;
    border-radius: 8px;
}

[data-testid="stAlert"] {
    border-radius: 8px;
}

hr {
    border-color: #2b3240 !important;
}

footer {
    visibility: hidden;
}

</style>
"""


def apply_theme():
    st.markdown(THEME_CSS, unsafe_allow_html=True)


def render_chat_message(role: str, content: str, meta: dict = None):
    """Customer view: just the message, no internal decision details."""
    meta = meta or {}
    avatar = "👩‍💼" if meta.get("by") == "agent" else None
    with st.chat_message(role, avatar=avatar):
        st.markdown(content)
        if meta.get("by") == "agent":
            st.caption("Reply from our support team")


def decision_caption(meta: dict) -> str:
    """Internal one-line explanation of the AI decision (support team only)."""
    if not meta:
        return ""
    if meta.get("by") == "agent":
        return f"👩‍💼 Sent by support agent on ticket #{meta.get('ticket_id')}"
    sources = ", ".join(meta.get("sources") or []) or "None"
    caption = (f"**Action:** `{meta.get('action')}` | **Category:** `{meta.get('category') or 'N/A'}` | "
               f"**Sentiment:** `{meta.get('sentiment') or 'N/A'}` | **Sources:** `{sources}`")
    if meta.get("ticket_id"):
        verb = "updated" if meta.get("merged") else "created"
        caption += f" | 🎫 **Ticket #{meta['ticket_id']}** {verb} ({meta.get('team')} - {meta.get('priority')})"
    return caption


def render_team_message(role: str, content: str, meta=None):
    """Support-team view: message + AI decision + reason."""
    if isinstance(meta, str):
        meta = json.loads(meta) if meta else {}
    meta = meta or {}
    avatar = "👩‍💼" if meta.get("by") == "agent" else None
    with st.chat_message(role, avatar=avatar):
        st.markdown(content)
        cap = decision_caption(meta)
        if cap:
            st.caption(cap)
        if meta.get("reason") and meta.get("by") != "agent":
            st.caption(f"Why: {meta['reason']}")
        if meta.get("graph_path"):
            st.caption("LangGraph path: " + " → ".join(meta["graph_path"]))


def metric_cards(metrics):
    cols = st.columns(len(metrics))
    for col, (label, value, icon) in zip(cols, metrics):
        with col:
            st.markdown(f"""
                <div class="metric-card">
                    <div class="metric-icon">{icon}</div>
                    <div class="metric-label">{label}</div>
                    <div class="metric-value">{value}</div>
                </div>
            """, unsafe_allow_html=True)
