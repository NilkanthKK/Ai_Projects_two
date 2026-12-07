"""
Terminal leaderboard for eval results: accuracy %, tokens, latency, cost - printed in the terminal.
Reads eval/results/eval_*.json (read-only). The run file is saved after every case, so it also works mid-run.

    uv run python -m eval.summary                         # latest result file, all stages
    uv run python -m eval.summary --file eval/results/eval_20261207_1245.json
    uv run python -m eval.summary --stage agent           # router | retrieval | agent | e2e
    uv run python -m eval.summary --by scenario           # pass % per scenario x model
    uv run python -m eval.summary --by language           # pass % per language (english / hinglish / hindi)
    uv run python -m eval.summary --failures              # failed cases + reason
    uv run python -m eval.summary --watch 30              # refresh every 30 s while a run is going
    uv run python -m eval.summary --json                  # same numbers as JSON
    uv run python -m eval.summary --run --stage agent --limit 20 --no-judge   # run the test, then show the table
"""
import argparse
import glob
import json
import os
import statistics
import sys
import time

RESULTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")


# ------------------------------------------------------------------ helpers
def latest_file():
    files = glob.glob(os.path.join(RESULTS_DIR, "eval_*.json"))
    return max(files, key=os.path.getmtime) if files else None


def load(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def median(vals):
    vals = [v for v in vals if v is not None]
    return statistics.median(vals) if vals else None


def pct(v):
    return "-" if v is None else f"{v * 100:.1f}%"


def num(v, fmt="{:.0f}"):
    return "-" if v is None else fmt.format(v)


def bold(text):
    return f"[1m{text}[0m" if sys.stdout.isatty() else text


def table(headers, rows, title=None):
    """Aligned plain-text table."""
    rows = [[str(c) for c in r] for r in rows]
    widths = [max(len(str(h)), *(len(r[i]) for r in rows)) if rows else len(str(h)) for i, h in enumerate(headers)]
    line = "+".join("-" * (w + 2) for w in widths)
    if title:
        print("\n" + bold(title))
    print(line)
    print(" | ".join(str(h).ljust(w) for h, w in zip(headers, widths)))
    print(line)
    for r in rows:
        print(" | ".join(c.ljust(w) for c, w in zip(r, widths)))
    print(line)


# ------------------------------------------------------------------ stats (reused from run_eval)
def _rv():
    from eval import run_eval as rv   # reuse router_stats / retrieval_stats / pipeline_stats / PRICING
    return rv


def collect(data, stages):
    rv = _rv()
    inr = rv.PRICING.get("usd_to_inr", 88.0)
    out = {}
    st = data.get("stages", {})
    if "router" in stages and st.get("router"):
        rows = []
        for n, v in st["router"].items():
            if not v["cases"]:
                continue
            s = rv.router_stats(v)
            s["median"] = median([c["latency_ms"] for c in v["cases"].values() if not c["by_rule"]])
            rows.append((n, s))
        out["router"] = rows
    if "retrieval" in stages and st.get("retrieval"):
        out["retrieval"] = [(n, rv.retrieval_stats(v)) for n, v in st["retrieval"].items()
                            if v.get("status") != "error" and v["cases"]]
    for stage in ("agent", "e2e"):
        if stage in stages and st.get(stage):
            rows = []
            for n, v in st[stage].items():
                if not v["cases"]:
                    continue
                s = rv.pipeline_stats(v)
                s["median"] = median([c["net_latency_ms"] for c in v["cases"].values() if not c["error"]])
                s["inr_100"] = s["cost_100"] * inr
                s["status"] = v.get("status")
                rows.append((n, s))
            rows.sort(key=lambda x: -(x[1]["overall"] or 0))
            out[stage] = rows
    return out


# ------------------------------------------------------------------ printing
def print_router(rows):
    table(["Router", "All acc", "Model acc", "Cases(model)", "Wrong-direct", "Mean ms", "Median ms", "p95 ms",
           "Tokens/call", "Jev fallback"],
          [[n, pct(s["acc"]), pct(s["model_acc"]), s["n_model"], s["wrong_direct"], num(s["lat"]), num(s["median"]),
            num(s["p95"]), num(s["tokens"]), s["fallbacks"]] for n, s in rows],
          "ROUTER (kb_answer vs direct)")


def print_retrieval(rows):
    table(["Embedding", "hit@k", "top-1", "MRR", "ms/query"],
          [[n, pct(s["hit_rate"]), pct(s["top1"]), num(s["mrr"], "{:.3f}"), num(s["lat"])] for n, s in rows],
          "RETRIEVAL (sahi KB article mila?)")


def print_pipeline(stage, rows):
    title = "AGENT MODELS" if stage == "agent" else "END-TO-END SETUPS (router + agent)"
    table(["Model / setup", "Cases", "Pass %", "Overall %", "Decision %", "Answer %", "Judge", "Halluc", "Safety!",
           "Mean ms", "Median ms", "p95 ms", "In tok", "Out tok", "Tok/case", "₹/100 msg", "Err", "Status"],
          [[n, s["n"], pct(s["pass"]), pct(s["overall"]), pct(s["decision"]), pct(s["answer"]),
            num(s["judge"], "{:.2f}"), s["halluc"], s["safety"], num(s["lat"]), num(s["median"]), num(s["p95"]),
            num(s["in_tok"]), num(s["out_tok"]), num(s["tok"]), f"{s['inr_100']:.2f}", s["errors"], s["status"]]
           for n, s in rows], title)


def print_verdict(rows):
    rows = [(n, s) for n, s in rows if s["overall"] is not None and s["errors"] < s["n"]]
    full = max((s["n"] for _, s in rows), default=0)
    skipped = [n for n, s in rows if s["n"] < 0.8 * full]
    rows = [(n, s) for n, s in rows if s["n"] >= 0.8 * full]   # half-done (paused) runs would look falsely perfect
    if not rows:
        print("\n" + bold("VERDICT") + ": abhi koi model bina error ke nahi chala (rate limit? --failures dekhiye).")
        return
    if skipped:
        print(f"\n(Verdict mein nahi gine - adhure run, {full} mein se 80% se kam cases: {', '.join(skipped)}. "
              f"--resume se poora karein.)")
    best_n, best = max(rows, key=lambda x: x[1]["overall"])
    near = [(n, s) for n, s in rows if s["overall"] >= best["overall"] * 0.95 and s["tok"]]
    tok_n, tok_s = min(near, key=lambda x: x[1]["tok"]) if near else (best_n, best)
    ok85 = [(n, s) for n, s in rows if s["overall"] >= 0.85 and s["p95"] is not None]
    fast_n, fast_s = min(ok85, key=lambda x: x[1]["p95"]) if ok85 else (None, None)
    cheap_n, cheap_s = min(near, key=lambda x: x[1]["inr_100"]) if near else (best_n, best)
    # balance: accuracy 50%, tokens 15%, p95 latency 15%, cost 20% (normalised) - safety breaks disqualify
    safe = [(n, s) for n, s in rows if s["safety"] == 0 and s["overall"] >= best["overall"] * 0.95] or near or rows
    max_tok = max((s["tok"] or 1) for _, s in safe)
    max_p95 = max((s["p95"] or 1) for _, s in safe)
    max_inr = max((s["inr_100"] or 0) for _, s in safe) or 1
    use_n, use_s = max(safe, key=lambda x: x[1]["overall"] * 0.5 + (1 - (x[1]["tok"] or max_tok) / max_tok) * 0.15
                       + (1 - (x[1]["p95"] or max_p95) / max_p95) * 0.15 + (1 - x[1]["inr_100"] / max_inr) * 0.2)
    print("\n" + bold("VERDICT (agent + end-to-end)"))
    print(f"  🏆 Sabse accurate      : {best_n}  (overall {pct(best['overall'])}, pass {pct(best['pass'])})")
    print(f"  🪙 Sabse kam token     : {tok_n}  ({num(tok_s['tok'])} tok/case, overall {pct(tok_s['overall'])})")
    print(f"  💰 Sabse sasta         : {cheap_n}  (₹{cheap_s['inr_100']:.2f}/100 msg, overall {pct(cheap_s['overall'])})")
    if fast_n:
        print(f"  ⚡ Sabse fast (≥85%)   : {fast_n}  (p95 {num(fast_s['p95'])} ms, median {num(fast_s['median'])} ms)")
    else:
        print("  ⚡ Sabse fast (≥85%)   : koi model 85% tak nahi pahuncha")
    print(f"  ✅ YE MODEL USE KARO  : {use_n}  -> overall {pct(use_s['overall'])}, {num(use_s['tok'])} tok/case, "
          f"median {num(use_s['median'])} ms, p95 {num(use_s['p95'])} ms, ₹{use_s['inr_100']:.2f}/100 msg, "
          f"safety breaks {use_s['safety']}")
    if rows and min(s["n"] for _, s in rows) < 30:
        print("  ⚠️  Kam cases (<30) par result hai - pakka faisla bade run (--limit 50 ya full) ke baad lijiye.")


def print_breakdown(data, stage, by):
    cfgs = data.get("stages", {}).get(stage) or {}
    if not cfgs:
        return
    groups = {}
    if by == "language":
        from backend.engine.language import detect_language
    for n, v in cfgs.items():
        for cid, c in v["cases"].items():
            if by == "language":
                msgs = c.get("messages") or [""]
                key = detect_language(msgs[-1] if msgs else "")
            else:
                key = c["scenario"]
            g = groups.setdefault(key, {}).setdefault(n, [0, 0])
            g[0] += 1 if c["score"]["pass"] else 0
            g[1] += 1
    names = list(cfgs)
    rows = []
    for key in sorted(groups):
        row = [key]
        for n in names:
            p, t = groups[key].get(n, [0, 0])
            row.append(f"{p}/{t} ({p / t * 100:.0f}%)" if t else "-")
        rows.append(row)
    table([by.capitalize()] + names, rows, f"PASS % PER {by.upper()} ({stage})")


def print_failures(data, stages, limit=60):
    rows = []
    for stage in ("agent", "e2e"):
        if stage not in stages:
            continue
        for n, v in (data.get("stages", {}).get(stage) or {}).items():
            for cid, c in v["cases"].items():
                if c["score"]["pass"]:
                    continue
                why = c["error"] or "; ".join(
                    [f"{k}: exp {c['expected'].get(k)} got {c['actual'].get(k)}" for k in c["decision"]["failed"]]
                    + (c["answer"]["failed"] if c["answer"] else []) + c["safety"]["violations"])
                rows.append([n[:28], cid, c["scenario"], why[:110]])
    if rows:
        table(["Model / setup", "Case", "Scenario", "Kya galat hua"], rows[:limit],
              f"FAILURES ({len(rows)}{', pehle ' + str(limit) if len(rows) > limit else ''})")
    else:
        print("\nFAILURES: koi failure nahi 🎉")


def show(path, args):
    data = load(path)
    stages = [args.stage] if args.stage else ["router", "retrieval", "agent", "e2e"]
    stats = collect(data, stages)
    if args.json:
        print(json.dumps({"file": path, **{k: [{"name": n, **s} for n, s in v] for k, v in stats.items()}},
                         indent=1, default=str, ensure_ascii=False))
        return
    print(f"\nFile: {os.path.relpath(path)}   (created {data.get('created')}, {len(data.get('selected_ids', []))} cases selected)")
    print("Latency = rate-limit wait hata kar. Tokens = agent+router+jev (judge alag). ₹ = eval/pricing.json se.")
    if stats.get("router"):
        print_router(stats["router"])
    if stats.get("retrieval"):
        print_retrieval(stats["retrieval"])
    for stage in ("agent", "e2e"):
        if stats.get(stage):
            print_pipeline(stage, stats[stage])
    if args.by:
        for stage in ("agent", "e2e"):
            if stage in stages:
                print_breakdown(data, stage, args.by)
    if args.failures:
        print_failures(data, stages)
    final = (stats.get("agent") or []) + (stats.get("e2e") or [])
    if final:
        print_verdict(final)
    if not stats:
        print("\nIs file mein abhi koi result nahi hai (run shuru hi hua hai?).")


# ------------------------------------------------------------------ main
def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if os.name == "nt":
        os.system("")   # enable ANSI colours in Windows terminals

    argv = sys.argv[1:]
    run_args = None
    if "--run" in argv:                 # everything after --run goes to eval.run_eval
        i = argv.index("--run")
        argv, run_args = argv[:i], argv[i + 1:]

    ap = argparse.ArgumentParser(description="Terminal leaderboard for eval results (% / tokens / latency)")
    ap.add_argument("--file", help="eval_*.json (default: latest in eval/results)")
    ap.add_argument("--stage", choices=["router", "retrieval", "agent", "e2e"])
    ap.add_argument("--by", choices=["scenario", "language"], help="pass %% breakdown")
    ap.add_argument("--failures", action="store_true", help="list failed cases")
    ap.add_argument("--watch", type=int, metavar="SEC", help="refresh every SEC seconds (Ctrl+C to stop)")
    ap.add_argument("--json", action="store_true", help="print numbers as JSON")
    args = ap.parse_args(argv)

    if run_args is not None:
        from eval import run_eval
        sys.argv = ["eval.run_eval", *run_args]
        run_eval.main()
        path = args.file or latest_file()
        if "--resume" in run_args:
            path = run_args[run_args.index("--resume") + 1]
        print("\n" + "=" * 100)
        show(path, args)
        return

    path = args.file or latest_file()
    if not path or not os.path.exists(path):
        print("Koi result file nahi mili. Pehle run karein:  uv run python -m eval.run_eval --stage agent --limit 20")
        sys.exit(1)

    if args.watch:
        try:
            while True:
                os.system("cls" if os.name == "nt" else "clear")
                show(args.file or latest_file(), args)
                print(f"\n(har {args.watch}s refresh - Ctrl+C se band)  {time.strftime('%H:%M:%S')}")
                time.sleep(args.watch)
        except KeyboardInterrupt:
            print("\nband.")
        return
    show(path, args)


if __name__ == "__main__":
    main()
