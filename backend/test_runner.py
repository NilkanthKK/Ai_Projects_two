"""
Model evaluation from one command: the 40 questions of eval/questions.json on every model in EVAL_MODELS,
then the table (accuracy, latency, tokens, cost) and the failed questions.

    uv run python -m backend.test_runner                     # all 40 questions, all models
    uv run python -m backend.test_runner K01 T02 CP01        # only these question ids
    uv run python -m backend.test_runner --limit 20          # balanced 20-question subset
    uv run python -m backend.test_runner --resume eval/results/20261208_1152   # continue a stopped run
    uv run python -m backend.test_runner --old               # old check: data/test_cases.json (42 cases)
    uv run python -m backend.test_runner --old C01 E02       # old check, selected cases

Reports: eval/results/<time>/agent__<model>.json = {"summary": {...}, "rows": [{"case": ..., "outcome": ...}]}.
Runs on a fresh test database (POSTGRES_TEST_DB) so the real support_db is never touched.
"""
import os
import sys
import json
import time
import uuid

from backend.database import use_database, get_all_tickets, TEST_DB_NAME
from backend.graph.runner import process_message
from backend.channels import parse_eml_file, process_form, load_forms

TEST_CASES_FILE = "./data/test_cases.json"


def load_cases(path: str = TEST_CASES_FILE):
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f).get("cases", [])


def _norm(v):
    return (v or "").lower().replace(" ", "").replace("/", "")


def evaluate(expected: dict, actual: dict) -> dict:
    """Field-by-field check. Expected None = any value is fine."""
    checks = {}
    exp_ticket = expected.get("create_ticket")
    checks["create_ticket"] = exp_ticket is None or bool(exp_ticket) == bool(actual.get("create_ticket"))
    for field in ("category", "team", "priority", "action"):
        exp = expected.get(field)
        checks[field] = exp is None or _norm(exp) == _norm(actual.get(field))
    return checks


def run_case(case: dict, run_id: str, forms_by_id: dict):
    channel = case.get("channel")
    if channel == "chat":
        session_id = f"test_{run_id}_{case.get('session_id', case['id'])}"
        actual = None
        for m in case.get("messages", []):
            actual = process_message(m, session_id=session_id, channel="chat", source="test")
        return actual
    if channel == "email":
        fpath = os.path.join("./data", case.get("file", ""))
        if not os.path.exists(fpath):
            raise FileNotFoundError(fpath)
        return parse_eml_file(fpath, source="test")
    if channel == "form":
        item = forms_by_id.get(case.get("form_id"))
        if not item:
            raise KeyError(f"Form {case.get('form_id')} not found")
        return process_form(item, source="test")
    raise ValueError(f"Unknown channel {channel}")


def run_tests(cases, delay_sec: float = 0.0, progress_cb=None, db_name: str = TEST_DB_NAME):
    """Returns (rows, tickets_in_test_db). progress_cb(index, total, case_id) is optional."""
    forms_by_id = {f["id"]: f for f in load_forms()}
    run_id = uuid.uuid4().hex[:6]
    rows = []
    with use_database(db_name, fresh=True):
        for idx, case in enumerate(cases):
            cid = case.get("id")
            exp = case.get("expected", {})
            if progress_cb:
                progress_cb(idx, len(cases), cid)
            try:
                actual = run_case(case, run_id, forms_by_id) or {}
                checks = evaluate(exp, actual)
                passed = all(checks.values())
                llm_down = (actual.get("reason") or "").startswith("AI engine unavailable")
                rows.append({
                    "ID": cid,
                    "Channel": case.get("channel"),
                    "Status": "⚠️ Error" if llm_down else ("✅ Pass" if passed else "❌ Fail"),
                    "Failed fields": ", ".join(k for k, ok in checks.items() if not ok),
                    "Ticket (Exp/Act)": f"{exp.get('create_ticket')} / {actual.get('create_ticket')}",
                    "Category (Exp/Act)": f"{exp.get('category')} / {actual.get('category')}",
                    "Team (Exp/Act)": f"{exp.get('team')} / {actual.get('team')}",
                    "Priority (Exp/Act)": f"{exp.get('priority')} / {actual.get('priority')}",
                    "Action (Exp/Act)": f"{exp.get('action')} / {actual.get('action')}",
                    "Ticket #": actual.get("ticket_id"),
                    "Reply": (actual.get("reply") or "")[:200],
                    "Reason": actual.get("reason", ""),
                    "Notes": exp.get("notes", ""),
                })
            except Exception as ex:
                rows.append({
                    "ID": cid, "Channel": case.get("channel"), "Status": "⚠️ Error",
                    "Failed fields": "error", "Reason": f"{type(ex).__name__}: {ex}", "Notes": exp.get("notes", ""),
                })
            if delay_sec > 0 and idx < len(cases) - 1:
                time.sleep(delay_sec)
        tickets = get_all_tickets()
    return rows, tickets


# Models compared by `uv run python -m backend.test_runner` (edit this list to add / remove models).
# "@low" = reasoning_effort low (gpt-oss only): fewer output tokens.
EVAL_MODELS = [
    "openai/gpt-oss-120b",
    "openai/gpt-oss-120b@low",
    "openai/gpt-oss-20b",
    "qwen/qwen3.8-27b",
]
EVAL_DEFAULT_ARGS = ["--no-judge", "--delay", "1"]   # no LLM judge (pass % does not need it), 1 s between cases


def run_model_eval(argv: list):
    """eval/questions.json (40 cases) on every model in EVAL_MODELS, then the summary table + failures.
    Reports: eval/results/<time>/agent__<model>.json  ({"summary": ..., "rows": [{"case", "outcome"}]})."""
    from eval import summary
    extra = ["--ids", *argv] if argv and not argv[0].startswith("-") else argv   # bare ids -> --ids K01 T02
    sys.argv = ["eval.summary", "--failures", "--run", "--stage", "agent", "--models", ",".join(EVAL_MODELS),
                *EVAL_DEFAULT_ARGS, *extra]
    summary.main()


def run_legacy(ids: list):
    """Old mode: data/test_cases.json (42 cases) on the production model, pass/fail per field."""
    all_cases = load_cases()
    wanted = set(ids)
    selected = [c for c in all_cases if not wanted or c["id"] in wanted]
    results, test_tickets = run_tests(selected, progress_cb=lambda i, n, cid: print(f"[{i + 1}/{n}] {cid}...", flush=True))
    print()
    for r in results:
        line = f"{r['Status']}  {r['ID']:<4} {r.get('Ticket (Exp/Act)', ''):<14} {r.get('Category (Exp/Act)', ''):<26} " \
               f"{r.get('Team (Exp/Act)', ''):<18} {r.get('Priority (Exp/Act)', ''):<16} {r.get('Action (Exp/Act)', '')}"
        print(line)
        if r["Status"] != "✅ Pass":
            print(f"        failed: {r.get('Failed fields')} | reason: {r.get('Reason', '')[:160]}")
    passed = sum(1 for r in results if r["Status"] == "✅ Pass")
    print(f"\nPassed {passed}/{len(results)} | tickets in test DB: {len(test_tickets)}")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    args = sys.argv[1:]
    if args[:1] == ["--old"]:
        run_legacy(args[1:])
    else:
        run_model_eval(args)
