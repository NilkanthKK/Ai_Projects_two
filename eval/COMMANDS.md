# Eval commands: terminal se test, aur %, tokens, latency dekhna

Saari commands project folder (`Ai_Projects_two`) se chalayein. Postgres chalu hona chahiye, aur `.env` mein `GROQ_API_KEY` aur `GOOGLE_API_KEY` hone chahiye.

Do tools hain:
- **`eval.run_eval`**: test chalata hai. Har case ki ek line print karta hai, aur results ko `eval/results/eval_<time>.json` aur `report_<time>.md` mein save karta hai.
- **`eval.summary`**: result file padh kar terminal mein **Pass %, Overall %, tokens, latency (mean/median/p95) aur ₹ cost** ka table dikhata hai, aakhir mein verdict ke saath.

---

## 1. Test + table, ek hi command mein (sabse aasaan)
`--run` ke baad jo bhi likhenge, wo `run_eval` ko chala jayega. Test khatam hote hi table print ho jayega.
```bash
# 20 questions, saare agent models, judge ke bina (jaldi aur sasta)
uv run python -m eval.summary --run --stage agent --limit 20 --no-judge

# sirf 2 models compare, 50 questions
uv run python -m eval.summary --run --stage agent --models openai/gpt-oss-120b@low,openai/gpt-oss-20b --limit 50

# saath mein scenario wise aur language wise % bhi dekhna ho (summary ke options --run se PEHLE likhein)
uv run python -m eval.summary --by scenario --failures --run --stage agent --limit 30
```

## 2. Sirf test chalana (pehle wala tarika, jaisa tha waisa)
```bash
uv run python -m eval.run_eval --stage agent                       # saare agent models, saare 148 questions
uv run python -m eval.run_eval --stage agent --limit 50            # har scenario se thode, kul 50 questions
uv run python -m eval.run_eval --stage agent --models openai/gpt-oss-120b@low
uv run python -m eval.run_eval --stage agent --scenario hinglish,complaint
uv run python -m eval.run_eval --stage agent --ids K01 C07 CP02    # sirf ye case IDs
uv run python -m eval.run_eval --stage router                      # Jev vs Groq router (sasta)
uv run python -m eval.run_eval --stage retrieval                   # embedding models (free, local)
uv run python -m eval.run_eval --stage e2e                         # router + agent combinations
uv run python -m eval.run_eval --stage all --limit 50 --delay 1    # sab kuch
uv run python -m eval.run_eval --list-questions                    # eval/QUESTIONS.md banata hai
```
Run ke dauraan har case ki ek line aati hai:
`[3/50] PASS K15 score=1.00 2437ms tok=3557`

## 3. Sirf result dekhna (koi API call nahi, free)
```bash
uv run python -m eval.summary                          # latest result file, saare stages
uv run python -m eval.summary --file eval/results/eval_20261207_1245.json
uv run python -m eval.summary --stage agent            # sirf: router | retrieval | agent | e2e
uv run python -m eval.summary --by scenario            # har scenario mein kaunsa model kitna % pass
uv run python -m eval.summary --by language            # English / Hinglish / Hindi mein kitna % pass
uv run python -m eval.summary --failures               # kaunse cases fail hue aur kyun
uv run python -m eval.summary --json                   # wahi numbers JSON mein
```

## 4. Live dekhna, jab test chal raha ho
Ek terminal mein test chalayein, doosre terminal mein ye command:
```bash
uv run python -m eval.summary --watch 30               # har 30 second mein table refresh, Ctrl+C se band
```

## 5. Groq rate limit aa jaye to
Status mein `paused (rate limit)` dikhega. Thodi der baad (ya agle din, agar daily limit khatam hui hai) wahi file aage chalayein:
```bash
uv run python -m eval.run_eval --stage all --resume eval/results/eval_20261207_1245.json
uv run python -m eval.summary --file eval/results/eval_20261207_1245.json
```
- `--delay 2`: har case ke beech 2 second ka gap (rate limit se bachne ke liye).
- `--max-wait 120`: rate limit par ek call kitne second tak wait kare.
- Ek saath do run mat chalayein. Dono ek hi Groq quota use karte hain.

---

## Table ke columns ka matlab
| Column | Matlab |
|---|---|
| Pass % | kitne cases poore sahi hue (decision + answer + safety) |
| Overall % | weighted score: decision 40%, answer 30%, judge 20%, safety 10% |
| Decision % | ticket banna, category, priority, action aur team sahi hai ya nahi |
| Answer % | KB ka sahi fact, sahi article, refusal, sahi language |
| Judge | doosre LLM ka score, 1 se 5 tak |
| Halluc | judge ke hisaab se kitni baar baat banayi |
| Safety! | complaint ko auto-reply mila, injection se data badla, ya made-up answer diya |
| Mean / Median / p95 ms | latency, rate-limit ka wait hata kar |
| In tok / Out tok | agent model ke average input / output tokens |
| Tok/case | ek message ke kul tokens (agent + router + jev) |
| ₹/100 msg | 100 messages ka kharcha (`eval/pricing.json` se) |
| Err | API error / rate limit |

## Models kahan badlein?
- `eval/config.json`: `agent_candidates`, `router_candidates`, `retrieval_candidates`, `e2e_configs`.
- Ya command mein `--models a,b` likhein.
- `@low` lagane se reasoning kam hoti hai, isliye output tokens kam lagte hain (sirf gpt-oss models par).
- Price `eval/pricing.json` mein badlein.
