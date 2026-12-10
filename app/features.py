"""Built-in facts and features (Rule Language §1.5, §1.6, §2).

A history entry is a dict: {"ev": event, "t": epoch seconds}. History holds every
valid, non-duplicate, processed event of the night in seq order.
"""
import unicodedata
from datetime import datetime

from .validate import MONEY_OUT, DHAKA

MISSING = object()

OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")


def get_path(ev, path):
    cur = ev
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return MISSING
    return MISSING if cur is None else cur


KEYS = {
    "account": "account_id",
    "customer": "customer.id",
    "card": "card_id",
    "device": "device_id",
    "payee": "counterparty.account_id",
}


def _f(kind, types, key, window=None, inc=False, filt=None, field=None):
    return dict(kind=kind, types=set(types), key=KEYS[key], window=window, inc=inc,
                filt=filt, field=field)


def _failed(ev):
    return ev.get("success") is False


def _succeeded(ev):
    return ev.get("success") is True


def _big(ev):
    a = ev.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a >= 10000


def _small(ev):
    a = ev.get("amount")
    return isinstance(a, int) and not isinstance(a, bool) and a <= 100


def _new_payee(ev):
    return get_path(ev, "counterparty.first_seen") is MISSING


FEATURES = {
    "f.agents_90m": _f("distinct", ["MFS_CASHOUT"], "account", 90, True, field="agent_id"),
    "f.bills_20m": _f("count", ["BILL_PAY"], "account", 20),
    "f.card_30m": _f("count", ["CARD_TXN"], "card", 30),
    "f.card_cnt_5m": _f("count", ["CARD_TXN"], "card", 5),
    "f.card_count_10m": _f("count", ["CARD_TXN"], "card", 10),
    "f.card_max_120m": _f("max", ["CARD_TXN"], "card", 120, True),
    "f.card_max_30m": _f("max", ["CARD_TXN"], "card", 30),
    "f.card_txn_15m": _f("count", ["CARD_TXN"], "card", 15),
    "f.cash_count_60m": _f("count", ["MFS_CASHOUT"], "customer", 60),
    "f.cash_max_45m": _f("max", ["MFS_CASHOUT"], "account", 45),
    "f.cashouts_10m": _f("count", ["MFS_CASHOUT"], "account", 10),
    "f.cp_senders_30m": _f("distinct", ["TRANSFER"], "payee", 30, True, field="account_id"),
    "f.cust_amt_60m": _f("sum", ["TRANSFER", "LOGIN"], "customer", 60),
    "f.dev_big_60m": _f("count", ["TRANSFER", "MFS_CASHOUT"], "device", 60, filt=_big),
    "f.dev_fail_30m": _f("count", ["LOGIN"], "device", 30, filt=_failed),
    "f.dev_people_60m": _f("distinct", ["LOGIN", "TRANSFER"], "device", 60, field="customer.id"),
    "f.devices_60m": _f("distinct", ["LOGIN"], "customer", 60, field="device_id"),
    "f.failed_25m": _f("count", ["LOGIN"], "customer", 25, filt=_failed),
    "f.last_memo": _f("latest", ["TRANSFER"], "account", field="memo"),
    "f.last_out_memo": _f("latest", ["TRANSFER", "MFS_CASHOUT"], "account", field="memo"),
    "f.last_reset_method": _f("latest", ["PASSWORD_RESET"], "customer", field="method"),
    "f.mins_since_device_change": _f("since", ["DEVICE_CHANGE"], "customer"),
    "f.mins_since_fail": _f("since", ["LOGIN"], "customer", filt=_failed),
    "f.mins_since_login": _f("since", ["LOGIN"], "customer", filt=_succeeded),
    "f.mins_since_out": _f("since", OUT, "account"),
    "f.mins_since_reset": _f("since", ["PASSWORD_RESET"], "customer"),
    "f.mins_since_sim_swap": _f("since", ["SIM_SWAP"], "customer"),
    "f.new_device": _f("latest", ["DEVICE_CHANGE"], "customer", field="new_device_id"),
    "f.out_cnt_60m": _f("count", OUT, "account", 60),
    "f.out_new_sum_90m": _f("sum", ["TRANSFER"], "account", 90, filt=_new_payee),
    "f.out_sum_30m_inc": _f("sum", OUT, "account", 30, True),
    "f.payers_60m": _f("distinct", ["TRANSFER"], "payee", 60, field="account_id"),
    "f.senders_15m": _f("distinct", ["TRANSFER"], "payee", 15, True, field="account_id"),
    "f.senders_to_cp_60m": _f("distinct", ["TRANSFER"], "payee", 60, True, field="account_id"),
    "f.small_card_10m": _f("count", ["CARD_TXN"], "card", 10, filt=_small),
    "f.tr_max_60m": _f("max", ["TRANSFER"], "account", 60),
}
for _n in (20, 30, 45, 60):
    FEATURES[f"f.failed_logins_{_n}m"] = _f("count", ["LOGIN"], "customer", _n, filt=_failed)
for _n in (10, 15, 20, 25, 30):
    FEATURES[f"f.out_count_{_n}m"] = _f("count", OUT, "account", _n)
for _n in (15, 30, 60, 90):
    FEATURES[f"f.out_sum_{_n}m"] = _f("sum", OUT, "account", _n)

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def _typed_key(v):
    # "values of different types differ": True and 1 must not collapse
    return (type(v).__name__, v)


def compute_feature(name, ev, t, history):
    spec = FEATURES[name]
    key_val = get_path(ev, spec["key"])
    if key_val is MISSING:
        return None
    window = spec["window"]
    lo = t - window * 60 if window is not None else None

    def qualifies(e, et):
        if e.get("type") not in spec["types"]:
            return False
        if get_path(e, spec["key"]) != key_val or type(get_path(e, spec["key"])) is not type(key_val):
            return False
        if spec["filt"] and not spec["filt"](e):
            return False
        if lo is not None and not (lo <= et <= t):
            return False
        return True

    items = [(h["ev"], h["t"]) for h in history if qualifies(h["ev"], h["t"])]
    if spec["inc"] and qualifies(ev, t):
        items.append((ev, t))

    kind = spec["kind"]
    if kind == "count":
        return len(items)
    if kind == "distinct":
        vals = {_typed_key(get_path(e, spec["field"])) for e, _ in items
                if get_path(e, spec["field"]) is not MISSING}
        return len(vals)
    if kind == "sum":
        return sum(e["amount"] for e, _ in items
                   if isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool))
    if kind == "max":
        amts = [e["amount"] for e, _ in items
                if isinstance(e.get("amount"), int) and not isinstance(e.get("amount"), bool)]
        return max(amts) if amts else None
    if kind == "latest":
        if not items:
            return None
        v = get_path(items[-1][0], spec["field"])
        return None if v is MISSING else v
    if kind == "since":
        if not items:
            return None
        return (t - items[-1][1]) // 60
    raise ValueError(kind)


def _dhaka(t):
    return datetime.fromtimestamp(t, DHAKA)


def compute_builtin(name, ev, t, history, ctx):
    """ctx: {"balance": available before event, "fraud_payees": set}"""
    typ = ev.get("type")
    out = typ in MONEY_OUT
    if name == "account.balance":
        return ctx["balance"] if out else None
    if name == "txn.hour":
        return _dhaka(t).hour if out else None
    if name == "txn.geo_is_home":
        if not out or ev.get("geo") is None:
            return None
        return ev["geo"] == get_path(ev, "customer.home_geo")
    if name == "txn.amount_pct_of_monthly_avg":
        if not out:
            return None
        avg = get_path(ev, "customer.avg_monthly_out")
        avg = avg if avg is not MISSING else 0
        return (ev["amount"] * 100) // max(1, avg)
    if typ != "TRANSFER":
        return None
    cp = ev.get("counterparty") or {}
    if name == "counterparty.is_new":
        return cp.get("first_seen") is None
    if name == "counterparty.first_seen_days":
        fs = cp.get("first_seen")
        if fs is None:
            return None
        d0 = datetime.strptime(fs, "%Y-%m-%d").date()
        return (_dhaka(t).date() - d0).days
    if name == "counterparty.confirmed_fraud":
        return cp.get("account_id") in ctx["fraud_payees"]
    if name == "counterparty.mins_since_beneficiary_add":
        cust = get_path(ev, "customer.id")
        payee = cp.get("account_id")
        last = None
        for h in history:
            e = h["ev"]
            if (e.get("type") == "BENEFICIARY_ADD" and get_path(e, "customer.id") == cust
                    and get_path(e, "beneficiary.account_id") == payee):
                last = h["t"]
        return None if last is None else (t - last) // 60
    return None


def fact_value(name, ev, t, history, ctx):
    """Value of a fact keyword for the current event; MISSING when absent."""
    if name.startswith("event."):
        return get_path(ev, name[len("event."):])
    if name in FEATURES:
        v = compute_feature(name, ev, t, history)
    elif name in BUILTINS:
        v = compute_builtin(name, ev, t, history, ctx)
    else:
        return MISSING
    return MISSING if v is None else v


def is_known(name):
    return name.startswith("event.") or name in FEATURES or name in BUILTINS


# condition evaluation (Rule Language §1.3, §1.4) ----------------------------

def _num(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _same_type(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool)
    if _num(a) or isinstance(a, float):
        return _num(b) or isinstance(b, float)
    return type(a) is type(b)


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def eval_leaf(op, fv, value):
    if op == "is_missing":
        return fv is MISSING
    if fv is MISSING:
        return False
    if op in ("eq", "neq"):
        if not _same_type(fv, value) or isinstance(fv, (dict, list)):
            return False
        return (fv == value) if op == "eq" else (fv != value)
    if op in ("gt", "gte", "lt", "lte"):
        if not (_num(fv) or isinstance(fv, float)) or not (_num(value) or isinstance(value, float)):
            return False
        return {"gt": fv > value, "gte": fv >= value, "lt": fv < value, "lte": fv <= value}[op]
    if op in ("in", "not_in"):
        if not isinstance(value, list) or isinstance(fv, (dict, list)):
            return False
        hit = any(_same_type(fv, x) and fv == x for x in value)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fv, str) or not isinstance(value, list):
            return False
        s = _norm(fv)
        return any(isinstance(x, str) and _norm(x) in s for x in value)
    return False


def eval_cond(cond, get):
    if "all" in cond:
        return all(eval_cond(c, get) for c in cond["all"])
    if "any" in cond:
        return any(eval_cond(c, get) for c in cond["any"])
    if "not" in cond:
        return not eval_cond(cond["not"], get)
    return eval_leaf(cond.get("op"), get(cond.get("fact")), cond.get("value"))


def cond_facts(cond, acc):
    if "all" in cond:
        for c in cond["all"]:
            cond_facts(c, acc)
    elif "any" in cond:
        for c in cond["any"]:
            cond_facts(c, acc)
    elif "not" in cond:
        cond_facts(cond["not"], acc)
    elif "fact" in cond:
        if cond["fact"] not in acc:
            acc.append(cond["fact"])
    return acc
