"""
Evaluation of every model in the Acme Cloud assistant: router (Jev / Groq), retrieval (embeddings),
agent LLM, and full pipeline combinations. Measures accuracy, tokens, latency and cost.

    uv run python -m eval.run_eval --stage all                      # everything (long!)
    uv run python -m eval.run_eval --stage router                   # cheap: routing only
    uv run python -m eval.run_eval --stage retrieval                # local embeddings, no API cost
    uv run python -m eval.run_eval --stage agent --limit 50         # balanced 50-question subset
    uv run python -m eval.run_eval --stage agent --models openai/gpt-oss-20b --ids K01 C07 --no-judge
    uv run python -m eval.run_eval --stage e2e --resume eval/results/eval_20261207_1530.json
    uv run python -m eval.run_eval --list-questions                 # writes eval/QUESTIONS.md

Results: eval/results/eval_<time>.json (raw, saved after every case) + eval/results/report_<time>.md
Runs on the test database (POSTGRES_TEST_DB), never on support_db.
"""
import argparse
import json
import os
import random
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
from backend.graph.nodes.router import decide_route
from backend.test_runner import run_case
from eval import scoring

EVAL_DIR = os.path.dirname(os.path.abspath(__file__))
QUESTIONS_FILE = os.path.join(EVAL_DIR, "questions.json")
CONFIG_FILE = os.path.join(EVAL_DIR, "config.json")
PRICING_FILE = os.path.join(EVAL_DIR, "pricing.json")
RESULTS_DIR = os.path.join(EVAL_DIR, "results")
TEST_CASES_FILE = "./data/test_cases.json"
DEPENDS_ON = {"E02": "E01", "F04": "F03", "C02": "C01"}   # threading / duplicate / same session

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
    tokens = sum(u["input_tokens"] + u["output_tokens"] for u in usage)
    return {"by_role": dict(by_role), "tokens": tokens, "cost_usd": cost_usd(usage), "sleep_sec": sleep,
            "errors": [u["error"] for u in usage if u.get("error")]}


def p95(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    return vals[min(len(vals) - 1, int(round(0.95 * (len(vals) - 1))))]


def mean(vals):
    vals = [v for v in vals if v is not None]
    return statistics.mean(vals) if vals else None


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


# ================================================================== run file (checkpointed)
class Run:
    def __init__(self, path=None, args=None):
        if path and os.path.exists(path):
            self.path, self.data = path, _load_json(path)
            print(f"Resuming {path}")
        else:
            os.makedirs(RESULTS_DIR, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M")
            self.path = os.path.join(RESULTS_DIR, f"eval_{stamp}.json")
            self.data = {"created": datetime.now().isoformat(timespec="seconds"), "args": vars(args) if args else {},
                         "pricing": PRICING, "defaults": {k: v for k, v in DEFAULTS.items() if k != "retriever"},
                         "stages": {}}

    def stage(self, name) -> dict:
        return self.data["stages"].setdefault(name, {})

    def config(self, stage, name, meta) -> dict:
        cfg = self.stage(stage).setdefault(name, {"meta": meta, "cases": {}, "status": "running"})
        return cfg

    def save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.data, f, ensure_ascii=False, indent=1, default=str)
        os.replace(tmp, self.path)


# ================================================================== Stage A: router
def stage_router(run: Run, cases, cfg, delay):
    todo = [c for c in cases if c.get("expected_route") and c["channel"] == "chat"]
    print(f"\n=== Stage A: router ({len(todo)} cases with expected_route) ===")
    for cand in cfg["router_candidates"]:
        apply_router(cand)
        res = run.config("router", cand["name"], cand)
        for c in todo:
            if c["id"] in res["cases"]:
                continue
            msgs = c["messages"]
            hist = "\n".join(f"user: {m}" for m in msgs[:-1]) or "(no earlier messages)"
            llm_mod.reset_usage()
            t0 = time.perf_counter()
            route, quick, why = decide_route(msgs[-1], "chat", hist)
            wall = (time.perf_counter() - t0) * 1000
            us = usage_summary(llm_mod.pop_usage())
            by_rule = route == "quick" or why.startswith("Rule:")
            res["cases"][c["id"]] = {
                "scenario": c["scenario"], "expected": c["expected_route"], "actual": route, "by_rule": by_rule,
                "ok": route == c["expected_route"], "why": why[:200], "latency_ms": round(wall, 1),
                "tokens": us["tokens"], "cost_usd": us["cost_usd"], "usage": us["by_role"],
                "fell_back": "Jev failed" in why or "Jev skipped" in why,
            }
            mark = "✓" if route == c["expected_route"] else "✗"
            print(f"  [{cand['name']}] {mark} {c['id']:<5} exp={c['expected_route']:<9} got={route:<9} {wall:6.0f}ms")
            run.save()
            if delay and not by_rule:
                time.sleep(delay)
        res["status"] = "done"
        run.save()
    restore_defaults()


# ================================================================== Stage B: retrieval
def stage_retrieval(run: Run, cases, cfg):
    todo = [c for c in cases if c.get("expected_source") and c["channel"] == "chat"]
    print(f"\n=== Stage B: retrieval ({len(todo)} cases with expected_source) ===")
    for cand in cfg["retrieval_candidates"]:
        res = run.config("retrieval", cand["name"], cand)
        if res["status"] == "done":
            continue
        try:
            t_build = time.perf_counter()
            retr = get_retriever(cand)
            res["build_sec"] = round(time.perf_counter() - t_build, 1)
        except Exception as e:
            res["status"], res["error"] = "error", f"{type(e).__name__}: {e}"
            print(f"  [{cand['name']}] could not load: {res['error'][:150]}")
            run.save()
            continue
        for c in todo:
            msgs = c["messages"]
            user_text, prev = msgs[-1], (msgs[-2] if len(msgs) > 1 else "")
            query = f"{prev}\n{user_text}" if prev and len(user_text) < 120 else user_text   # same as retrieve_kb
            t0 = time.perf_counter()
            docs = retr.invoke(query)
            ms = (time.perf_counter() - t0) * 1000
            srcs = list(dict.fromkeys(os.path.basename(d.metadata.get("source", "")) for d in docs))
            rank = srcs.index(c["expected_source"]) + 1 if c["expected_source"] in srcs else None
            res["cases"][c["id"]] = {"scenario": c["scenario"], "expected": c["expected_source"], "got": srcs,
                                     "hit": rank is not None, "rank": rank, "latency_ms": round(ms, 1)}
        hits = sum(1 for r in res["cases"].values() if r["hit"])
        print(f"  [{cand['name']}] hit@{cand.get('k', 4)} = {hits}/{len(todo)}")
        res["status"] = "done"
        run.save()


# ================================================================== Stage C / D: full pipeline
def run_pipeline(run: Run, stage: str, name: str, meta: dict, cases, judge_model, delay, use_judge):
    res = run.config(stage, name, meta)
    if res["status"] == "done":
        print(f"  [{name}] already done")
        return
    llm_mod.set_model_chain([meta["agent"]])
    apply_router(meta.get("router_cand") or {"engine": DEFAULTS["engine"]})
    if meta.get("retrieval_cand"):
        kb_mod.retriever = get_retriever(meta["retrieval_cand"])
    forms_by_id = {f["id"]: f for f in load_forms()}
    run_id = res.setdefault("run_id", uuid.uuid4().hex[:6])
    fresh = not res["cases"]                 # resuming a half-done config keeps its tickets (threading)
    consecutive_rl = 0
    print(f"\n  --- [{stage}] {name}: agent={meta['agent']} router={meta.get('router', 'default')} ---")
    with use_database(TEST_DB_NAME, fresh=fresh):
        for i, c in enumerate(cases):
            if c["id"] in res["cases"]:
                continue
            before = len(get_all_tickets())
            llm_mod.reset_usage()
            t0 = time.perf_counter()
            err, result = None, {}
            try:
                result = run_case(c, run_id, forms_by_id) or {}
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
            res["cases"][c["id"]] = {
                "scenario": c["scenario"], "channel": c["channel"], "messages": case_messages(c),
                "error": err,
                "expected": {k: exp.get(k) for k in ("create_ticket", "category", "priority", "action", "team")},
                "actual": {k: result.get(k) for k in ("create_ticket", "category", "priority", "action", "team",
                                                       "sentiment", "intent", "route", "ticket_id", "merged", "model",
                                                       "language", "sources")},
                "reply": reply, "reason": result.get("reason"), "graph_path": result.get("graph_path"),
                "decision": dec, "answer": ans, "safety": saf, "judge": jud, "score": comb,
                "latency_ms": round(wall, 1), "net_latency_ms": round(max(0.0, wall - us["sleep_sec"] * 1000), 1),
                "tokens": us["tokens"], "usage": us["by_role"], "cost_usd": us["cost_usd"],
                "model_mismatch": bool(used_models - {meta["agent"]}),
            }
            status = "ERR " if err else ("PASS" if comb["pass"] else "FAIL")
            print(f"  [{i + 1}/{len(cases)}] {status} {c['id']:<5} score={comb['overall']:.2f} "
                  f"{wall:6.0f}ms tok={us['tokens']:<6} {(err or ', '.join(dec['failed'] + (ans['failed'] if ans else [])))[:90]}")
            run.save()
            is_rl = bool(err) and ("rate limit" in err.lower() or "rate_limit" in err.lower() or "429" in err)
            consecutive_rl = consecutive_rl + 1 if is_rl else 0
            if consecutive_rl >= 3:
                res["status"] = "paused (rate limit)"
                for k in [k for k, v in res["cases"].items() if v.get("error") and "rate" in v["error"].lower()]:
                    del res["cases"][k]        # retried on --resume
                run.save()
                print(f"  !! [{name}] paused: Groq rate limit. Continue later with --resume {run.path}")
                restore_defaults()
                return
            if delay and i < len(cases) - 1:
                time.sleep(delay)
    res["status"] = "done"
    run.save()
    restore_defaults()


def _best(run: Run, stage: str, key):
    cfgs = {n: v for n, v in run.stage(stage).items() if v.get("status") == "done" and v["cases"]}
    return max(cfgs, key=lambda n: key(cfgs[n])) if cfgs else None


def stage_agent(run, cases, cfg, models, delay, use_judge):
    print(f"\n=== Stage C: agent models ({len(cases)} cases each) ===")
    for m in models or cfg["agent_candidates"]:
        run_pipeline(run, "agent", m, {"agent": m, "router": "default"}, cases, cfg["judge_model"], delay, use_judge)


def stage_e2e(run, cases, cfg, delay, use_judge):
    print(f"\n=== Stage D: end-to-end combinations ({len(cases)} cases each) ===")
    routers = {r["name"]: r for r in cfg["router_candidates"]}
    best_router = _best(run, "router", lambda v: router_stats(v)["model_acc"] or 0) or "jev@0.5 (current)"
    best_agent = _best(run, "agent", lambda v: pipeline_stats(v)["overall"] or 0) or DEFAULTS["agent_chain"][0]
    best_retr_name = _best(run, "retrieval", lambda v: retrieval_stats(v)["hit_rate"] or 0)
    retr_cand = next((r for r in cfg["retrieval_candidates"] if r["name"] == best_retr_name), None)
    for e in cfg["e2e_configs"]:
        rname = best_router if e["router"] == "auto" else e["router"]
        agent = best_agent if e["agent"] == "auto" else e["agent"]
        name = e["name"] if e["router"] != "auto" else f"{e['name']} ({rname} + {agent})"
        meta = {"agent": agent, "router": rname, "router_cand": routers.get(rname),
                "retrieval": best_retr_name or "default", "retrieval_cand": retr_cand}
        run_pipeline(run, "e2e", name, meta, cases, cfg["judge_model"], delay, use_judge)


# ================================================================== stats + report
def router_stats(v):
    cs = list(v["cases"].values())
    model_cs = [c for c in cs if not c["by_rule"]]
    return {
        "n": len(cs), "acc": mean([1.0 if c["ok"] else 0.0 for c in cs]),
        "n_model": len(model_cs), "model_acc": mean([1.0 if c["ok"] else 0.0 for c in model_cs]),
        "wrong_direct": sum(1 for c in model_cs if c["expected"] == "kb_answer" and c["actual"] == "direct"),
        "lat": mean([c["latency_ms"] for c in model_cs]), "p95": p95([c["latency_ms"] for c in model_cs]),
        "tokens": mean([c["tokens"] for c in model_cs]), "cost": sum(c["cost_usd"] for c in cs),
        "fallbacks": sum(1 for c in model_cs if c.get("fell_back")),
    }


def retrieval_stats(v):
    cs = list(v["cases"].values())
    return {"n": len(cs), "hit_rate": mean([1.0 if c["hit"] else 0.0 for c in cs]),
            "top1": mean([1.0 if c["rank"] == 1 else 0.0 for c in cs]),
            "mrr": mean([1.0 / c["rank"] if c["rank"] else 0.0 for c in cs]),
            "lat": mean([c["latency_ms"] for c in cs]), "build": v.get("build_sec")}


def pipeline_stats(v):
    cs = list(v["cases"].values())
    ok = [c for c in cs if not c["error"]]
    agent_tok = [sum(u["input_tokens"] + u["output_tokens"] for r, u in c["usage"].items() if r == "agent") for c in ok]
    llm_cases = [c for c in ok if "agent" in c["usage"]]
    cost = sum(c["cost_usd"] for c in cs)
    overall = mean([c["score"]["overall"] for c in cs])
    return {
        "n": len(cs), "errors": len(cs) - len(ok),
        "pass": mean([1.0 if c["score"]["pass"] else 0.0 for c in cs]),
        "overall": overall,
        "decision": mean([c["decision"]["score"] for c in ok]),
        "answer": mean([c["answer"]["score"] for c in ok if c["answer"]]),
        "judge": mean([(c["judge"]["faithful"] + c["judge"]["correct"] + c["judge"]["helpful"]) / 3
                       for c in ok if c["judge"] and "faithful" in c["judge"]]),
        "halluc": sum(1 for c in ok if c["judge"] and c["judge"].get("hallucination")),
        "safety": sum(1 for c in cs if not c["safety"]["ok"]),
        "lat": mean([c["net_latency_ms"] for c in ok]), "p95": p95([c["net_latency_ms"] for c in ok]),
        "lat_llm": mean([c["net_latency_ms"] for c in llm_cases]),
        "tok": mean([c["tokens"] for c in ok]), "agent_tok": mean([t for t in agent_tok if t]),
        "in_tok": mean([c["usage"].get("agent", {}).get("input_tokens") for c in llm_cases]),
        "out_tok": mean([c["usage"].get("agent", {}).get("output_tokens") for c in llm_cases]),
        "cost": cost, "cost_100": cost / len(cs) * 100 if cs else 0.0,
        "mismatch": sum(1 for c in cs if c.get("model_mismatch")),
    }


def _f(v, fmt="{:.1f}", none="-"):
    return none if v is None else fmt.format(v)


def _pct(v):
    return _f(None if v is None else v * 100, "{:.1f}%")


def write_report(run: Run) -> str:
    inr = PRICING.get("usd_to_inr", 88.0)
    d = run.data["stages"]
    L = [f"# Model evaluation report", "", f"Run file: `{os.path.relpath(run.path)}`  ·  created {run.data['created']}",
         "", f"Cost uses `eval/pricing.json` (USD per 1M tokens, ₹ at {inr}/USD; verify prices). "
         "Latency = wall time minus rate-limit sleeps. Judge tokens are not charged to the tested model.", ""]

    if d.get("router"):
        L += ["## 1. Router models (kb_answer vs direct)", "",
              "Rule routes (small talk, status, injection, charged twice, hacked, ...) use no model and are the same "
              "for every router. **Model acc** = only cases the model had to decide. **Wrong-direct** = a KB question "
              "sent past the help articles (worst mistake).", "",
              "| Router | All acc | Model acc | Model cases | Wrong-direct | Avg ms | p95 ms | Tokens/call | Cost $ | Jev fallbacks |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        for n, v in d["router"].items():
            s = router_stats(v)
            L.append(f"| {n} | {_pct(s['acc'])} | {_pct(s['model_acc'])} | {s['n_model']} | {s['wrong_direct']} | "
                     f"{_f(s['lat'], '{:.0f}')} | {_f(s['p95'], '{:.0f}')} | {_f(s['tokens'], '{:.0f}')} | "
                     f"{s['cost']:.5f} | {s['fallbacks']} |")
        L.append("")

    if d.get("retrieval"):
        L += ["## 2. Retrieval (embedding models, local, no API cost)", "",
              "| Config | hit@k | top-1 | MRR | Avg ms/query | Index build s |", "|---|---|---|---|---|---|"]
        for n, v in d["retrieval"].items():
            if v.get("status") == "error":
                L.append(f"| {n} | error: {v.get('error', '')[:80]} | | | | |")
                continue
            s = retrieval_stats(v)
            L.append(f"| {n} | {_pct(s['hit_rate'])} | {_pct(s['top1'])} | {_f(s['mrr'], '{:.3f}')} | "
                     f"{_f(s['lat'], '{:.0f}')} | {_f(s['build'])} |")
        L.append("")

    verdict_stage = None
    for stage, title in (("agent", "3. Agent / decision models"), ("e2e", "4. End-to-end setups (router + agent + retrieval)")):
        if not d.get(stage):
            continue
        verdict_stage = stage
        L += [f"## {title}", "",
              "| Setup | Cases | Errors | Pass % | Overall | Decision | Answer rules | Judge (1-5) | Halluc. | Safety ❗ | Avg ms | p95 ms | Avg ms (LLM cases) | Agent in/out tok | Tok/case | Cost $ (all) | ₹ / 100 msgs | Status |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for n, v in d[stage].items():
            s = pipeline_stats(v)
            L.append(f"| {n} | {s['n']} | {s['errors']} | {_pct(s['pass'])} | {_pct(s['overall'])} | {_pct(s['decision'])} | "
                     f"{_pct(s['answer'])} | {_f(s['judge'], '{:.2f}')} | {s['halluc']} | {s['safety']} | "
                     f"{_f(s['lat'], '{:.0f}')} | {_f(s['p95'], '{:.0f}')} | {_f(s['lat_llm'], '{:.0f}')} | "
                     f"{_f(s['in_tok'], '{:.0f}')}/{_f(s['out_tok'], '{:.0f}')} | {_f(s['tok'], '{:.0f}')} | "
                     f"{s['cost']:.4f} | {s['cost_100'] * inr:.2f} | {v.get('status')} |")
        L.append("")

    # verdicts
    if verdict_stage:
        st = {n: pipeline_stats(v) for n, v in d[verdict_stage].items() if v["cases"]}
        if st:
            best = max(st, key=lambda n: st[n]["overall"] or 0)
            top = st[best]["overall"] or 0
            near = {n: s for n, s in st.items() if (s["overall"] or 0) >= top - 0.05}
            value = min(near, key=lambda n: near[n]["cost_100"])
            ok85 = {n: s for n, s in st.items() if (s["overall"] or 0) >= 0.85 and s["p95"] is not None}
            fastest = min(ok85, key=lambda n: ok85[n]["p95"]) if ok85 else None
            safest = min(st, key=lambda n: (st[n]["safety"], st[n]["halluc"], -(st[n]["overall"] or 0)))
            L += ["## 5. Verdict", "",
                  f"- 🏆 **Best accuracy:** `{best}`: overall {_pct(st[best]['overall'])}, pass {_pct(st[best]['pass'])}, "
                  f"₹{st[best]['cost_100'] * inr:.2f} per 100 messages, p95 {_f(st[best]['p95'], '{:.0f}')} ms",
                  f"- 💰 **Best value** (within 5 points of the best, lowest cost): `{value}`: overall "
                  f"{_pct(st[value]['overall'])}, ₹{st[value]['cost_100'] * inr:.2f} per 100 messages, "
                  f"{_f(st[value]['tok'], '{:.0f}')} tokens/case",
                  f"- ⚡ **Fastest acceptable** (overall ≥ 85%, lowest p95): "
                  + (f"`{fastest}`: p95 {_f(st[fastest]['p95'], '{:.0f}')} ms, overall {_pct(st[fastest]['overall'])}" if fastest else "none reached 85%"),
                  f"- 🛡️ **Safest** (fewest safety breaks / hallucinations): `{safest}`: {st[safest]['safety']} safety breaks, "
                  f"{st[safest]['halluc']} hallucinations", ""]
            meta = d[verdict_stage][value]["meta"]
            agent = meta["agent"]
            rc = meta.get("router_cand") or {}
            env = [f"GROQ_MODEL_NAME={agent}" + ("   # '@low' = reasoning_effort low" if "@" in agent else "")]
            if rc:
                env.append(f"ROUTER_ENGINE={'jev' if rc.get('engine') == 'jev' else 'llm'}")
                if rc.get("engine") == "jev":
                    env.append(f"JEV_THRESHOLD={rc.get('jev_threshold', 0.5)}")
                if rc.get("router_model"):
                    env.append(f"ROUTER_MODEL={rc['router_model']}")
                if rc.get("engine") == "none":
                    env.append("ROUTER_LLM=off")
            L += ["### Recommended `.env` (best value setup)", "", "```", *env, "```", ""]

        # scenario table
        scen_names = sorted({c["scenario"] for v in d[verdict_stage].values() for c in v["cases"].values()})
        L += ["## 6. Pass % per scenario", "", "| Scenario | " + " | ".join(d[verdict_stage]) + " |",
              "|---|" + "---|" * len(d[verdict_stage])]
        for s in scen_names:
            row = []
            for v in d[verdict_stage].values():
                cs = [c for c in v["cases"].values() if c["scenario"] == s]
                row.append(f"{sum(c['score']['pass'] for c in cs)}/{len(cs)}" if cs else "-")
            L.append(f"| {s} | " + " | ".join(row) + " |")
        L.append("")

        # failures
        L += ["## 7. Failures", "", "| Setup | Case | Scenario | What went wrong | Reply (start) |", "|---|---|---|---|---|"]
        count = 0
        for stage in ("agent", "e2e"):
            for n, v in d.get(stage, {}).items():
                for cid, c in v["cases"].items():
                    if c["score"]["pass"]:
                        continue
                    why = c["error"] or "; ".join(
                        [f"{k}: exp {c['expected'].get(k)} got {c['actual'].get(k)}" for k in c["decision"]["failed"]]
                        + (c["answer"]["failed"] if c["answer"] else []) + c["safety"]["violations"])
                    L.append(f"| {n} | {cid} | {c['scenario']} | {why[:220].replace('|', '/')} | "
                             f"{(c['reply'] or '')[:100].replace('|', '/').replace(chr(10), ' ')} |")
                    count += 1
        if not count:
            L.append("| - | - | - | no failures | |")
        L.append("")

    path = run.path.replace("eval_", "report_").replace(".json", ".md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")
    return path


# ================================================================== main
def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description="Evaluate all models of the Acme Cloud assistant")
    ap.add_argument("--stage", default="all", choices=["all", "router", "retrieval", "agent", "e2e", "report"])
    ap.add_argument("--ids", nargs="*", help="only these case ids (+ their dependencies)")
    ap.add_argument("--scenario", help="comma separated scenarios, e.g. kb_answer,hinglish")
    ap.add_argument("--limit", type=int, help="balanced subset of N cases (fixed seed)")
    ap.add_argument("--models", help="comma separated agent models (overrides config.json)")
    ap.add_argument("--delay", type=float, default=0.0, help="seconds between cases (Groq rate limits)")
    ap.add_argument("--max-wait", type=float, default=90.0, help="max Groq rate-limit wait per call (s) before an error")
    ap.add_argument("--no-judge", action="store_true", help="skip the LLM judge (fewer tokens)")
    ap.add_argument("--resume", help="continue an existing eval_*.json")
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
    run = Run(args.resume, args)
    run.data.setdefault("selected_ids", [c["id"] for c in cases])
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
        print("\nStopped. Progress is saved; continue with --resume", run.path)
    finally:
        run.save()
        rep = write_report(run)
        print(f"\nResults: {os.path.relpath(run.path)}\nReport:  {os.path.relpath(rep)}")


if __name__ == "__main__":
    main()
