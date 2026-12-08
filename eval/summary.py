"""
Terminal table for eval results, built from each report file's "summary" block (accuracy, latency, tokens, cost).
Reads eval/results/<time>/*.json (read-only). Files are saved after every case, so it also works mid-run.

    uv run python -m eval.summary                         # latest results folder, all stages
    uv run python -m eval.summary --dir eval/results/20261208_1530
    uv run python -m eval.summary --stage agent           # router | retrieval | agent | e2e
    uv run python -m eval.summary --by scenario           # pass % per scenario x model
    uv run python -m eval.summary --by language           # pass % per language (english / hinglish / hindi)
    uv run python -m eval.summary --failures              # failed cases + reason
    uv run python -m eval.summary --watch 30              # refresh every 30 s while a run is going
    uv run python -m eval.summary --json                  # all summary blocks as JSON
    uv run python -m eval.summary --run --stage agent --limit 20 --no-judge   # run the test, then show the table
"""
import argparse
import glob
import json
import os
import sys
import time

RESULTS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "results")
STAGES = ("router", "retrieval", "agent", "e2e")


# ------------------------------------------------------------------ helpers
def latest_dir():
    dirs = [d for d in glob.glob(os.path.join(RESULTS_DIR, "*")) if os.path.isdir(d)]
    return max(dirs, key=os.path.getmtime) if dirs else None


def load_reports(folder, stages):
    """[(stage, path, {"summary":..., "rows":[...]})] for the wanted stages."""
    out = []
    for stage in stages:
        for p in sorted(glob.glob(os.path.join(folder, f"{stage}__*.json"))):
            try:
                with open(p, encoding="utf-8") as f:
                    out.append((stage, p, json.load(f)))
            except (json.JSONDecodeError, OSError):
                pass   # file being written right now
    return out


def num(v, fmt="{:.0f}"):
    return "-" if v is None else fmt.format(v)


def bold(text):
    return f"\033[1m{text}\033[0m" if sys.stdout.isatty() else text


def table(headers, rows, title=None):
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


# ------------------------------------------------------------------ printing
TITLES = {"router": "ROUTER (kb_answer vs direct)", "retrieval": "RETRIEVAL (sahi KB article mila?)",
          "agent": "AGENT MODELS", "e2e": "END-TO-END SETUPS (router + agent)"}


def print_stage(stage, sums):
    sums = sorted(sums, key=lambda s: -(s["accuracy"] or 0))
    headers = ["Model", "Strategy", "Total", "Passed", "Accuracy", "Errors", "Median ms", "Mean ms", "p95 ms",
               "Avg in tok", "Total in tok", "Avg out tok", "Avg tok", "Total tok", "₹/100"]
    extra = {"router": ["Model acc", "Wrong-direct"], "retrieval": ["top-1", "MRR"],
             "agent": ["Score", "Safety!", "Halluc"], "e2e": ["Score", "Safety!", "Halluc"]}[stage]
    rows = []
    for s in sums:
        lat = s.get("latency_ms") or {}
        avg_tok = s.get("avg_total_tokens")   # older files: input + output
        if avg_tok is None:
            avg_tok = (s.get("avg_input_tokens") or 0) + (s.get("avg_output_tokens") or 0)
        total_tok = s.get("total_tokens", (s.get("total_input_tokens") or 0) + (s.get("total_output_tokens") or 0))
        row = [s["model"], s["strategy"], s["total"], s["passed"], f"{s['accuracy']:.1f}%", s["errors"],
               num(lat.get("median")), num(lat.get("mean")), num(lat.get("p95")),
               num(s.get("avg_input_tokens")), s.get("total_input_tokens", 0), num(s.get("avg_output_tokens")),
               num(avg_tok), total_tok, f"{s.get('cost_inr_per_100', 0):.2f}"]
        if stage == "router":
            row += [num(s.get("model_accuracy"), "{:.1f}%"), s.get("wrong_direct", 0)]
        elif stage == "retrieval":
            row += [num(s.get("top1"), "{:.1f}%"), num(s.get("mrr"), "{:.3f}")]
        else:
            row += [num(s.get("avg_score"), "{:.3f}"), s.get("safety_breaks", 0), s.get("hallucinations", 0)]
        rows.append(row + [s.get("status", "")])
    table(headers + extra + ["Status"], rows, TITLES[stage])


def print_verdict(sums):
    full = max((s["total"] for s in sums), default=0)
    skipped = [s["model"] for s in sums if s["total"] < 0.8 * full]
    sums = [s for s in sums if s["total"] >= 0.8 * full and s["errors"] < s["total"]]
    if not sums:
        print("\n" + bold("VERDICT") + ": abhi koi model bina error ke nahi chala (rate limit? --failures dekhiye).")
        return
    if skipped:
        print(f"\n(Verdict mein nahi gine - adhure run: {', '.join(skipped)}. --resume se poora karein.)")
    label = lambda s: s["model"] if s["stage"] == "agent" else s["strategy"]
    best = max(sums, key=lambda s: (s["accuracy"], s.get("avg_score") or 0))
    near = [s for s in sums if s["accuracy"] >= best["accuracy"] - 5]
    cheap = min(near, key=lambda s: s.get("cost_inr_per_100") or 0)
    fast = [s for s in near if (s.get("latency_ms") or {}).get("p95") is not None]
    fast = min(fast, key=lambda s: s["latency_ms"]["p95"]) if fast else None
    print("\n" + bold("VERDICT (agent + end-to-end)"))
    print(f"  🏆 Sabse accurate          : {label(best)}  ({best['accuracy']:.1f}%, {best['passed']}/{best['total']})")
    print(f"  💰 Sabse sasta (≤5 pt kam) : {label(cheap)}  (₹{cheap['cost_inr_per_100']:.2f}/100 msg, {cheap['accuracy']:.1f}%)")
    if fast:
        print(f"  ⚡ Sabse fast (≤5 pt kam)  : {label(fast)}  (p95 {num(fast['latency_ms']['p95'])} ms, "
              f"median {num(fast['latency_ms']['median'])} ms)")
    if min(s["total"] for s in sums) < 30:
        print("  ⚠️  Kam cases (<30) par result hai - pakka faisla full run (40) ke baad lijiye.")


def print_breakdown(reports, by):
    for stage in ("agent", "e2e"):
        reps = [(d["summary"], d["rows"]) for st, _, d in reports if st == stage]
        if not reps:
            continue
        groups, names = {}, []
        for s, rows in reps:
            name = s["model"] if stage == "agent" else s["strategy"]
            names.append(name)
            for r in rows:
                key = r["case"]["lang"] if by == "language" else r["case"]["scenario"]
                g = groups.setdefault(key, {}).setdefault(name, [0, 0])
                g[0] += 1 if r["outcome"]["passed"] else 0
                g[1] += 1
        rows = []
        for key in sorted(groups):
            row = [key]
            for n in names:
                p, t = groups[key].get(n, [0, 0])
                row.append(f"{p}/{t} ({p / t * 100:.0f}%)" if t else "-")
            rows.append(row)
        table([by.capitalize()] + names, rows, f"PASS % PER {by.upper()} ({stage})")


def print_failures(reports, limit=60):
    rows = []
    for stage, _, d in reports:
        s = d["summary"]
        name = s["model"] if stage != "e2e" else s["strategy"]
        for r in d["rows"]:
            o = r["outcome"]
            if o.get("passed"):
                continue
            if stage == "router":
                why = o.get("error") or f"route: exp {o.get('expected')} got {o.get('route')}"
            elif stage == "retrieval":
                why = f"source {r['case']['expected_source']} not in {o.get('got')}"
            else:
                why = "; ".join(o.get("failed_checks") or []) or (o.get("error") or "")
            rows.append([stage, name[:28], r["case"]["id"], r["case"]["scenario"], why[:110]])
    if rows:
        table(["Stage", "Model / setup", "Case", "Scenario", "Kya galat hua"], rows[:limit],
              f"FAILURES ({len(rows)}{', pehle ' + str(limit) if len(rows) > limit else ''})")
    else:
        print("\nFAILURES: koi failure nahi 🎉")


def show(folder, args):
    stages = [args.stage] if args.stage else list(STAGES)
    reports = load_reports(folder, stages)
    if args.json:
        print(json.dumps({"dir": folder, "summaries": [d["summary"] for _, _, d in reports]},
                         indent=2, ensure_ascii=False))
        return
    print(f"\nResults: {os.path.relpath(folder)}   ({len(reports)} report files)")
    print("Latency = rate-limit wait hata kar. Tokens = agent+router+jev (judge alag). ₹ = eval/pricing.json se.")
    if not reports:
        print("\nIs folder mein abhi koi result nahi hai (run shuru hi hua hai?).")
        return
    for stage in STAGES:
        sums = [d["summary"] for st, _, d in reports if st == stage]
        if sums:
            print_stage(stage, sums)
    if args.by:
        print_breakdown(reports, args.by)
    if args.failures:
        print_failures(reports)
    final = [d["summary"] for st, _, d in reports if st in ("agent", "e2e")]
    if final:
        print_verdict(final)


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

    ap = argparse.ArgumentParser(description="Terminal table for eval results (accuracy / tokens / latency)")
    ap.add_argument("--dir", help="results folder eval/results/<time> (default: latest)")
    ap.add_argument("--stage", choices=list(STAGES))
    ap.add_argument("--by", choices=["scenario", "language"], help="pass %% breakdown")
    ap.add_argument("--failures", action="store_true", help="list failed cases")
    ap.add_argument("--watch", type=int, metavar="SEC", help="refresh every SEC seconds (Ctrl+C to stop)")
    ap.add_argument("--json", action="store_true", help="print the summary blocks as JSON")
    args = ap.parse_args(argv)

    if run_args is not None:
        from eval import run_eval
        sys.argv = ["eval.run_eval", *run_args]
        run_eval.main()
        folder = args.dir or latest_dir()
        if "--resume" in run_args:
            folder = run_args[run_args.index("--resume") + 1]
        print("\n" + "=" * 100)
        show(folder, args)
        return

    folder = args.dir or latest_dir()
    if not folder or not os.path.isdir(folder):
        print("Koi results folder nahi mila. Pehle run karein:  uv run python -m eval.run_eval --stage agent --limit 20")
        sys.exit(1)

    if args.watch:
        try:
            while True:
                os.system("cls" if os.name == "nt" else "clear")
                show(args.dir or latest_dir(), args)
                print(f"\n(har {args.watch}s refresh - Ctrl+C se band)  {time.strftime('%H:%M:%S')}")
                time.sleep(args.watch)
        except KeyboardInterrupt:
            print("\nband.")
        return
    show(folder, args)


if __name__ == "__main__":
    main()
