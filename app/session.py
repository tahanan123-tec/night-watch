"""One simulated night: ordering, idempotency, ledger and the decision pipeline
(Problem Statement §6, §10)."""
import asyncio
import json
import logging
import time

from . import compiler
from .features import MISSING, fact_value, cond_facts, eval_cond, is_known
from .validate import MONEY_IN, MONEY_OUT, MONEY, parse_ts

log = logging.getLogger("session")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def payload_key(ev):
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"},
                      sort_keys=True, ensure_ascii=False)


def _fmt(v):
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    return json.dumps(v, ensure_ascii=False) if isinstance(v, str) else str(v)


class Session:
    def __init__(self, sid, config):
        self.id = sid
        self.config = config
        self.gap_timeout = config.get("gap_timeout_ms", 1500) / 1000.0
        self.hold_cap = config.get("hold_capacity_per_hour", 0)
        self.balance = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.frozen = set()
        self.holds = {}          # seq -> {"account", "amount", "to", "open"}
        self.hold_used = {}      # hour bucket -> count
        self.fraud_payees = set()
        self.history = []        # [{"ev", "t"}] processed valid events, seq order
        self.by_seq = {}         # seq -> processed event
        self.ruleset = {"default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}

        self.stored = {}         # seq -> (status, body, key)
        self.pending = {}        # seq -> (key, ev, future)
        self.given_up = set()
        self.next_seq = 1
        self.lock = asyncio.Lock()
        self.gap_task = None
        self.gap_since = None
        self.gap_for = None
        self.last_used = time.monotonic()

    # ordering ---------------------------------------------------------------

    async def submit(self, ev):
        self.last_used = time.monotonic()
        seq = ev["seq"]
        key = payload_key(ev)
        if seq in self.stored:
            status, body, k = self.stored[seq]
            return (status, body) if k == key else (409, {"error": "PAYLOAD_MISMATCH"})
        if seq in self.pending:
            k, _, fut = self.pending[seq]
            if k != key:
                return 409, {"error": "PAYLOAD_MISMATCH"}
            return await asyncio.shield(fut)
        if seq in self.given_up or seq < self.next_seq:
            return 409, {"error": "STALE_SEQ"}
        if ev["type"] in ("RULES_UPDATE", "SESSION_START"):
            rules = ev.get("rules") if ev["type"] == "RULES_UPDATE" else ev["config"].get("rules")
            if isinstance(rules, dict):
                compiler.prefetch(rules)
        fut = asyncio.get_running_loop().create_future()
        self.pending[seq] = (key, ev, fut)
        await self._drain()
        return await asyncio.shield(fut)

    async def _drain(self):
        async with self.lock:
            while self.next_seq in self.pending:
                seq = self.next_seq
                key, ev, fut = self.pending[seq]
                try:
                    status, body = await self._process(ev)
                except Exception as e:  # noqa: BLE001  never take the server down
                    log.exception("processing failed: %r", e)
                    status, body = 200, dict(ACK)
                self.stored[seq] = (status, body, key)
                del self.pending[seq]
                self.next_seq += 1
                if not fut.done():
                    fut.set_result((status, body))
            if self.pending:
                if self.gap_for != self.next_seq:
                    self.gap_for = self.next_seq
                    self.gap_since = time.monotonic()
                if self.gap_task is None or self.gap_task.done():
                    self.gap_task = asyncio.ensure_future(self._gap_watch())
            else:
                self.gap_for = None

    async def _gap_watch(self):
        while True:
            if not self.pending or self.gap_since is None:
                return
            wait = self.gap_since + self.gap_timeout - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
                continue
            async with self.lock:
                if self.pending and self.next_seq not in self.pending \
                        and time.monotonic() >= self.gap_since + self.gap_timeout:
                    low = min(self.pending)
                    for s in range(self.next_seq, low):
                        self.given_up.add(s)
                    self.next_seq = low
                    self.gap_for = None
            await self._drain()
            if not self.pending:
                return

    # processing ------------------------------------------------------------

    async def _process(self, ev):
        t = parse_ts(ev["ts"])
        typ = ev["type"]
        status, body = 200, dict(ACK)
        if typ == "SESSION_START":
            status, body = await self._load_rules(ev["config"]["rules"], first=True)
        elif typ == "RULES_UPDATE":
            status, body = await self._load_rules(ev["rules"], first=False)
        elif typ == "ANALYST_VERDICT":
            self._verdict(ev)
        elif typ in MONEY:
            body = self._money(ev, t)
        self.history.append({"ev": ev, "t": t})
        self.by_seq[ev["seq"]] = ev
        return status, body

    async def _load_rules(self, rules, first):
        try:
            compiled = await asyncio.wait_for(compiler.compile_ruleset(rules), timeout=7.0)
        except Exception as e:  # noqa: BLE001
            log.error("ruleset compile failed: %r", e)
            if first:
                d = rules.get("default") or {}
                self.ruleset = {"default": {"decision": d.get("decision", "APPROVE"),
                                            "reason": d.get("reason", "NONE")}, "rules": []}
            return 422, {"error": "COMPILATION_FAILED"}
        self.ruleset = compiled
        return 200, dict(ACK)

    def _verdict(self, ev):
        ref = ev["ref_seq"]
        if ref >= ev["seq"]:
            return
        hold = self.holds.get(ref)
        if hold and hold["open"]:
            hold["open"] = False
            if ev["verdict"] == "FRAUD":
                self.balance[hold["account"]] += hold["amount"]
            elif hold["to"] is not None:
                self.balance[hold["to"]] += hold["amount"]
        if ev["verdict"] == "FRAUD":
            ref_ev = self.by_seq.get(ref)
            if ref_ev and ref_ev.get("type") == "TRANSFER":
                self.fraud_payees.add(ref_ev["counterparty"]["account_id"])

    def _money(self, ev, t):
        acct, amt = ev["account_id"], ev["amount"]
        if ev["type"] in MONEY_IN:
            self.balance[acct] += amt
            return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [],
                    "actions": [], "balance_after": self.balance[acct], "facts": {},
                    "explanation": f"APPROVE: money coming in ({ev['type']}) is always credited."}
        if acct in self.frozen:
            return {"decision": "DECLINE", "reason_codes": ["ACCOUNT_FROZEN"], "matched_rules": [],
                    "actions": [], "balance_after": self.balance[acct], "facts": {},
                    "explanation": "DECLINE: the source account is frozen."}
        if self.balance[acct] < amt:
            return {"decision": "DECLINE", "reason_codes": ["INSUFFICIENT_FUNDS"],
                    "matched_rules": [], "actions": [], "balance_after": self.balance[acct],
                    "facts": {},
                    "explanation": f"DECLINE: available balance {self.balance[acct]} is lower than {amt}."}

        # step 4: rule engine
        ctx = {"balance": self.balance[acct], "fraud_payees": self.fraud_payees}
        cache = {}

        def get(name):
            if name not in cache:
                cache[name] = fact_value(name, ev, t, self.history, ctx) if is_known(name) else MISSING
            return cache[name]

        rules = self.ruleset["rules"]
        fact_names = []
        for r in rules:
            cond_facts(r["when"], fact_names)
        facts = {}
        for n in fact_names:
            if n.startswith("event.") or not is_known(n):
                continue
            v = get(n)
            facts[n] = None if v is MISSING else v

        matched = []
        for r in rules:
            if eval_cond(r["when"], get):
                matched.append(r)
                if r["stop"]:
                    break
        if matched:
            decision = max((r["decision"] for r in matched), key=lambda d: SEVERITY[d])
            reasons = []
            for r in matched:
                if r["reason"] not in reasons:
                    reasons.append(r["reason"])
            if len(reasons) > 1 and "NONE" in reasons:
                reasons.remove("NONE")
        else:
            decision = self.ruleset["default"]["decision"]
            reasons = [self.ruleset["default"]["reason"]]
        matched_ids = [r["id"] for r in matched]
        rule_decision = decision

        # step 5: hold capacity
        bucket = t // 3600
        if decision == "HOLD":
            if self.hold_used.get(bucket, 0) >= self.hold_cap:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.hold_used[bucket] = self.hold_used.get(bucket, 0) + 1

        # step 6: freeze
        actions = []
        if decision == "DECLINE" and any(r["decision"] == "DECLINE" and r["freeze"] for r in matched):
            actions = [{"type": "FREEZE", "account_id": acct}]
            self.frozen.add(acct)

        # step 7: apply
        to = None
        if ev["type"] == "TRANSFER" and ev["rail"] == "INTERNAL":
            to = ev["counterparty"]["account_id"]
        if decision == "APPROVE":
            self.balance[acct] -= amt
            if to is not None:
                self.balance[to] += amt
        elif decision == "HOLD":
            self.balance[acct] -= amt
            self.holds[ev["seq"]] = {"account": acct, "amount": amt, "to": to, "open": True}

        if matched_ids:
            why = f"{rule_decision} by {', '.join(matched_ids)} ({', '.join(r['reason'] for r in matched)})"
        else:
            why = f"{rule_decision} by default (no rule matched)"
        if reasons == ["HOLD_CAPACITY_EXCEEDED"]:
            why += "; hold capacity for this hour used up, approved instead"
        if actions:
            why += "; account frozen"
        if facts:
            why += "; facts: " + ", ".join(f"{k}={_fmt(v)}" for k, v in facts.items())
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                "actions": actions, "balance_after": self.balance[acct], "facts": facts,
                "explanation": why + "."}
