"""Turn a spoken ruleset into compiled rules (Rule Language §1).

The outcome (decision, reason, freeze, stop) is said with fixed words, so it is
read with regexes. The condition is compiled by an LLM when an API key is
configured, otherwise (or on failure) by the heuristic parser in heuristic.py.
Every compiled text is cached, so a ruleset repeated across nights costs nothing.
"""
import asyncio
import json
import logging
import os
import re

import httpx

from .features import is_known
from .prompt import SYSTEM_PROMPT
from . import heuristic

log = logging.getLogger("compiler")

DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
REASONS = {"ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM", "CARD_TESTING",
           "DORMANT_REACTIVATION", "NONE"}
OPS = {"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"}


class CompileError(Exception):
    pass


def _clean(text):
    return (text.replace("\u2019", "'").replace("\u2018", "'")
            .replace("\u201c", '"').replace("\u201d", '"'))


def _unquoted(text):
    return re.sub(r'"[^"]*"', '""', text)


def parse_outcome(text):
    t = _unquoted(_clean(text)).lower()
    found = [(m.start(), d) for d, pat in (
        ("APPROVE", r"\bapprove it\b"), ("HOLD", r"\bhold it\b"), ("DECLINE", r"\bdecline it\b"))
        for m in re.finditer(pat, t)]
    if not found:
        found = [(m.start(), d) for d, pat in (
            ("APPROVE", r"\bapprove"), ("HOLD", r"\bhold\b"), ("DECLINE", r"\bdecline"))
            for m in re.finditer(pat, t)]
    decisions = {d for _, d in found}
    decision = decisions.pop() if len(decisions) == 1 else None

    reasons = set()
    for code, pat in (
        ("ACCOUNT_TAKEOVER", r"as an? account takeover"),
        ("MULE_ACTIVITY", r"as (?:a )?mule activity"),
        ("SOCIAL_ENGINEERING_SCAM", r"as an? social engineering scam"),
        ("CARD_TESTING", r"as (?:a )?card testing"),
        ("DORMANT_REACTIVATION", r"as an? dormant reactivation"),
        ("NONE", r"with no fraud reason"),
    ):
        if re.search(pat, t):
            reasons.add(code)
    reason = reasons.pop() if len(reasons) == 1 else None

    freeze = bool(re.search(r"freez(?:e|ing) the account", t))
    stop = None
    if re.search(r"(?:don't|do not|not) check any further rules", t):
        stop = True
    elif re.search(r"keep checking the rest", t):
        stop = False
    return decision, reason, freeze, stop


def validate_cond(c, depth=0):
    if depth > 12 or not isinstance(c, dict):
        raise CompileError("bad condition")
    if "all" in c or "any" in c:
        k = "all" if "all" in c else "any"
        if not isinstance(c[k], list):
            raise CompileError("bad group")
        return {k: [validate_cond(x, depth + 1) for x in c[k]]}
    if "not" in c:
        return {"not": validate_cond(c["not"], depth + 1)}
    fact, op = c.get("fact"), c.get("op")
    if not isinstance(fact, str) or op not in OPS:
        raise CompileError("bad leaf")
    value = c.get("value")
    if op in ("in", "not_in", "contains_any") and not isinstance(value, list):
        raise CompileError("list op without list")
    if not is_known(fact):
        fact = "undefined." + fact.split("undefined.")[-1]
    return {"fact": fact, "op": op, "value": value}


# LLM -----------------------------------------------------------------------

def _provider():
    if os.getenv("GEMINI_API_KEY"):
        return "gemini"
    if os.getenv("GROQ_API_KEY"):
        return "groq"
    if os.getenv("OPENAI_API_KEY"):
        return "openai"
    return None


_client = None


def _http():
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=httpx.Timeout(7.0))
    return _client


def _extract_json(s):
    s = s.strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?", "", s).rstrip("`").strip()
    i, j = s.find("{"), s.rfind("}")
    return json.loads(s[i:j + 1])


async def _llm(text):
    prov = _provider()
    user = f"Text: {json.dumps(text, ensure_ascii=False)}\nOutput:"
    if prov == "gemini":
        model = os.getenv("LLM_MODEL", "gemini-2.5-flash")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        body = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": 0, "responseMimeType": "application/json",
                                 "thinkingConfig": {"thinkingBudget": 0}},
        }
        r = await _http().post(url, json=body, headers={"x-goog-api-key": os.environ["GEMINI_API_KEY"]})
        r.raise_for_status()
        out = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    else:
        if prov == "groq":
            url = "https://api.groq.com/openai/v1/chat/completions"
            key = os.environ["GROQ_API_KEY"]
            model = os.getenv("LLM_MODEL", "llama-3.3-70b-versatile")
        else:
            url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1") + "/chat/completions"
            key = os.environ["OPENAI_API_KEY"]
            model = os.getenv("LLM_MODEL", "gpt-4.1-mini")
        body = {"model": model, "temperature": 0,
                "response_format": {"type": "json_object"},
                "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                             {"role": "user", "content": user}]}
        r = await _http().post(url, json=body, headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        out = r.json()["choices"][0]["message"]["content"]
    return _extract_json(out)


# compile -------------------------------------------------------------------

_cache = {}          # text -> asyncio.Task resolving to compiled rule body
_heur_used = set()   # texts compiled by the fallback (retried with LLM next time)


async def _compile_text(text):
    decision, reason, freeze, stop = parse_outcome(text)
    when = None
    if _provider():
        for attempt in range(2):
            try:
                res = await asyncio.wait_for(_llm(text), timeout=6.0 if attempt == 0 else 3.0)
                when = validate_cond(res["when"])
                decision = decision or res.get("decision")
                reason = reason or res.get("reason")
                if stop is None:
                    stop = bool(res.get("stop"))
                break
            except Exception as e:  # noqa: BLE001
                log.warning("LLM compile failed (attempt %d): %r", attempt + 1, e)
    if when is None:
        when = validate_cond(heuristic.parse_condition(text))
        _heur_used.add(text)
    if decision not in DECISIONS:
        raise CompileError("no decision")
    if reason not in REASONS:
        reason = "NONE"
    return {"when": when, "decision": decision, "reason": reason,
            "freeze": bool(freeze and decision == "DECLINE"), "stop": bool(stop)}


def compile_text(text):
    """Returns an asyncio.Task; starts compiling immediately and caches it."""
    task = _cache.get(text)
    if task is None or (task.done() and (task.exception() is not None or text in _heur_used)):
        _heur_used.discard(text)
        task = asyncio.ensure_future(_compile_text(text))
        _cache[text] = task
    return task


def prefetch(ruleset):
    try:
        for r in ruleset.get("rules", []):
            if isinstance(r, dict) and isinstance(r.get("text"), str):
                compile_text(r["text"])
    except Exception:  # noqa: BLE001
        pass


async def compile_ruleset(ruleset):
    """-> {"default": {...}, "rules": [compiled, ...]} in evaluation order.
    Rules whose text cannot be compiled never match (rather than failing the night)."""
    default = ruleset.get("default") or {}
    default = {"decision": default.get("decision", "APPROVE"), "reason": default.get("reason", "NONE")}
    rules = [r for r in ruleset.get("rules", []) if isinstance(r, dict)]
    enabled = [r for r in rules if r.get("enabled") is True]
    enabled.sort(key=lambda r: (r.get("priority", 0), str(r.get("id", ""))))
    tasks = [compile_text(r.get("text", "")) for r in enabled]
    results = await asyncio.gather(*tasks, return_exceptions=True)
    out = []
    failures = 0
    for r, res in zip(enabled, results):
        if isinstance(res, Exception):
            failures += 1
            log.error("rule %s failed to compile: %r", r.get("id"), res)
            res = {"when": {"any": []}, "decision": "APPROVE", "reason": "NONE",
                   "freeze": False, "stop": False, "_failed": True}
        out.append({"id": r.get("id"), **res})
    if enabled and failures == len(enabled) and os.getenv("STRICT_422") == "1":
        raise CompileError("nothing compiled")
    return {"default": default, "rules": out}
