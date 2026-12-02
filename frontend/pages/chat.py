import uuid
import streamlit as st

from frontend import api_client as api
from frontend.ui_components import render_chat_message

SUGGESTIONS = [
    "How do I reset my password?",
    "How much is the Pro plan?",
    "How long does a UPI refund take?",
    "What does error 429 mean?",
]


# ================= CONVERSATION STATE (Claude-style chats) =================

def new_chat_id() -> str:
    return "chat_" + uuid.uuid4().hex[:10]


def start_new_chat():
    """New chat = new empty conversation. The backend saves it on the first message."""
    st.session_state.current_chat_id = new_chat_id()
    print("st.session_state.current_chat_id",st.session_state.current_chat_id)
    if "c" in st.query_params:
        del st.query_params["c"]


def open_chat(conv_id: str):
    st.session_state.current_chat_id = conv_id
    st.query_params["c"] = conv_id


def send_message(conv_id: str, text: str):
    """Backend saves the message and answers in the background (keeps working if the user switches chats)."""
    try:
        api.send_message(conv_id, text)
        st.query_params["c"] = conv_id
    except api.BackendError as e:
        st.session_state.chat_error = str(e)


def use_suggestion(conv_id: str):
    text = st.session_state.get(f"suggest_{conv_id}")
    if text:
        send_message(conv_id, text)


@st.dialog("Rename chat")
def rename_dialog(conv_id: str, current_title: str):
    new_title = st.text_input("Chat name", value=current_title, max_chars=80)
    c1, c2 = st.columns(2)
    if c1.button("Cancel", width="stretch"):
        st.rerun()
    if c2.button("Save", type="primary", width="stretch", disabled=not new_title.strip()):
        try:
            api.rename_conversation(conv_id, new_title.strip())
        except api.BackendError as e:
            st.error(str(e))
            st.stop()
        st.rerun()


if "current_chat_id" not in st.session_state:
    # Reopen the chat from the URL (?c=...) so a page refresh keeps the same conversation
    url_chat = st.query_params.get("c")
    if url_chat and api.get_conversation(url_chat)["conversation"]:
        st.session_state.current_chat_id = url_chat
    else:
        start_new_chat()

current_id = st.session_state.current_chat_id

# ================= SIDEBAR: chat list =================
with st.sidebar:
    st.markdown("""
        <div style="padding:10px 0 20px 0;">
            <div class="brand">☁️ ACME CLOUD</div>
            <div class="brand-sub">AI SUPPORT PLATFORM</div>
        </div>
    """, unsafe_allow_html=True)

    st.button(":material/edit_square: New chat", width="stretch", type="primary", on_click=start_new_chat)

    search = st.text_input(
        "Search chats",
        key="chat_search",
        placeholder="Search chats...",
        label_visibility="collapsed"
    )

    st.caption("Recents")
    conversations = api.list_conversations(search=search)
    if not conversations:
        st.caption("No saved chats yet." if not search else "No chats match your search.")

    for conv in conversations:
        is_active = conv["id"] == current_id
        title = conv["title"] or "Conversation"
        col_title, col_menu = st.columns([6, 1], vertical_alignment="center", gap="xxsmall")
        with col_title:
            st.button(
                f"⏳ {title}" if conv["pending"] else title,
                key=f"conv_{conv['id']}",
                width="stretch",
                type="primary" if is_active else "tertiary",
                on_click=open_chat,
                args=(conv["id"],),
            )
        with col_menu:
            choice = st.menu_button(
                "",
                ["Rename", "Delete"],
                key=f"menu_{conv['id']}",
                icon=":material/more_horiz:",
                type="tertiary",
                format_func=lambda o: {"Rename": ":material/edit: Rename", "Delete": ":material/delete: Delete"}[o],
            )
        if choice == "Rename":
            rename_dialog(conv["id"], title)
        elif choice == "Delete":
            try:
                api.delete_conversation(conv["id"])
                if conv["id"] == current_id:
                    start_new_chat()
                st.rerun()
            except api.BackendError as e:
                st.toast(str(e))

# ================= MAIN: conversation =================
data = api.get_conversation(current_id)
pending_at_load = data["pending"]

if st.session_state.get("chat_error"):
    st.error(st.session_state.pop("chat_error"))


@st.fragment(run_every=1.0 if pending_at_load else None)
def conversation_view():
    """Polls the backend only while an answer is being generated for this chat."""
    view = api.get_conversation(current_id) if pending_at_load else data
    if pending_at_load and not view["pending"]:
        st.rerun()  # answer is ready -> full rerun (re-enables input, refreshes chat list/title)

    for msg in view["messages"]:
        render_chat_message(msg["role"], msg["content"], msg.get("meta"))

    if view["pending"]:
        with st.chat_message("assistant"):
            st.markdown(f":shimmer[{view.get('step') or 'Thinking…'}]")


if data["conversation"]:
    st.markdown(f"#### {data['conversation']['title']}")

if not data["messages"] and not pending_at_load:
    # Empty new chat. Kept OUTSIDE the fragment: a widget inside a fragment only reruns the fragment,
    # so clicking a suggestion there would not refresh the page (looked frozen until a manual refresh).
    st.write("")
    st.write("")
    st.markdown("## ☁️ How can I help you today?")
    st.caption("Ask about plans, billing, your account or the API. You can write in English or Hinglish.")
    st.pills(
        "Suggestions",
        SUGGESTIONS,
        key=f"suggest_{current_id}",
        label_visibility="collapsed",
        on_change=use_suggestion,
        args=(current_id,),
    )
else:
    conversation_view()

# Pinned to the bottom of the page (like Claude)
prompt = st.chat_input(
    "Message Acme Cloud Support...",
    key="chat_prompt",
    max_chars=4000,
    disabled=pending_at_load,
)
if prompt and prompt.strip():
    send_message(current_id, prompt.strip())
    st.rerun()
