"""Rule-text parser that needs no LLM. It relies on the desk's conventions
(Rule Language §1.7): fixed outcome words, fixed comparator words, explicit
grouping ("both/either/all of these/N things/it is not the case that"),
quoted open-text values and digits for numbers."""
import re

ENUMS = {
    "event.customer.segment": {
        "student": "STUDENT", "salaried": "SALARIED", "business": "BUSINESS",
        "elderly": "ELDERLY", "expat famil": "EXPAT_FAMILY", "expat_family": "EXPAT_FAMILY",
        "general": "GENERAL"},
    "event.rail": {"npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL"},
    "event.entry_mode": {"online": "ONLINE", "pos": "POS", "point of sale": "POS",
                         "point-of-sale": "POS"},
    "event.verdict": {"fraud": "FRAUD", "legit": "LEGIT"},
}
TYPE_WORDS = [
    ("mfs cash-out", "MFS_CASHOUT"), ("mfs cashout", "MFS_CASHOUT"), ("cash-out", "MFS_CASHOUT"),
    ("card payment", "CARD_TXN"), ("bill payment", "BILL_PAY"), ("transfer", "TRANSFER"),
    ("salary credit", "SALARY_CREDIT"), ("remittance", "REMITTANCE_IN"),
    ("password reset", "PASSWORD_RESET"), ("sim swap", "SIM_SWAP"),
    ("device change", "DEVICE_CHANGE"), ("beneficiary add", "BENEFICIARY_ADD"),
    ("login", "LOGIN"), ("analyst verdict", "ANALYST_VERDICT"),
]

OUTCOME_PATTERNS = [
    r"once (?:that|it|this) matches,?",
    r"(?:and )?(?:then )?(?:approve|hold|decline) it(?: for (?:the )?analysts)?(?:,)?"
    r"(?: as (?:an? )?(?:account takeover|mule activity|social engineering scam|card testing|dormant reactivation)"
    r"| with no fraud reason)?",
    r"(?:,\s*)?(?:and )?(?:also )?freeze the account",
    r"(?:,\s*)?(?:and )?(?:then )?(?:don't|do not) check any further rules",
    r"(?:,\s*)?(?:and )?(?:then )?keep checking the rest(?: of the rules)?",
]


class ParseError(Exception):
    pass


def _prep(text):
    text = (text.replace("\u2019", "'").replace("\u2018", "'")
            .replace("\u201c", '"').replace("\u201d", '"'))
    quotes = []

    def q(m):
        quotes.append(m.group(1))
        return f" §{len(quotes) - 1}§ "
    s = re.sub(r'"([^"]*)"', q, text)
    s = s.lower()
    s = re.sub(r"\s+", " ", s)
    return s, quotes


def _strip_outcome(s):
    for p in OUTCOME_PATTERNS:
        s = re.sub(p, " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    # sentences now hold only the condition; drop emptied sentences
    parts = [p.strip(" ,;") for p in re.split(r"\.(?=\s|$)", s)]
    parts = [p for p in parts if re.search(r"[a-z0-9§]", p)]
    s = ". ".join(parts)
    s = re.sub(r"\s*,\s*,", ",", s)
    s = re.sub(r"^(?:if|when|whenever)\s+", "", s)
    s = re.sub(r"\b(?:when|whenever|if)\s+", " ", s, count=1) if not s.startswith(("both", "either")) else s
    s = re.sub(r",?\s*then\s*$", "", s)
    s = re.sub(r",\s*then\b", ",", s)
    return s.strip(" ,.;:")


def _protect(s):
    # outgoing-payment lists and other type lists contain commas and "or"
    s = re.sub(r"\((?:a |an )?transfers?, mfs cash-outs?, card payments? or bill payments?\)", " ", s)
    s = re.sub(r"(?:an? )?transfers?, mfs cash-outs?, card payments? or bill payments?", " outpay ", s)
    s = re.sub(r"transfers? or mfs cash-outs?", " transfer_or_cashout ", s)
    s = re.sub(r"transfers? or logins?", " transfer_or_login ", s)
    s = re.sub(r"logins? or transfers?", " login_or_transfer ", s)
    s = re.sub(r",?\s*(?:including|counting|together with|along with|plus) (?:this|the current) "
               r"(?:one|event|payment|transfer|cash-out|card payment)(?: itself| too| as well)?,?", " INCLUDINGTHIS ", s)
    s = re.sub(r"(-?\d+)( minutes?| days?)? ago or less", r"\1 ORLESS\2 ago", s)
    s = re.sub(r"(-?\d+)( minutes?| days?)? ago or more", r"\1 ORMORE\2 ago", s)
    s = re.sub(r"(-?\d+)( taka| minutes?| days?| times?| percent| %)? or more", r"\1 ORMORE\2", s)
    s = re.sub(r"(-?\d+)( taka| minutes?| days?| times?| percent| %)? or less", r"\1 ORLESS\2", s)
    s = re.sub(r"contains any of these,? ignoring case:?", " CONTAINSANY ", s)
    s = re.sub(r"\bmissing or null\b", " MISSINGORNULL ", s)
    s = re.sub(r"(?:an? )?empty list of values,? which is (?:never|always) true", " EMPTYLIST ", s)
    s = re.sub(r"all of an empty list of conditions(?: are met)?,? which is always true", " ALLEMPTY ", s)
    s = re.sub(r"any(?: one)? of an empty list of conditions(?: is met)?,? which is never true", " ANYEMPTY ", s)

    def lst(m):
        idx = re.findall(r"§(\d+)§", m.group(0))
        return " LIST" + "_".join(idx) + " "
    s = re.sub(r"§\d+§(?:\s*(?:,\s*and|,\s*or|,|\band\b|\bor\b)\s*§\d+§)+", lst, s)
    # number lists: "is one of 1, 2 and 3"
    def nlst(m):
        nums = re.findall(r"-?\d+", m.group(2))
        return m.group(1) + " NLIST" + "_".join(n.replace("-", "m") for n in nums) + " "
    s = re.sub(r"(one of|none of)(?: these:?)?\s+(-?\d+(?:\s*(?:,\s*and|,\s*or|,|\band\b|\bor\b)\s*-?\d+)+)", nlst, s)
    return re.sub(r"\s+", " ", s).strip()


def _split_top(s, joiner):
    """Split at depth-0 commas/semicolons and the joiner word ("and"/"or"),
    respecting both..and / either..or pairs."""
    words = s.split(" ")
    parts, cur, stack, seen = [], [], [], set()
    for w in words:
        bare = w.strip(",;:")
        if bare == "both":
            stack.append("and")
        elif bare == "either":
            stack.append("or")
        if bare in ("and", "or") and not w.endswith((",", ";")):
            if stack and stack[-1] == bare:
                stack.pop()
                cur.append(w)
                continue
            if not stack and bare == joiner:
                if cur:
                    parts.append(" ".join(cur))
                cur = []
                seen.add(bare)
                continue
        cur.append(w)
        if w.endswith((",", ";")) and not stack:
            parts.append(" ".join(cur).rstrip(",;"))
            cur = []
    if cur:
        parts.append(" ".join(cur))
    out = []
    for p in parts:
        p = p.strip(" ,;:.")
        p = re.sub(r"^(?:and|or)\s+", "", p)
        if p:
            out.append(p)
    return out


def _lead(s):
    changed = True
    while changed:
        changed = False
        for p in (r"^(?:and|also|plus|or)\s+", r"^on top of (?:both of |all of )?(?:those|that|this|these|them)[, ]*",
                  r"^(?:in addition|additionally|on top of that|as well),?\s+", r"^(?:then)\s+"):
            n = re.sub(p, "", s)
            if n != s:
                s, changed = n.strip(" ,;:"), True
    return s


GROUP_ALL = r"^(?:(?:all|each|every one) of (?:these|the following)|(?:\w+|\d+) things?)(?: (?:things|conditions))?(?: (?:are true|hold|come together|all hold|are met|apply|happen))?\s*:?\s*"
GROUP_ANY = r"^(?:any one|any|at least one|one or more) of (?:these|the following)(?: (?:things|conditions))?(?: (?:is true|holds|is met|applies|happens))?\s*:?\s*"


def _parse(s, depth=0):
    if depth > 20:
        raise ParseError("too deep")
    s = _lead(s.strip(" ,;:."))
    if not s:
        raise ParseError("empty")
    if s.startswith("ALLEMPTY"):
        return {"all": []}
    if s.startswith("ANYEMPTY"):
        return {"any": []}
    m = re.match(r"^it is not the case that\s+(.*)$", s)
    if m:
        return {"not": _parse(m.group(1), depth + 1)}
    m = re.match(GROUP_ANY, s)
    if m and ":" in s[:m.end() + 1] or (m and m.end() > 0 and re.match(GROUP_ANY, s)):
        items = _split_top(s[m.end():], "or")
        if len(items) == 1:
            items = _split_top(s[m.end():], "and")
        return {"any": [_parse(i, depth + 1) for i in items]}
    m = re.match(GROUP_ALL, s)
    if m and (":" in s[:m.end() + 1] or "things" in s[:m.end()]):
        items = _split_top(s[m.end():], "and")
        return {"all": [_parse(i, depth + 1) for i in items]}
    if s.startswith("both "):
        rest = s[5:]
        items = _split_top(rest, "and")
        if len(items) >= 2:
            top = _split_top(s, "and")
            if len(top) > 1 and not top[0].startswith("both"):
                pass
            return {"all": [_parse(i, depth + 1) for i in items]}
    if s.startswith("either "):
        rest = s[7:]
        items = _split_top(rest, "or")
        if len(items) >= 2:
            return {"any": [_parse(i, depth + 1) for i in items]}
    # sentences ". " at top level combine with and
    sentences = [x for x in re.split(r"\.\s+", s) if x.strip()]
    if len(sentences) > 1:
        return {"all": [_parse(x, depth + 1) for x in sentences]}
    parts = _split_top(s, "and")
    if len(parts) > 1:
        return {"all": [_parse(p, depth + 1) for p in parts]}
    parts = _split_top(s, "or")
    if len(parts) > 1:
        return {"any": [_parse(p, depth + 1) for p in parts]}
    return _leaf(s)


# leaves --------------------------------------------------------------------

_QUOTES = []


def _qval(tok):
    m = re.search(r"§(\d+)§", tok)
    return _QUOTES[int(m.group(1))] if m else None


def _window(s):
    m = re.search(r"(?:in|within|during|over) the (?:last |past )?(\d+) minutes", s) or \
        re.search(r"(\d+) minutes before", s) or re.search(r"last (\d+) minutes", s)
    return int(m.group(1)) if m else None


def _pick_count(prefix_map, n):
    return prefix_map.get(n)


def _fact(s):
    """Return (fact keyword, kind) where kind in {"num","bool","str","enum"}."""
    w = _window(s)
    has = lambda *ws: all(x in s for x in ws)  # noqa: E731
    anyw = lambda *ws: any(x in s for x in ws)  # noqa: E731
    count_words = anyw("number of", "how many", "times", "count", "made", "sent", "had", " or more", "ORMORE",
                       "ORLESS", "at least", "more than", "less than", "fewer")
    sum_words = anyw("total", "sum", "added up", "combined", "altogether", "in all")
    max_words = anyw("largest", "biggest", "highest", "maximum", "single largest", "most expensive")
    distinct = anyw("different", "distinct", "separate")
    incl = anyw("INCLUDINGTHIS", "including this", "counting this", "this one included", "this one too",
                "this one counts", "this one also", "plus this", "along with this", "and this one")

    def U(name="x"):
        return ("undefined." + name, "num")

    if anyw("percent", "% of", "percentage"):
        return ("txn.amount_pct_of_monthly_avg", "num")
    if anyw("risk score", "score", "rating", "probability"):
        return U("score")

    # SIM / device / password / beneficiary
    if has("sim") and anyw("swap", "replaced", "changed"):
        return ("f.mins_since_sim_swap", "num")
    if has("beneficiary") or (has("payee") and anyw("added", "saved")):
        if anyw("minute", "ago", "since"):
            return ("counterparty.mins_since_beneficiary_add", "num")
    if has("password") or has("reset"):
        if anyw("method", "how", "way", "by ", "via", "using") and not anyw("minutes ago", "ORLESS", "minute"):
            return ("f.last_reset_method", "str")
        return ("f.mins_since_reset", "num")
    if anyw("device change", "changed device", "changed their device", "moved the account", "new device",
            "switched device", "device was changed", "changed the device", "moved to a new device"):
        if anyw("minute", "ago", "since") and not anyw("is §", "equals", "is the device", "same as", "is not equal"):
            return ("f.mins_since_device_change", "num")
        return ("f.new_device", "str")

    # logins
    if anyw("log in", "login", "logged in", "log-in", "sign in", "signed in"):
        failed = anyw("fail", "unsuccessful", "did not work", "didn't work", "wrong")
        if anyw("ago", "since") and not count_words or ("minutes ago" in s and not anyw("times", "number")):
            return ("f.mins_since_fail" if failed else "f.mins_since_login", "num")
        if distinct and has("device") and not anyw("same device", "this device", "that device"):
            return ("f.devices_60m", "num") if w in (60, None) else U()
        if distinct and anyw("customer", "people", "person", "users"):
            return ("f.dev_people_60m", "num") if w in (60, None) else U()
        if failed:
            if anyw("same device", "this device", "that device", "the device", "from the device", "on the device"):
                return ("f.dev_fail_30m", "num") if w in (30, None) else U()
            if w == 25:
                return ("f.failed_25m", "num")
            if w in (20, 30, 45, 60):
                return (f"f.failed_logins_{w}m", "num")
            return U()
        if has("transfer_or_login") or has("login_or_transfer"):
            pass
        else:
            return ("event.success", "bool")
    if has("transfer_or_login") or (sum_words and has("logins")):
        return ("f.cust_amt_60m", "num") if w in (60, None) else U()
    if distinct and anyw("customer", "people", "person") and has("device"):
        return ("f.dev_people_60m", "num") if w in (60, None) else U()
    if distinct and has("device") and has("login"):
        return ("f.devices_60m", "num")

    # agents / senders
    if distinct and has("agent"):
        return ("f.agents_90m", "num") if w in (90, None) else U()
    if distinct and anyw("account", "sender", "people", "customers", "payers") and anyw("payee", "same account",
                                                                                         "receiving", "to the same",
                                                                                         "this payee", "into"):
        if w == 30:
            return ("f.cp_senders_30m", "num")
        if w == 15:
            return ("f.senders_15m", "num")
        if w == 60:
            return ("f.senders_to_cp_60m", "num") if incl else ("f.payers_60m", "num")
        return U()

    # card
    card = anyw("card payment", "card transaction", "this card", "same card", "the card")
    if card and (count_words or max_words or sum_words) and not has("card_id"):
        if max_words:
            if w == 120:
                return ("f.card_max_120m", "num")
            if w == 30:
                return ("f.card_max_30m", "num")
            return U()
        if anyw("100 ORLESS", "at most 100", "no more than 100", "small", "100 taka ORLESS"):
            return ("f.small_card_10m", "num") if w in (10, None) else U()
        return {5: ("f.card_cnt_5m", "num"), 10: ("f.card_count_10m", "num"), 15: ("f.card_txn_15m", "num"),
                30: ("f.card_30m", "num")}.get(w, U())

    # cash-outs
    if has("cash-out") and not has("transfer_or_cashout") and not has("outpay") and w is not None:
        if max_words:
            return ("f.cash_max_45m", "num") if w == 45 else U()
        if has("customer") and not has("account") or w == 60:
            return ("f.cash_count_60m", "num") if w == 60 else U()
        return ("f.cashouts_10m", "num") if w == 10 else U()
    if has("transfer_or_cashout") and has("device"):
        return ("f.dev_big_60m", "num") if w in (60, None) else U()

    # bills
    if has("bill payment") and w is not None and not has("outpay"):
        return ("f.bills_20m", "num") if w == 20 else U()

    # outgoing payments
    if has("outpay") or has("outgoing"):
        if anyw("ago", "since", "minutes have passed", "last outgoing", "latest outgoing", "previous outgoing") \
                and w is None:
            return ("f.mins_since_out", "num")
        if sum_words or anyw("amount", "taka"):
            if incl and w == 30:
                return ("f.out_sum_30m_inc", "num")
            if w in (15, 30, 60, 90):
                return (f"f.out_sum_{w}m", "num")
            return U()
        if w == 60:
            return ("f.out_cnt_60m", "num")
        if w in (10, 15, 20, 25, 30):
            return (f"f.out_count_{w}m", "num")
        return U()

    # memos
    if has("memo") or has("note") or has("wrote"):
        if anyw("previous", "last", "latest", "earlier", "most recent", "before"):
            if has("transfer_or_cashout") or has("cash-out"):
                return ("f.last_out_memo", "str")
            return ("f.last_memo", "str")
        return ("event.memo", "str")

    # transfers to new payees sum / largest transfer
    if has("transfer") and w is not None:
        if anyw("never paid", "new payee", "first time", "never sent") and (sum_words or has("amount")):
            return ("f.out_new_sum_90m", "num") if w == 90 else U()
        if max_words:
            return ("f.tr_max_60m", "num") if w == 60 else U()

    # built-ins
    if anyw("confirmed", "fraudster"):
        return ("counterparty.confirmed_fraud", "bool")
    if anyw("never paid", "never sent money", "new payee", "not paid before", "first time paying",
            "has not paid", "hasn't paid", "never been paid"):
        return ("counterparty.is_new", "bool")
    if anyw("first paid", "first sent", "first payment to") and anyw("day", "ago"):
        return ("counterparty.first_seen_days", "num")
    if anyw("could still spend", "balance", "available"):
        return ("account.balance", "num")
    if anyw("hour", "o'clock", "clock"):
        return ("txn.hour", "num")
    if anyw("percent", "% of", "percentage") or (has("monthly") and has("amount") and anyw("of the", "of their")):
        return ("txn.amount_pct_of_monthly_avg", "num")
    if has("home") and anyw("city", "district", "geo", "place", "location", "usual", "made from", "made in",
                            "from their", "outside", "away"):
        if anyw("is §", "equals §", "home city is", "home district is", "usual city is", "usual city or district is",
                "home geo is", "lives in"):
            return ("event.customer.home_geo", "str")
        return ("txn.geo_is_home", "bool")

    # event fields
    if anyw("monthly", "average monthly"):
        return ("event.customer.avg_monthly_out", "num")
    if anyw("last active", "inactive", "dormant", "since the customer was last", "last used", "been active"):
        return ("event.customer.last_active_days", "num")
    if anyw("opened", "account age", "account is", "old", "account has existed"):
        if anyw("day",):
            return ("event.customer.account_age_days", "num")
    if anyw("age band", "aged", "years old", "age "):
        return ("event.customer.age_band", "age")
    if anyw("segment", "customers") or any(k in s for k in ENUMS["event.customer.segment"]):
        if not anyw("amount", "rail"):
            return ("event.customer.segment", "enum")
    if anyw("rail", "sent by", "sent over", "sent via", "npsb", "beftn", "rtgs", "internal"):
        return ("event.rail", "enum")
    if anyw("entry mode", "online", "point of sale", " pos"):
        return ("event.entry_mode", "enum")
    if has("merchant"):
        if anyw("country", "abroad", "foreign"):
            return ("event.merchant.country", "str")
        if anyw("category", "sells", "kind", "type"):
            return ("event.merchant.category", "str")
        return ("event.merchant.id", "str")
    if has("biller") or (has("bill") and anyw("category", "kind", "type")):
        return ("event.biller_category", "str")
    if has("remittance") and anyw("country", "from"):
        return ("event.source_country", "str")
    if has("salary") and anyw("paid by", "source", "who", "employer", "from"):
        return ("event.source", "str")
    if has("agent"):
        return ("event.agent_id", "str")
    if has("payee") or has("counterparty") or has("recipient"):
        if has("bank"):
            return ("event.counterparty.bank", "str")
        if has("name"):
            return ("event.counterparty.name", "str")
        return ("event.counterparty.account_id", "str")
    if has("device"):
        return ("event.device_id", "str")
    if anyw("made from", "made in", "city", "district", "location", "place", "geo"):
        return ("event.geo", "str")
    if has("card"):
        return ("event.card_id", "str")
    if anyw("amount", "taka", "sum", "value"):
        return ("event.amount", "num")
    if anyw("kind of event", "event type", "type of event", "it's a", "it is a", "this is a"):
        return ("event.type", "type")
    return U("unknown")


def _value_token(tok, kind, fact):
    tok = tok.strip(" ,.;:")
    m = re.match(r"^(?:the )?number (-?\d+)", tok)
    if m:
        return int(m.group(1))
    m = re.match(r"^(?:the )?string §(\d+)§", tok)
    if m:
        return _QUOTES[int(m.group(1))]
    m = re.match(r"^LIST([\d_]+)", tok)
    if m:
        return [_QUOTES[int(i)] for i in m.group(1).split("_")]
    m = re.match(r"^NLIST([\dm_]+)", tok)
    if m:
        return [int(x.replace("m", "-")) for x in m.group(1).split("_")]
    if tok.startswith("EMPTYLIST"):
        return []
    m = re.match(r"^§(\d+)§", tok)
    if m:
        q = _QUOTES[int(m.group(1))]
        return [q] if kind == "list" else q
    if re.match(r"^(true|false)\b", tok):
        return tok.startswith("true")
    if tok.startswith("null"):
        return None
    m = re.match(r"^(-?\d+)", tok)
    if m:
        return int(m.group(1))
    return _enum_value(tok, fact)


def _enum_value(tok, fact):
    if fact == "event.customer.age_band":
        m = re.search(r"(\d+)\s*(?:ORMORE|or older|\+|and over|and above)", tok)
        if m:
            return m.group(1) + "+"
        m = re.search(r"(\d+)\s*(?:-|to|through)\s*(\d+)", tok)
        if m:
            return f"{m.group(1)}-{m.group(2)}"
    if fact == "event.type":
        for w, t in TYPE_WORDS:
            if w in tok:
                return t
    table = ENUMS.get(fact, {})
    for k, v in table.items():
        if k in tok:
            return v
    raise ParseError("no value: " + tok)


def _leaf(s):
    if " CONTAINSANY " in f" {s} " or s.startswith("CONTAINSANY"):
        left, right = s.split("CONTAINSANY", 1)
        fact, _ = _fact(left + " memo" if not left.strip() else left)
        return {"fact": fact, "op": "contains_any", "value": _value_token(right, "list", fact)
                if "EMPTYLIST" not in right else []}
    fact, kind = _fact(s)
    if kind == "type":
        vals = [t for w, t in TYPE_WORDS if w in s]
        if not vals:
            raise ParseError("type")
        negative = bool(re.search(r"\b(?:not|isn't|other than)\b", s))
        if len(vals) == 1:
            return {"fact": fact, "op": "neq" if negative else "eq", "value": vals[0]}
        return {"fact": fact, "op": "not_in" if negative else "in", "value": vals}

    if "MISSINGORNULL" in s:
        return {"fact": fact, "op": "is_missing", "value": None}
    if kind == "age" and not re.search(r"\b(?:none|one) of\b", s):
        negative = bool(re.search(r"\b(?:not|isn't|other than)\b", s))
        m = re.search(r"§(\d+)§", s)
        val = _QUOTES[int(m.group(1))] if m else _enum_value(s, fact)
        return {"fact": fact, "op": "neq" if negative else "eq", "value": val}
    m = re.search(r"\b(none|one) of (?:these:?\s*)?(EMPTYLIST|LIST[\d_]+|NLIST[\dm_]+|§\d+§|\S+)", s)
    if m:
        op = "not_in" if m.group(1) == "none" else "in"
        tok = m.group(2)
        if tok.startswith("§"):
            val = [_value_token(tok, "str", fact)]
        elif tok.startswith(("LIST", "NLIST", "EMPTYLIST")):
            val = _value_token(tok, "list", fact)
        else:
            rest = s[m.start(2):]
            val = [_enum_value(x, fact) for x in re.split(r",\s*(?:and|or)?\s*|\s+(?:and|or)\s+", rest) if x.strip()]
        return {"fact": fact, "op": op, "value": val}
    m = re.search(r"(?:is not equal to|is something other than|isn't equal to|does not equal|is different from)\s+(.*)$", s)
    if m:
        return {"fact": fact, "op": "neq", "value": _value_token(m.group(1), kind, fact)}
    for pat, op in ((r"(-?\d+) ORMORE", "gte"), (r"(-?\d+) ORLESS", "lte"),
                    (r"at least (-?\d+)", "gte"), (r"no more than (-?\d+)", "lte"), (r"at most (-?\d+)", "lte"),
                    (r"(?:more|greater|higher|larger|bigger|later) than (-?\d+)", "gt"),
                    (r"(?:less|fewer|lower|smaller|earlier) than (-?\d+)", "lt")):
        if fact == "f.small_card_10m" and "100" in pat:
            continue
        ms = list(re.finditer(pat, s))
        if fact == "f.small_card_10m":
            ms = [x for x in ms if x.group(1) != "100" or s.count("100") > 1]
        if fact == "f.dev_big_60m":
            ms = [x for x in ms if x.group(1) != "10000"]
        if ms:
            mm = ms[-1] if fact in ("f.small_card_10m", "f.dev_big_60m") else ms[0]
            return {"fact": fact, "op": op, "value": int(mm.group(1))}
    m = re.search(r"(?:equals|is equal to|is exactly|is set to|matches|is)\s+((?:the number |the string )?"
                  r"(?:§\d+§|-?\d+\b|true\b|false\b|null\b))", s)
    if m:
        return {"fact": fact, "op": "eq", "value": _value_token(m.group(1), kind, fact)}
    if kind == "bool":
        negative = bool(re.search(r"\b(?:not|isn't|wasn't|hasn't|outside|away from|other than|has been paid)\b", s))
        if fact == "counterparty.is_new":
            negative = bool(re.search(r"\b(?:already paid|has paid|paid before|known payee|not a new)\b", s)) \
                and "never" not in s
        if fact == "event.success":
            negative = bool(re.search(r"fail|unsuccessful|did not|didn't", s))
        return {"fact": fact, "op": "eq", "value": not negative}
    if kind in ("enum", "age"):
        negative = bool(re.search(r"\b(?:not|isn't|other than)\b", s))
        val = _enum_value(s, fact)
        return {"fact": fact, "op": "neq" if negative else "eq", "value": val}
    m = re.search(r"§(\d+)§", s)
    if m:
        return {"fact": fact, "op": "eq", "value": _QUOTES[int(m.group(1))]}
    raise ParseError("no comparator: " + s)


def parse_condition(text):
    global _QUOTES
    s, quotes = _prep(text)
    _QUOTES = quotes
    s = _strip_outcome(s)
    s = _protect(s)
    return _parse(s)
