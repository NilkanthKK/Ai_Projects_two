import pandas as pd
import streamlit as st

from frontend import api_client as api

st.markdown("### Automated Test Suite Runner")
st.caption("Runs data/test_cases.json on the backend, on a separate fresh PostgreSQL test database. "
           "Your real tickets are not touched.")
st.divider()

all_cases = api.list_test_cases()
st.write(f"Loaded **{len(all_cases)} test cases** from `test_cases.json`.")

col_t1, col_t2 = st.columns([2, 1])
with col_t1:
    run_filter = st.selectbox(
        "Filter Test Cases to Run",
        ["All", "Chat", "Email", "Form"] + [c.get("id") for c in all_cases]
    )
with col_t2:
    delay_sec = st.number_input("Delay between tests (sec)", min_value=0.0, max_value=5.0, value=0.5, step=0.5)

if run_filter == "All":
    cases_to_run = all_cases
elif run_filter in ("Chat", "Email", "Form"):
    cases_to_run = [c for c in all_cases if c.get("channel") == run_filter.lower()]
else:
    cases_to_run = [c for c in all_cases if c.get("id") == run_filter]
st.caption("Email/form threading and duplicate checks depend on earlier cases, so run the whole channel for those. "
           "A full run uses ~150k LLM tokens.")

if st.button("▶️ Run Selected Test Cases", type="primary", width="stretch"):
    with st.spinner(f"Running {len(cases_to_run)} test cases on the backend... this can take a few minutes."):
        try:
            test_results = api.run_tests([c["id"] for c in cases_to_run], delay_sec=delay_sec)
        except api.BackendError as e:
            st.error(f"Test run failed: {e}")
            st.stop()
    passed_count = sum(1 for r in test_results if r["Status"] == "✅ Pass")
    st.metric("Test Score", f"{passed_count} / {len(cases_to_run)} Passed",
              f"{(passed_count / len(cases_to_run)) * 100:.1f}%")
    st.dataframe(pd.DataFrame(test_results), hide_index=True)
