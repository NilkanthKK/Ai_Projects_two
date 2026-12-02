"""
Frontend (Streamlit). Talks to the backend API only.

    uv run streamlit run app.py          # frontend  -> http://localhost:8501
    uv run uvicorn api:app --port 8000   # backend   -> http://127.0.0.1:8000/docs
"""
import streamlit as st

from frontend import api_client
from frontend.ui_components import apply_theme

# PAGE CONFIGURATION
st.set_page_config(
    page_title="Acme Cloud | AI Support",
    page_icon="☁️",
    layout="wide",
    initial_sidebar_state="expanded"
)

apply_theme()

try:
    api_client.health()
except api_client.BackendError as e:
    st.error(str(e), title="Backend not reachable", icon=":material/cloud_off:")
    st.code("uv run uvicorn api:app --host 127.0.0.1 --port 8000 --reload", language="bash")
    st.button("Retry", type="primary")
    st.stop()

# Pages (chat input can only be pinned to the bottom like Claude on its own page, not inside tabs)
pages = [
    st.Page("frontend/pages/chat.py", title="Customer Chat", icon=":material/chat:", default=True),
    st.Page("frontend/pages/email_forms.py", title="Email & Form Processor", icon=":material/mail:"),
    st.Page("frontend/pages/dashboard.py", title="Support Dashboard", icon=":material/support_agent:"),
    st.Page("frontend/pages/test_cases.py", title="Test Cases Runner", icon=":material/science:"),
]

st.navigation(pages, position="top").run()
