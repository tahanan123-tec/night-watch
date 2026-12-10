"""Synthetic night exercising ordering, idempotency, ledger, holds, verdicts, freeze
and validation. Run: python tests/test_mechanics.py"""
import asyncio
import json
import sys
import time

import httpx

sys.path.insert(0, __file__.rsplit("/tests/", 1)[0])
from app.main import app  # noqa: E402

SID = "MECH-1"
CUST = {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "account_age_days": 900,
        "last_active_days": 1, "avg_monthly_out": 20000, "home_geo": "Dhaka"}
CUST2 = dict(CUST, id="C-2")


def ts(m, s=0):
    return f"2026-12-10T23:{m:02d}:{s:02d}+06:00"


def ev(seq, typ, minute, **kw):
    e = {"session_id": SID, "seq": seq, "type": typ, "ts": ts(minute), "received_at": ts(minute, 30)}
    e.update(kw)
    return e


def transfer(seq, minute, amount, cp="X-9", rail="NPSB", first_seen=None, cust=CUST, acct="A-1"):
    return ev(seq, "TRANSFER", minute, customer=cust, account_id=acct, amount=amount, rail=rail,
              device_id="D-1", geo="Dhaka",
              counterparty={"account_id": cp, "bank": "B", "name": "N", "first_seen": first_seen})


RULES = {"version": "T", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": [
    {"id": "R-BIG", "priority": 10, "enabled": True,
     "text": "If the amount is more than 40000 Taka, decline it as an account takeover, freeze the account, and don't check any further rules."},
    {"id": "R-MID", "priority": 20, "enabled": True,
     "text": "If the amount is at least 10000 Taka, hold it for the analysts as mule activity and keep checking the rest."},
    {"id": "R-FRAUDPAYEE", "priority": 5, "enabled": True,
     "text": "If the payee has been confirmed as a fraudster by the analysts, decline it as mule activity, and don't check any further rules."},
]}

START = ev(1, "SESSION_START", 0, config={
    "night_start": ts(0), "night_end": "2026-12-11T04:00:00+06:00",
    "hold_capacity_per_hour": 2, "gap_timeout_ms": 1500,
    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                 {"account_id": "A-2", "customer_id": "C-2", "balance": 5000}],
    "rules": RULES})

failures = []


def check(label, r, status=200, **want):
    body = r.json()
    ok = r.status_code == status
    for k, v in want.items():
        if body.get(k) != v:
            ok = False
    print(("ok   " if ok else "FAIL ") + label, "" if ok else f"-> {r.status_code} {json.dumps(body)}")
    if not ok:
        failures.append(label)


async def main():
    c = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=10)
    post = lambda e: c.post("/decide", content=json.dumps(e))  # noqa: E731

    check("unknown session", await post(transfer(2, 1, 100) | {"session_id": "NOPE"}), 400, error="UNKNOWN_SESSION")
    check("malformed", await c.post("/decide", content=b"{oops"), 400, error="MALFORMED_JSON")
    check("start", await post(START), decision="ACK")
    check("dup start", await post(START), decision="ACK")
    check("bad amount", await post(transfer(2, 1, -5)), 400, error="INVALID_FIELD")
    check("missing field", await post({k: v for k, v in transfer(2, 1, 5).items() if k != "rail"}), 400, error="MISSING_FIELD")
    check("unknown type", await post(ev(2, "WIRE", 1)), 400, error="UNKNOWN_TYPE")
    check("unknown account", await post(transfer(2, 1, 5, acct="A-404")), 400, error="UNKNOWN_ACCOUNT")
    check("internal unknown cp", await post(transfer(2, 1, 5, rail="INTERNAL", cp="A-404")), 400, error="UNKNOWN_ACCOUNT")
    check("bad ts", await post(transfer(2, 1, 5) | {"ts": "2026-12-10 23:01:00"}), 400, error="INVALID_FIELD")

    # out of order: 3 then 2 (both answered once 2 arrives)
    r3, r2 = await asyncio.gather(post(transfer(3, 3, 1000)), post(transfer(2, 2, 15000)))
    check("seq2 hold (capacity 1/2)", r2, decision="HOLD", reason_codes=["MULE_ACTIVITY"], balance_after=85000)
    check("seq3 approve after hold", r3, decision="APPROVE", balance_after=84000)
    check("dup seq2 same answer", await post(transfer(2, 2, 15000)), decision="HOLD", balance_after=85000)
    check("dup seq2 different payload", await post(transfer(2, 2, 15001)), 409, error="PAYLOAD_MISMATCH")

    check("seq4 hold (capacity 2/2)", await post(transfer(4, 4, 12000)), decision="HOLD", balance_after=72000)
    check("seq5 capacity exceeded", await post(transfer(5, 5, 11000)), decision="APPROVE",
          reason_codes=["HOLD_CAPACITY_EXCEEDED"], matched_rules=["R-MID"], balance_after=61000)

    # verdicts: FRAUD on seq2 releases 15000 and marks X-9 fraud; LEGIT on seq4 captures
    check("verdict fraud", await post(ev(6, "ANALYST_VERDICT", 6, ref_seq=2, verdict="FRAUD")), decision="ACK")
    check("verdict legit", await post(ev(7, "ANALYST_VERDICT", 7, ref_seq=4, verdict="LEGIT")), decision="ACK")
    check("verdict repeat", await post(ev(8, "ANALYST_VERDICT", 8, ref_seq=2, verdict="FRAUD")), decision="ACK")
    check("confirmed fraud payee", await post(transfer(9, 9, 100)), decision="DECLINE",
          matched_rules=["R-FRAUDPAYEE"], balance_after=76000)

    # seq 10 is lost; seq 11 waits for the gap timeout, then 10 is stale
    t0 = time.monotonic()
    r = await post(transfer(11, 11, 500, cp="X-1"))
    waited = time.monotonic() - t0
    check(f"gap given up after {waited:.2f}s", r, decision="APPROVE", balance_after=75500)
    if not (1.4 <= waited <= 2.5):
        failures.append("gap timing")
    check("late copy stale", await post(transfer(10, 10, 500, cp="X-1")), 409, error="STALE_SEQ")

    # freeze, then frozen decline, money in still credited
    check("big -> decline+freeze", await post(transfer(12, 12, 50000, cp="X-1")), decision="DECLINE",
          actions=[{"type": "FREEZE", "account_id": "A-1"}], balance_after=75500)
    check("frozen", await post(transfer(13, 13, 10, cp="X-1")), decision="DECLINE", reason_codes=["ACCOUNT_FROZEN"])
    check("salary into frozen", await post(ev(14, "SALARY_CREDIT", 14, customer=CUST, account_id="A-1",
                                              amount=1000, source="ACME")), decision="APPROVE", balance_after=76500)
    # insufficient funds on A-2, then internal transfer A-2 -> A-1 after credit
    check("insufficient", await post(transfer(15, 15, 6000, cp="X-1", cust=CUST2, acct="A-2")),
          decision="DECLINE", reason_codes=["INSUFFICIENT_FUNDS"], balance_after=5000)
    check("internal approve", await post(transfer(16, 16, 4000, cp="A-1", rail="INTERNAL", cust=CUST2, acct="A-2")),
          decision="APPROVE", balance_after=1000)
    check("A-1 got internal credit", await post(ev(17, "REMITTANCE_IN", 17, customer=CUST, account_id="A-1",
                                                   amount=1, source_country="AE")), balance_after=80501)
    check("end", await post(ev(18, "SESSION_END", 18)), decision="ACK")
    await c.aclose()
    print("\nALL OK" if not failures else f"\n{len(failures)} FAILED: {failures}")


asyncio.run(main())
