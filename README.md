# Night Watch

Real-time fraud rule engine for Byte City Bank: spoken English rules in, exact decisions out.
Built for RUET CSE Fest 2K27 AI Hackathon, Mission 01 (Night Watch).

![demo](demo/out/screenshot_05.png)

## What it does

One HTTP service, `GET /health` and `POST /decide`. For every event of a simulated night it:

1. **Orders** events by `seq`. A missing event is waited for up to `gap_timeout_ms`, then given up;
   a late copy gets `409 STALE_SEQ`.
2. **Answers duplicates** with the exact first response; same seq with a different payload gets
   `409 PAYLOAD_MISMATCH`.
3. **Keeps the ledger**: available balances, holds, analyst verdicts (FRAUD releases, LEGIT captures),
   freezes, internal transfers, hold capacity per Dhaka-clock hour, confirmed-fraud payees.
4. **Compiles spoken rules** (SESSION_START and every RULES_UPDATE) into exact condition trees using
   the keyword table, and evaluates them with strict typing (missing facts and type mismatches are false).
5. **Runs the decision pipeline**: money in, frozen, funds, rules, hold capacity, freeze, apply.
6. **Validates** input: `MALFORMED_JSON`, `MISSING_FIELD`, `INVALID_FIELD`, `UNKNOWN_TYPE`,
   `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT`.

## How it is built

- Python 3.12, FastAPI, uvicorn. One process, state in memory, an `asyncio.Lock` per night.
- `app/validate.py` request schema, `app/session.py` ordering + ledger + pipeline,
  `app/features.py` every built-in fact and feature, condition evaluation,
  `app/compiler.py` outcome words + compile cache, `app/heuristic.py` convention-driven parser,
  `app/prompt.py` LLM prompt.
- Rule compiler: the outcome (decision, reason, freeze, stop) is read with regexes, since the desk always
  uses fixed words. The condition is parsed by a parser built on the desk's conventions (Rule Language §1.7).
  If `GEMINI_API_KEY`, `GROQ_API_KEY` or `OPENAI_API_KEY` is set, an LLM compiles the condition and
  the parser is the fallback. Compiled texts are cached across nights.
- When several rules match without a stop, the most severe decision wins (DECLINE > HOLD > APPROVE) and
  reason codes follow evaluation order. The statement does not define this case; this is our reading.

## Run

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8000 --workers 1
curl localhost:8000/health        # {"status":"ok"}
```

Use one worker: night state lives in process memory.

## Test

```bash
.venv/bin/python tests/replay.py problem_set/Night_Watch_Night_0.json            # 7/7 in-process
.venv/bin/python tests/replay.py problem_set/Night_Watch_Night_0.json --url http://localhost:8000
.venv/bin/python tests/test_mechanics.py    # 29 checks: ordering, gaps, duplicates, ledger, validation
.venv/bin/python tests/test_heuristic.py    # 21 rule wordings compiled exactly
.venv/bin/python tests/test_concurrency.py --url http://localhost:8000
# 5 nights at once, each a 30-request shuffled rush on account A-1: 150/150 exact, no overdraft, no leak
```

## Deploy

`render.yaml` deploys on Render's free plan (start command uses `--workers 1`). The service pings its own
`/health` every 4 minutes (`RENDER_EXTERNAL_URL`) so the free instance never sleeps mid-evaluation.
A `Dockerfile` is included for other hosts.

## Demo video

`demo/out/night_watch_demo.mp4`, recorded from `demo/demo.sh` by `demo/render.py`
(pty + pyte + PIL + ffmpeg).
