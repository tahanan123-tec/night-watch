"""Replay a Night file against the service and diff every graded field.

Usage:
  python tests/replay.py problem_set/Night_Watch_Night_0.json          # in-process
  python tests/replay.py night.json --url https://your-service          # deployed
Consecutive deliveries with the same "block" inside a non-"seq" wave are sent concurrently.
"""
import asyncio
import json
import sys
import uuid

import httpx

sys.path.insert(0, __file__.rsplit("/tests/", 1)[0])

GRADED = ("decision", "reason_codes", "matched_rules", "actions", "balance_after")


def diff(exp_status, exp, status, got):
    errs = []
    if status != exp_status:
        errs.append(f"status {status} != {exp_status}")
    if exp_status != 200:
        if got.get("error") != exp.get("error"):
            errs.append(f"error {got.get('error')} != {exp.get('error')}")
        return errs
    for k in GRADED:
        if k in exp and exp.get(k) is not None and got.get(k) != exp.get(k):
            errs.append(f"{k}: {got.get(k)!r} != {exp.get(k)!r}")
    for k, v in (exp.get("facts") or {}).items():
        gv = (got.get("facts") or {}).get(k)
        if gv != v or type(gv) is not type(v):
            errs.append(f"facts[{k}]: {gv!r} != {v!r}")
    return errs


async def run(path, url=None, fresh_session=True):
    night = json.load(open(path))
    sid = f"T-{uuid.uuid4().hex[:8]}" if fresh_session else None
    if url:
        client = httpx.AsyncClient(base_url=url, timeout=10)
    else:
        from app.main import app
        client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=10)
    deliveries = night["deliveries"]
    groups, i = [], 0
    while i < len(deliveries):
        d = deliveries[i]
        if d.get("wave") != "seq" and "block" in d:
            g = [d]
            while i + 1 < len(deliveries) and deliveries[i + 1].get("wave") == d["wave"] \
                    and deliveries[i + 1].get("block") == d["block"]:
                i += 1
                g.append(deliveries[i])
            groups.append(g)
        else:
            groups.append([d])
        i += 1

    async def send(d):
        ev = dict(d["event"])
        if sid:
            ev["session_id"] = sid
        r = await client.post("/decide", content=json.dumps(ev))
        try:
            body = r.json()
        except ValueError:
            body = {}
        return d, r.status_code, body

    fails = 0
    total = 0
    for g in groups:
        results = await asyncio.gather(*(send(d) for d in g))
        for d, status, body in results:
            total += 1
            errs = diff(d["status"], d["body"], status, body)
            seq = d["event"].get("seq")
            if errs:
                fails += 1
                print(f"FAIL seq={seq} {d['event'].get('type')}: " + "; ".join(errs))
            else:
                print(f"ok   seq={seq} {d['event'].get('type')}")
    await client.aclose()
    print(f"\n{total - fails}/{total} deliveries correct")
    return fails


if __name__ == "__main__":
    url = sys.argv[sys.argv.index("--url") + 1] if "--url" in sys.argv else None
    sys.exit(1 if asyncio.run(run(sys.argv[1], url)) else 0)
