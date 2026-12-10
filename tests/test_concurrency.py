"""Concurrency + isolation: 5 nights at once, each with a 30-request rush on one account,
sent in shuffled order within 100 ms. Every night uses account id A-1 with a different
opening balance, so any state leak between nights shows up as a wrong balance.

Run: python tests/test_concurrency.py [--url http://host]"""
import asyncio
import json
import random
import sys
import time
import uuid

import httpx

sys.path.insert(0, __file__.rsplit("/tests/", 1)[0])

NIGHTS, RUSH, AMOUNT = 5, 30, 5000
CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 1, "avg_monthly_out": 20000, "home_geo": "Dhaka"}
RULES = {"version": "C", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
    {"id": "R-BIG", "priority": 10, "enabled": True,
     "text": "If the amount is at least 50000 Taka, decline it as an account takeover, and don't check any further rules."}]}


def ts(sec):
    return f"2026-12-10T23:{sec // 60:02d}:{sec % 60:02d}+06:00"


async def night(client, n, results):
    sid = f"CONC-{n}-{uuid.uuid4().hex[:6]}"
    opening = 60000 + n * 10000          # 60000, 70000, ... different per night
    start = {"session_id": sid, "seq": 1, "type": "SESSION_START", "ts": ts(0), "received_at": ts(0),
             "config": {"night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
                        "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                        "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": opening}],
                        "rules": RULES}}
    r = await client.post("/decide", json=start)
    assert r.json()["decision"] == "ACK", r.text
    events = [{"session_id": sid, "seq": s, "type": "TRANSFER", "ts": ts(s * 2), "received_at": ts(s * 2 + 1),
               "customer": CUST, "account_id": "A-1", "amount": AMOUNT, "rail": "NPSB",
               "device_id": "D-1", "geo": "Dhaka",
               "counterparty": {"account_id": "X-1", "bank": "B", "name": "N", "first_seen": "2026-01-01"}}
              for s in range(2, RUSH + 2)]
    random.shuffle(events)

    async def send(e):
        await asyncio.sleep(random.uniform(0, 0.1))
        return e["seq"], await client.post("/decide", json=e)

    t0 = time.monotonic()
    answers = await asyncio.gather(*(send(e) for e in events))
    elapsed = time.monotonic() - t0
    bad = 0
    balance = opening
    for seq, resp in sorted(answers):
        body = resp.json()
        if balance >= AMOUNT:
            balance -= AMOUNT
            want = ("APPROVE", ["NONE"], balance)
        else:
            want = ("DECLINE", ["INSUFFICIENT_FUNDS"], balance)
        got = (body.get("decision"), body.get("reason_codes"), body.get("balance_after"))
        if got != want:
            bad += 1
            print(f"  night {n} seq {seq}: HTTP {resp.status_code} {resp.text[:60]} got {got} want {want}")
    results.append((n, opening, bad, elapsed, balance))


async def main(url):
    if url:
        client = httpx.AsyncClient(base_url=url, timeout=15,
                                   limits=httpx.Limits(max_connections=500, max_keepalive_connections=500))
    else:
        from app.main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=15)
    results = []
    t0 = time.monotonic()
    await asyncio.gather(*(night(client, n, results) for n in range(NIGHTS)))
    total = time.monotonic() - t0
    await client.aclose()
    fails = 0
    for n, opening, bad, elapsed, final in sorted(results):
        fails += bad
        print(f"{'ok  ' if not bad else 'FAIL'} night {n}: opening {opening:>6}, {RUSH} concurrent transfers "
              f"-> {RUSH - bad}/{RUSH} exact, final balance {final}, {elapsed:.2f}s")
    print(f"\n{NIGHTS} nights x {RUSH} requests in parallel ({NIGHTS * RUSH} total) in {total:.2f}s: "
          + ("no overdraft, no state leak, ALL OK" if not fails else f"{fails} wrong answers"))
    return fails


if __name__ == "__main__":
    url = sys.argv[sys.argv.index("--url") + 1] if "--url" in sys.argv else None
    sys.exit(1 if asyncio.run(main(url)) else 0)
