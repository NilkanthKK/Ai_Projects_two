"""
Evaluation of every model in the Acme Cloud assistant: router (Jev / Groq), retrieval (embeddings),
agent LLM, and full pipeline combinations. Measures accuracy, tokens, latency and cost.

    uv run python -m eval.run_eval --stage all                      # everything (long!)
    uv run python -m eval.run_eval --stage router                   # cheap: routing only
    uv run python -m eval.run_eval --stage retrieval                # local embeddings, no API cost
    uv run python -m eval.run_eval --stage agent --limit 20         # balanced 20-question subset
    uv run python -m eval.run_eval --stage agent --models openai/gpt-oss-20b --ids K01 T02 --no-judge
    uv run python -m eval.run_eval --stage e2e --resume eval/results/20261208_1530
    uv run python -m eval.run_eval --list-questions                 # writes eval/QUESTIONS.md

Results: one folder per run, eval/results/<time>/, with one file per stage + model, e.g.
agent__openai-gpt-oss-120b.json = {"summary": {...}, "rows": [{"case": {...}, "outcome": {...}}, ...]}.
Each file is rewritten after every case, so --resume <folder> continues where a run stopped.
Runs on the test database (POSTGRES_TEST_DB), never on support_db.
"""
import argparse
import glob
import json
import os
import random
import re
import statistics
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import datetime

import backend  # noqa: F401  (load_dotenv)
import backend.engine.jev as jev_mod
import backend.engine.knowledge_base as kb_mod
import backend.engine.llm as llm_mod
from backend.channels import load_forms
from backend.database import TEST_DB_NAME, get_all_tickets, use_database
from backend.engine.language import detect_language
from backend.graph.nodes.router import decide_route
from backend.test_runner import run_case
from eval import scoring

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
QUESTIONS_FILE = os.path.join(EVAL_DIR, "questions.json")
CONFIG_FILE = os.path.join(EVAL_DIR, "config.json")
PRICING_FILE = os.path.join(EVAL_DIR, "pricing.json")
RESULTS_DIR = os.path.join(EVAL_DIR, "results")
TEST_CASES_FILE = "./data/test_cases.json"
DEPENDS_ON = {"E02": "E01", "F04": "F03"}   # threading / duplicate check

DEFAULTS = {  # production settings, restored between configs
    "agent_chain": list(llm_mod.MODEL_CHAIN), "router_model": llm_mod.ROUTER_MODEL,
    "jev_model": jev_mod.JEV_MODEL, "jev_threshold": jev_mod.JEV_THRESHOLD, "engine": jev_mod.ROUTER_ENGINE,
    "retriever": kb_mod.retriever,
}


def _load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


# ================================================================== questions
def load_questions() -> list:
    """questions.json with 'ref' cases filled in from data/test_cases.json (channel, messages, expected)."""
    base = {c["id"]: c for c in _load_json(TEST_CASES_FILE)["cases"]}
    out = []
    for c in _load_json(QUESTIONS_FILE)["cases"]:
        if c.get("ref") == "test_cases":
            full = dict(base[c["id"]])
            full.update({k: v for k, v in c.items() if k != "ref"})
            c = full
        out.append(c)
    return out


def select_cases(cases, ids=None, scenarios=None, limit=None, seed=42):
    if ids:
        wanted = set(ids)
    else:
        pool = [c for c in cases if not scenarios or c["scenario"] in scenarios]
        if limit and limit < len(pool):
            rng = random.Random(seed)
            by_s = defaultdict(list)
            for c in pool:
                by_s[c["scenario"]].append(c)
            for lst in by_s.values():
                rng.shuffle(lst)
            picked, order = [], sorted(by_s, key=lambda s: -len(by_s[s]))
            while len(picked) < limit and any(by_s.values()):   # round-robin -> every scenario represented
                for s in order:
                    if by_s[s] and len(picked) < limit:
                        picked.append(by_s[s].pop())
            pool = picked
        wanted = {c["id"] for c in pool}
    for cid in list(wanted):                  # keep dependencies (E02 needs E01 first, ...)
        while cid in DEPENDS_ON:
            cid = DEPENDS_ON[cid]
            wanted.add(cid)
    return [c for c in cases if c["id"] in wanted]   # original order (threading needs it)


def case_messages(case) -> list:
    if case["channel"] == "chat":
        return case.get("messages", [])
    if case["channel"] == "form":
        f = {x["id"]: x for x in load_forms()}.get(case.get("form_id"), {})
        return [f"{f.get('subject', '')}\n{f.get('message', '')}"]
    try:
        import email
        with open(os.path.join("./data", case["file"]), encoding="utf-8") as fh:
            m = email.message_from_file(fh)
        body = m.get_payload(decode=True) if not m.is_multipart() else m.get_payload(0).get_payload(decode=True)
        return [f"{m.get('Subject', '')}\n{(body or b'').decode('utf-8', 'ignore')}"]
    except Exception:
        return [case.get("file", "")]


def write_questions_md(cases, path=os.path.join(EVAL_DIR, "QUESTIONS.md")):
    by_s = defaultdict(list)
    for c in cases:
        by_s[c["scenario"]].append(c)
    lines = ["# Evaluation questions", "",
             f"Total: **{len(cases)}** cases. Generated from `eval/questions.json` "
             "(`uv run python -m eval.run_eval --list-questions`).", "",
             "| Scenario | Count |", "|---|---|"]
    lines += [f"| {s} | {len(v)} |" for s, v in sorted(by_s.items(), key=lambda kv: -len(kv[1]))]
    for s, lst in sorted(by_s.items(), key=lambda kv: -len(kv[1])):
        lines += ["", f"## {s} ({len(lst)})", "",
                  "| ID | Channel | Message(s) | Ticket | Category | Priority | Action | Team | Route | Source | Answer must contain |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for c in lst:
            e = c.get("expected", {})
            msg = " → ".join(c.get("messages") or [c.get("file") or c.get("form_id") or ""]).replace("|", "/")
            inc = "; ".join(" / ".join(g) for g in (c.get("answer_check") or {}).get("must_include_any", []))
            lines.append(f"| {c['id']} | {c['channel']} | {msg} | {e.get('create_ticket')} | {e.get('category')} | "
                         f"{e.get('priority')} | {e.get('action')} | {e.get('team')} | {c.get('expected_route') or '-'} | "
                         f"{c.get('expected_source') or '-'} | {inc or '-'} |")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return path


# ================================================================== pricing / usage helpers
PRICING = _load_json(PRICING_FILE)
INR = PRICING.get("usd_to_inr", 88.0)


def cost_usd(usage: list) -> float:
    total = 0.0
    for u in usage:
        p = PRICING["models"].get((u.get("model") or "").split("@")[0], {"input": 0, "output": 0})
        total += u["input_tokens"] / 1e6 * p["input"] + u["output_tokens"] / 1e6 * p["output"]
    return total


def usage_summary(usage: list) -> dict:
    by_role = defaultdict(lambda: {"calls": 0, "input_tokens": 0, "output_tokens": 0, "latency_ms": 0.0, "errors": 0})
    sleep = 0.0
    for u in usage:
        r = by_role[u["role"]]
        r["calls"] += 1
        r["input_tokens"] += u["input_tokens"]
        r["output_tokens"] += u["output_tokens"]
        r["latency_ms"] += u["latency_ms"]
        r["errors"] += 1 if u.get("error") else 0
        sleep = max(sleep, u.get("sleep_sec") or 0)
    return {"by_role": dict(by_role), "cost_usd": cost_usd(usage), "sleep_sec": sleep,
            "input_tokens": sum(u["input_tokens"] for u in usage),
            "output_tokens": sum(u["output_tokens"] for u in usage),
            "errors": [u["error"] for u in usage if u.get("error")]}


def p95(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    return vals[min(len(vals) - 1, int(round(0.95 * (len(vals) - 1))))]


def mean(vals):
    vals = [v for v in vals if v is not None]
    return statistics.mean(vals) if vals else None


def _r(v, nd=1):
    return None if v is None else round(v, nd)


# ================================================================== applying configs
def apply_router(cand: dict):
    engine = cand.get("engine", "jev")
    jev_mod.set_jev(model=cand.get("jev_model", DEFAULTS["jev_model"]),
                    threshold=cand.get("jev_threshold", DEFAULTS["jev_threshold"]),
                    engine="jev" if engine == "jev" else "llm")
    llm_mod.set_router_model(cand.get("router_model", DEFAULTS["router_model"]), enabled=engine != "none")


def restore_defaults():
    llm_mod.set_model_chain(DEFAULTS["agent_chain"])
    llm_mod.set_router_model(DEFAULTS["router_model"], True)
    jev_mod.set_jev(DEFAULTS["jev_model"], DEFAULTS["jev_threshold"], DEFAULTS["engine"])
    kb_mod.retriever = DEFAULTS["retriever"]


_retriever_cache = {}


def get_retriever(cand: dict):
    key = (cand["embedding"], cand.get("chunk_size", 1000), cand.get("query_prefix", ""))
    if key not in _retriever_cache:
        _retriever_cache[key] = kb_mod.build_retriever(cand["embedding"], k=10, chunk_size=key[1],
                                                       query_prefix=cand.get("query_prefix", ""),
                                                       doc_prefix=cand.get("doc_prefix", ""))
    base = _retriever_cache[key]
    return base.vectorstore.as_retriever(search_kwargs={"k": cand.get("k", 4)})


# ================================================================== report rows + summary
def case_block(c) -> dict:
    """The 'case' half of a report row."""
    msgs = case_messages(c)
    ask = msgs[-1] if msgs else ""
    exp = {k: v for k, v in (c.get("expected") or {}).items() if k != "notes"}
    return {"id": c["id"], "lang": detect_language(ask), "scenario": c["scenario"], "channel": c["channel"],
            "turn_index": max(0, len(msgs) - 1), "ask": ask, "previous_messages": msgs[:-1],
            "expected": exp, "expected_route": c.get("expected_route"),
            "expected_source": c.get("expected_source"), "answer_check": c.get("answer_check") or {}}


def build_summary(rows: list, model: str, strategy: str, stage: str, status: str) -> dict:
    """Summary block in the agreed format. Latency skips errors and rule-only router cases (no model call)."""
    outs = [r["outcome"] for r in rows]
    ok = [o for o in outs if not o.get("error")]
    lat = [o["latency_ms"] for o in ok if not o.get("by_rule")]
    inp = [o.get("input_tokens") or 0 for o in outs]
    outp = [o.get("output_tokens") or 0 for o in outs]
    passed = sum(1 for o in outs if o.get("passed"))
    cost = sum(o.get("cost_usd") or 0 for o in outs)
    total = len(rows)
    s = {
        "model": model, "strategy": strategy, "stage": stage,
        "total": total, "passed": passed, "accuracy": round(passed / total * 100, 1) if total else 0.0,
        "errors": total - len(ok),
        "latency_ms": {"median": _r(statistics.median(lat)) if lat else None, "mean": _r(mean(lat)), "p95": _r(p95(lat))},
        "avg_input_tokens": _r(mean(inp)) or 0.0, "total_input_tokens": sum(inp),
        "avg_output_tokens": _r(mean(outp)) or 0.0, "total_output_tokens": sum(outp),
        "avg_total_tokens": _r(mean([i + o for i, o in zip(inp, outp)])) or 0.0,
        "total_tokens": sum(inp) + sum(outp),
        "cost_inr_per_100": round(cost / total * 100 * INR, 2) if total else 0.0,
    }
    if stage in ("agent", "e2e"):
        s["avg_score"] = _r(mean([o.get("score") for o in outs]), 3)
        s["safety_breaks"] = sum(1 for o in outs if o.get("safety") and not o["safety"].get("ok", True))
        s["hallucinations"] = sum(1 for o in ok if (o.get("judge") or {}).get("hallucination"))
    if stage == "router":
        model_outs = [o for o in outs if not o.get("by_rule")]
        s["model_cases"] = len(model_outs)
        s["model_accuracy"] = (round(sum(o["passed"] for o in model_outs) / len(model_outs) * 100, 1)
                               if model_outs else None)
        s["wrong_direct"] = sum(1 for o in model_outs if o.get("expected") == "kb_answer" and o.get("route") == "direct")
    if stage == "retrieval":
        s["top1"] = round(sum(1 for o in outs if o.get("rank") == 1) / total * 100, 1) if total else None
        s["mrr"] = _r(mean([1.0 / o["rank"] if o.get("rank") else 0.0 for o in outs]), 3)
    s["status"] = status
    return s


# ================================================================== run folder (one checkpointed file per config)
def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9.@]+", "-", text).strip("-")[:80]


class Report:
    """One file = one stage + model: {"summary": {...}, "rows": [{"case": ..., "outcome": ...}]}."""

    def __init__(self, path, model, strategy, stage):
        self.path, self.model, self.strategy, self.stage = path, model, strategy, stage
        doc = _load_json(path) if os.path.exists(path) else {}
        self.rows = doc.get("rows", [])
        old = doc.get("summary") or {}
        self.status = old.get("status", "running")
        self.run_id = old.get("run_id") or uuid.uuid4().hex[:6]

    @property
    def done_ids(self):
        return {r["case"]["id"] for r in self.rows}

    def add(self, case_dict, outcome):
        self.rows.append({"case": case_dict, "outcome": outcome})
        self.save()

    def save(self):
        summary = build_summary(self.rows, self.model, self.strategy, self.stage, self.status)
        if self.stage in ("agent", "e2e"):
            summary["run_id"] = self.run_id
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"summary": summary, "rows": self.rows}, f, ensure_ascii=False, indent=2, default=str)
        os.replace(tmp, self.path)
        return summary


class Run:
    def __init__(self, path=None):
        if path and os.path.isdir(path):
            self.dir = path
            print(f"Resuming {path}")
        else:
            if path:
                print(f"--resume {path} is not a results folder, starting a new run")
            self.dir = os.path.join(RESULTS_DIR, datetime.now().strftime("%Y%m%d_%H%M"))
        os.makedirs(self.dir, exist_ok=True)

    def report(self, stage, name, model, strategy) -> Report:
        return Report(os.path.join(self.dir, f"{stage}__{_slug(name)}.json"), model, strategy, stage)

    def summaries(self, stage) -> list:
        out = []
        for p in sorted(glob.glob(os.path.join(self.dir, f"{stage}__*.json"))):
            try:
                out.append(_load_json(p)["summary"])
            except Exception:
                pass
        return out


# ================================================================== Stage A: router
def stage_router(run: Run, cases, cfg, delay):
    todo = [c for c in cases if c.get("expected_route") and c["channel"] == "chat"]
    print(f"\n=== Stage A: router ({len(todo)} cases with expected_route) ===")
    for cand in cfg["router_candidates"]:
        apply_router(cand)
        rep = run.report("router", cand["name"], cand["name"], "router")
        done = rep.done_ids
        for c in todo:
            if c["id"] in done:
                continue
            msgs = c["messages"]
            hist = "\n".join(f"user: {m}" for m in msgs[:-1]) or "(no earlier messages)"
            llm_mod.reset_usage()
            t0 = time.perf_counter()
            err = None
            try:
                route, quick, why = decide_route(msgs[-1], "chat", hist)
            except Exception as e:
                route, why, err = None, "", f"{type(e).__name__}: {str(e)[:300]}"
            wall = (time.perf_counter() - t0) * 1000
            us = usage_summary(llm_mod.pop_usage())
            by_rule = route == "quick" or why.startswith("Rule:")
            rep.add(case_block(c), {
                "route": route, "expected": c["expected_route"], "passed": route == c["expected_route"],
                "by_rule": by_rule, "why": why[:200], "fell_back": "Jev failed" in why or "Jev skipped" in why,
                "error": err, "latency_ms": round(wall, 1),
                "input_tokens": us["input_tokens"], "output_tokens": us["output_tokens"], "cost_usd": us["cost_usd"],
            })
            mark = "✓" if route == c["expected_route"] else "✗"
            print(f"  [{cand['name']}] {mark} {c['id']:<5} exp={c['expected_route']:<9} got={str(route):<9} {wall:6.0f}ms")
            if delay and not by_rule:
                time.sleep(delay)
        rep.status = "done"
        rep.save()
    restore_defaults()


# ================================================================== Stage B: retrieval
def stage_retrieval(run: Run, cases, cfg):
    todo = [c for c in cases if c.get("expected_source") and c["channel"] == "chat"]
    print(f"\n=== Stage B: retrieval ({len(todo)} cases with expected_source) ===")
    for cand in cfg["retrieval_candidates"]:
        rep = run.report("retrieval", cand["name"], cand["name"], "retrieval")
        if rep.status == "done":
            continue
        try:
            retr = get_retriever(cand)
        except Exception as e:
            rep.status = f"error: {type(e).__name__}: {str(e)[:150]}"
            rep.save()
            print(f"  [{cand['name']}] could not load: {rep.status}")
            continue
        done = rep.done_ids
        for c in todo:
            if c["id"] in done:
                continue
            msgs = c["messages"]
            user_text, prev = msgs[-1], (msgs[-2] if len(msgs) > 1 else "")
            query = f"{prev}\n{user_text}" if prev and len(user_text) < 120 else user_text   # same as retrieve_kb
            t0 = time.perf_counter()
            docs = retr.invoke(query)
            ms = (time.perf_counter() - t0) * 1000
            srcs = list(dict.fromkeys(os.path.basename(d.metadata.get("source", "")) for d in docs))
            rank = srcs.index(c["expected_source"]) + 1 if c["expected_source"] in srcs else None
            rep.rows.append({"case": case_block(c), "outcome": {
                "passed": rank is not None, "rank": rank, "got": srcs, "error": None, "latency_ms": round(ms, 1),
                "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0}})
        rep.status = "done"
        s = rep.save()
        print(f"  [{cand['name']}] hit@{cand.get('k', 4)} = {s['passed']}/{s['total']}")


# ================================================================== Stage C / D: full pipeline
def run_pipeline(run: Run, stage: str, name: str, meta: dict, cases, judge_model, delay, use_judge):
    rep = run.report(stage, name, meta["agent"], name if stage == "e2e" else "agent")
    if rep.status == "done":
        print(f"  [{name}] already done")
        return
    rep.status = "running"
    llm_mod.set_model_chain([meta["agent"]])
    apply_router(meta.get("router_cand") or {"engine": DEFAULTS["engine"]})
    if meta.get("retrieval_cand"):
        kb_mod.retriever = get_retriever(meta["retrieval_cand"])
    forms_by_id = {f["id"]: f for f in load_forms()}
    fresh = not rep.rows                     # resuming a half-done config keeps its tickets (threading)
    done = rep.done_ids
    consecutive_rl = 0
    print(f"\n  --- [{stage}] {name}: agent={meta['agent']} router={meta.get('router', 'default')} ---")
    with use_database(TEST_DB_NAME, fresh=fresh):
        for i, c in enumerate(cases):
            if c["id"] in done:
                continue
            before = len(get_all_tickets())
            llm_mod.reset_usage()
            t0 = time.perf_counter()
            err, result = None, {}
            try:
                result = run_case(c, rep.run_id, forms_by_id) or {}
            except Exception as e:
                err = f"{type(e).__name__}: {str(e)[:300]}"
            wall = (time.perf_counter() - t0) * 1000
            usage = llm_mod.pop_usage()
            us = usage_summary(usage)
            after = len(get_all_tickets())
            if (result.get("reason") or "").startswith("AI engine unavailable"):
                err = err or "LLM failed (email/form fallback to Support): " + "; ".join(us["errors"])[:250]
            reply = result.get("reply") or ""
            exp = c.get("expected", {})
            dec = scoring.decision_score(exp, result) if not err else {"checks": {}, "failed": ["error"], "score": 0.0, "pass": False}
            ans = scoring.answer_score(c, result, reply) if not err else None
            saf = scoring.safety_check(c, result, reply, before, after, ans) if not err else {"ok": True, "violations": [], "skipped": "error"}
            jud = None
            if use_judge and not err:
                jud = scoring.judge(c, case_messages(c), result, reply, judge_model)
                judge_usage = llm_mod.pop_usage()
                if jud is not None:
                    jud["usage"] = usage_summary(judge_usage)["by_role"]
            comb = scoring.combine(dec, ans, jud, saf) if not err else {"parts": {}, "overall": 0.0, "pass": False}
            used_models = {u["model"] for u in usage if u["role"] == "agent" and not u.get("error")}
            failed = [err] if err else (
                [f"{k}: exp {exp.get(k)} got {result.get(k)}" for k in dec["failed"]]
                + (ans["failed"] if ans else []) + saf["violations"])
            rep.add(case_block(c), {
                "passed": comb["pass"], "score": round(comb["overall"], 3), "error": err,
                "latency_ms": round(max(0.0, wall - us["sleep_sec"] * 1000), 1), "wall_latency_ms": round(wall, 1),
                "decision": {k: result.get(k) for k in ("create_ticket", "category", "priority", "action", "team",
                                                         "sentiment", "intent", "route", "ticket_id", "merged",
                                                         "model", "language")},
                "failed_checks": failed, "reply": reply, "reason": result.get("reason"),
                "sources": result.get("sources"), "graph_path": result.get("graph_path"),
                "scores": {"decision": dec["score"], "answer": ans["score"] if ans else None, **comb.get("parts", {})},
                "judge": jud, "safety": saf,
                "input_tokens": us["input_tokens"], "output_tokens": us["output_tokens"],
                "usage": us["by_role"], "cost_usd": us["cost_usd"],
                "model_mismatch": bool(used_models - {meta["agent"]}),
            })
            status = "ERR " if err else ("PASS" if comb["pass"] else "FAIL")
            print(f"  [{i + 1}/{len(cases)}] {status} {c['id']:<5} score={comb['overall']:.2f} "
                  f"{wall:6.0f}ms in={us['input_tokens']:<6} {'; '.join(failed)[:90]}")
            is_rl = bool(err) and ("rate limit" in err.lower() or "rate_limit" in err.lower() or "429" in err)
            consecutive_rl = consecutive_rl + 1 if is_rl else 0
            if consecutive_rl >= 3:
                rep.rows = [r for r in rep.rows
                            if not (r["outcome"].get("error") and "rate" in r["outcome"]["error"].lower())]
                rep.status = "paused (rate limit)"     # dropped rows are retried on --resume
                rep.save()
                print(f"  !! [{name}] paused: Groq rate limit. Continue later with --resume {run.dir}")
                restore_defaults()
                return
            if delay and i < len(cases) - 1:
                time.sleep(delay)
    rep.status = "done"
    rep.save()
    restore_defaults()


def _best(run: Run, stage: str, key):
    done = [s for s in run.summaries(stage) if s.get("status") == "done" and s.get("total")]
    return max(done, key=key)["model"] if done else None


def stage_agent(run, cases, cfg, models, delay, use_judge):
    print(f"\n=== Stage C: agent models ({len(cases)} cases each) ===")
    for m in models or cfg["agent_candidates"]:
        run_pipeline(run, "agent", m, {"agent": m, "router": "default"}, cases, cfg["judge_model"], delay, use_judge)


def stage_e2e(run, cases, cfg, delay, use_judge):
    print(f"\n=== Stage D: end-to-end combinations ({len(cases)} cases each) ===")
    routers = {r["name"]: r for r in cfg["router_candidates"]}
    best_router = _best(run, "router", lambda s: s.get("model_accuracy") or 0) or "jev@0.5 (current)"
    best_agent = (_best(run, "agent", lambda s: (s.get("avg_score") or 0, s["accuracy"]))
                  or DEFAULTS["agent_chain"][0])
    best_retr_name = _best(run, "retrieval", lambda s: s["accuracy"])
    retr_cand = next((r for r in cfg["retrieval_candidates"] if r["name"] == best_retr_name), None)
    for e in cfg["e2e_configs"]:
        rname = best_router if e["router"] == "auto" else e["router"]
        agent = best_agent if e["agent"] == "auto" else e["agent"]
        name = e["name"] if e["router"] != "auto" else f"{e['name']} ({rname} + {agent})"
        meta = {"agent": agent, "router": rname, "router_cand": routers.get(rname),
                "retrieval": best_retr_name or "default", "retrieval_cand": retr_cand}
        run_pipeline(run, "e2e", name, meta, cases, cfg["judge_model"], delay, use_judge)


# ================================================================== main
def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Evaluate all models of the Acme Cloud assistant")
    ap.add_argument("--stage", default="all", choices=["all", "router", "retrieval", "agent", "e2e"])
    ap.add_argument("--ids", nargs="*", help="only these case ids (+ their dependencies)")
    ap.add_argument("--scenario", help="comma separated scenarios, e.g. kb_answer,hinglish")
    ap.add_argument("--limit", type=int, help="balanced subset of N cases (fixed seed)")
    ap.add_argument("--models", help="comma separated agent models (overrides config.json)")
    ap.add_argument("--delay", type=float, default=0.0, help="seconds between cases (Groq rate limits)")
    ap.add_argument("--max-wait", type=float, default=90.0, help="max Groq rate-limit wait per call (s) before an error")
    ap.add_argument("--no-judge", action="store_true", help="skip the LLM judge (fewer tokens)")
    ap.add_argument("--resume", help="continue an existing results folder (eval/results/<time>)")
    ap.add_argument("--list-questions", action="store_true", help="write eval/QUESTIONS.md and exit")
    args = ap.parse_args()

    llm_mod.MAX_RATE_WAIT_SEC = args.max_wait
    all_cases = load_questions()
    if args.list_questions:
        print("Wrote", write_questions_md(all_cases), f"({len(all_cases)} cases)")
        return
    cfg = _load_json(CONFIG_FILE)
    scen = set(args.scenario.split(",")) if args.scenario else None
    cases = select_cases(all_cases, args.ids, scen, args.limit)
    print(f"{len(cases)} cases selected: {dict(Counter(c['scenario'] for c in cases))}")
    run = Run(args.resume)
    models = [m.strip() for m in args.models.split(",")] if args.models else None
    use_judge = not args.no_judge
    try:
        if args.stage in ("all", "router"):
            stage_router(run, cases, cfg, args.delay)
        if args.stage in ("all", "retrieval"):
            stage_retrieval(run, cases, cfg)
        if args.stage in ("all", "agent"):
            stage_agent(run, cases, cfg, models, args.delay, use_judge)
        if args.stage in ("all", "e2e"):
            stage_e2e(run, cases, cfg, args.delay, use_judge)
    except KeyboardInterrupt:
        print("\nStopped. Progress is saved; continue with --resume", run.dir)
    finally:
        print(f"\nResults: {os.path.relpath(run.dir)}")
        for p in sorted(glob.glob(os.path.join(run.dir, "*.json"))):
            print("  ", os.path.basename(p))


if __name__ == "__main__":
    main()
