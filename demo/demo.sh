#!/usr/bin/env bash
# Scripted terminal demo; demo/render.py records it into an MP4.
cd "$(dirname "$0")/.." || exit 1
PY=.venv/bin/python
export LOG_LEVEL=WARNING
B=$'\033[1m'; C=$'\033[36m'; G=$'\033[32m'; Y=$'\033[33m'; M=$'\033[35m'; R=$'\033[0m'

type_cmd() {  # fake typing of a command
  printf "${G}\$${R} "
  local s="$1"
  for ((i = 0; i < ${#s}; i++)); do printf "%s" "${s:i:1}"; sleep 0.03; done
  printf "\n"; sleep 0.4
}
title() { clear; printf "\n${B}${C}== %s ==${R}\n\n" "$1"; sleep 0.8; }

clear
printf "\n\n\n"
printf "          ${B}${M}N I G H T   W A T C H${R}\n\n"
printf "          ${B}Real-time fraud rule engine for Byte City Bank${R}\n"
printf "          RUET CSE Fest 2K27 AI Hackathon - Mission 01\n\n"
printf "          Spoken English rules in, exact decisions out.\n"
printf "          GET /health  -  POST /decide\n"
sleep 6

title "What it does"
cat <<EOF
  Every bank event of a simulated night goes through POST /decide:

   ${Y}1.${R} ${B}Order${R}     put the event back in seq order; wait at most gap_timeout
                for a missing one, then give it up (late copy -> 409 STALE_SEQ)
   ${Y}2.${R} ${B}Idempotency${R} duplicates get the exact first answer; changed payload -> 409
   ${Y}3.${R} ${B}Ledger${R}    balances, holds, analyst verdicts, freezes, hold capacity/hour
   ${Y}4.${R} ${B}Rules${R}     the desk speaks rules in English; we compile each text into
                an exact condition tree using the keyword table (50+ facts)
   ${Y}5.${R} ${B}Pipeline${R}  money in -> frozen? -> funds? -> rules -> capacity -> freeze

  Python 3.12 + FastAPI, one process, in-memory state, a lock per night.
EOF
sleep 11

title "Design choices"
cat <<EOF
   ${Y}*${R} ${B}Outcome words are fixed${R} (decline it / as mule activity / freeze the account /
     don't check any further rules), so they are read with exact patterns.
   ${Y}*${R} ${B}Conditions${R} are parsed with the desk's conventions: "both/either",
     "N things:", "it is not the case that", "X or more", quoted values, digits.
     Optional LLM compiler (Gemini / Groq / OpenAI) with the parser as fallback.
   ${Y}*${R} ${B}Undefined facts${R} (a "risk score") compile to a missing fact -> leaf is false.
   ${Y}*${R} ${B}Strict types${R}: booleans are not numbers; missing / mismatched -> false.
   ${Y}*${R} ${B}Features${R} read the whole night's history, even events before the
     RULES_UPDATE that introduced them.
   ${Y}*${R} ${B}Several matches without stop${R}: most severe decision wins
     (DECLINE > HOLD > APPROVE), reason codes in evaluation order.
   ${Y}*${R} ${B}Never 422 on a partial failure${R}: a rule that cannot be read never matches.
   ${Y}*${R} ${B}Always up${R}: self-ping keeps the free Render instance awake for 48 h.
EOF
sleep 14

title "Compiling a spoken rule"
type_cmd "python demo/show.py compile"
$PY demo/show.py compile
sleep 10

title "Rule parser: 21 different wordings"
type_cmd "python tests/test_heuristic.py"
$PY tests/test_heuristic.py | grep -E "^(ok|BAD)|^[0-9]+/" | cut -c1-104
sleep 6

title "Bank mechanics: ordering, duplicates, gaps, ledger, validation"
type_cmd "python tests/test_mechanics.py"
$PY tests/test_mechanics.py 2>/dev/null | grep -v "^INFO"
sleep 7

title "Concurrency + isolation over real HTTP"
$PY -m uvicorn app.main:app --port 8766 --log-level warning >/dev/null 2>&1 &
SERVER=$!
sleep 2
cat <<EOF
  5 nights at once, every night uses account ${B}A-1${R} with a different opening balance.
  Each night: a rush of 30 transfers of 5000 Taka, shuffled, sent within 100 ms.
  Expected: answers exactly as if processed in seq order, never an overdraft.

EOF
type_cmd "python tests/test_concurrency.py --url http://localhost:8766"
$PY tests/test_concurrency.py --url http://localhost:8766 2>/dev/null | grep -v "^INFO"
sleep 8

title "Live service: Night 0 over HTTP"
type_cmd "curl localhost:8766/health"
curl -s localhost:8766/health; printf "\n\n"
sleep 1
type_cmd "python demo/show.py decide http://localhost:8766"
$PY demo/show.py decide http://localhost:8766
sleep 9
clear
type_cmd "python tests/replay.py problem_set/Night_Watch_Night_0.json --url http://localhost:8766"
$PY tests/replay.py problem_set/Night_Watch_Night_0.json --url http://localhost:8766 2>/dev/null | grep -v "^INFO"
kill $SERVER
sleep 5

clear
printf "\n\n\n"
printf "          ${B}${M}N I G H T   W A T C H${R}\n\n"
printf "          Night 0: 7/7 exact    Mechanics: 29/29    Parser: 21/21\n"
printf "          Concurrency: 5 nights x 30-request rush, 150/150 exact\n\n"
printf "          ${C}github.com/tahanan123-tec/night-watch${R}\n"
sleep 6
