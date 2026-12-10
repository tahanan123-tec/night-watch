"""Request validation (Problem Statement §7, §8.4).

validate_event() returns None when the event is well-formed, otherwise the
error code to answer with HTTP 400. Session/account checks need the session,
so they live in check_accounts().
"""
import re
from datetime import datetime, timezone, timedelta

DHAKA = timezone(timedelta(hours=6))
TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

MONEY_IN = {"SALARY_CREDIT", "REMITTANCE_IN"}
MONEY_OUT = {"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"}
MONEY = MONEY_IN | MONEY_OUT
EVENT_TYPES = MONEY | {
    "ANALYST_VERDICT", "BENEFICIARY_ADD", "DEVICE_CHANGE", "LOGIN",
    "PASSWORD_RESET", "RULES_UPDATE", "SESSION_END", "SESSION_START", "SIM_SWAP",
}

SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
ENTRY_MODES = {"ONLINE", "POS"}
VERDICTS = {"FRAUD", "LEGIT"}


class Invalid(Exception):
    def __init__(self, code):
        self.code = code


def parse_ts(s):
    """Timestamp string -> epoch seconds (int). Raises ValueError."""
    if not isinstance(s, str) or not TS_RE.match(s):
        raise ValueError(s)
    return int(datetime.fromisoformat(s).timestamp())


def is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


# field checkers ------------------------------------------------------------

def _str(v):
    return isinstance(v, str)


def _ts(v):
    try:
        parse_ts(v)
        return True
    except ValueError:
        return False


def _posint(v):
    return is_int(v) and v > 0


def _nonneg(v):
    return is_int(v) and v >= 0


def _bool(v):
    return isinstance(v, bool)


def _enum(values):
    return lambda v: isinstance(v, str) and v in values


def _date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _require(obj, name, check):
    if not isinstance(obj, dict):
        raise Invalid("INVALID_FIELD")
    if name not in obj or obj[name] is None:
        raise Invalid("MISSING_FIELD")
    if not check(obj[name]):
        raise Invalid("INVALID_FIELD")
    return obj[name]


def _block(obj, name, fields):
    blk = _require(obj, name, lambda v: isinstance(v, dict))
    for fname, check in fields:
        _require(blk, fname, check)
    return blk


CUSTOMER = [
    ("id", _str), ("segment", _enum(SEGMENTS)), ("age_band", _enum(AGE_BANDS)),
    ("account_age_days", _nonneg), ("last_active_days", _nonneg),
    ("avg_monthly_out", _nonneg), ("home_geo", _str),
]


def _customer(ev):
    _block(ev, "customer", CUSTOMER)


def _money(ev):
    _customer(ev)
    _require(ev, "account_id", _str)
    _require(ev, "amount", _posint)


def _memo(ev):
    if "memo" in ev and ev["memo"] is not None and not _str(ev["memo"]):
        raise Invalid("INVALID_FIELD")


def _v_transfer(ev):
    _money(ev)
    _require(ev, "rail", _enum(RAILS))
    _require(ev, "device_id", _str)
    _require(ev, "geo", _str)
    cp = _block(ev, "counterparty", [("account_id", _str), ("bank", _str), ("name", _str)])
    if "first_seen" not in cp:
        raise Invalid("MISSING_FIELD")
    if cp["first_seen"] is not None and not _date(cp["first_seen"]):
        raise Invalid("INVALID_FIELD")
    _memo(ev)


def _v_card(ev):
    _money(ev)
    _require(ev, "card_id", _str)
    _block(ev, "merchant", [("id", _str), ("category", _str), ("country", _str)])
    _require(ev, "entry_mode", _enum(ENTRY_MODES))


def _v_bill(ev):
    _money(ev)
    _require(ev, "biller_category", _str)


def _v_mfs(ev):
    _money(ev)
    _require(ev, "agent_id", _str)
    _require(ev, "geo", _str)
    _memo(ev)


def _v_remit(ev):
    _money(ev)
    _require(ev, "source_country", _str)


def _v_salary(ev):
    _money(ev)
    _require(ev, "source", _str)


def _v_login(ev):
    _customer(ev)
    _require(ev, "device_id", _str)
    _require(ev, "geo", _str)
    _require(ev, "success", _bool)


def _v_device_change(ev):
    _customer(ev)
    _require(ev, "old_device_id", _str)
    _require(ev, "new_device_id", _str)


def _v_reset(ev):
    _customer(ev)
    _require(ev, "device_id", _str)
    _require(ev, "method", _str)


def _v_benef(ev):
    _customer(ev)
    _block(ev, "beneficiary", [("account_id", _str), ("bank", _str), ("name", _str)])


def _v_verdict(ev):
    _require(ev, "ref_seq", _posint)
    _require(ev, "verdict", _enum(VERDICTS))


def _v_rules(ev):
    _require(ev, "rules", lambda v: isinstance(v, dict))


def _account(a):
    return (isinstance(a, dict) and _str(a.get("account_id")) and _str(a.get("customer_id"))
            and is_int(a.get("balance")))


def _v_start(ev):
    cfg = _require(ev, "config", lambda v: isinstance(v, dict))
    _require(cfg, "night_start", _ts)
    _require(cfg, "night_end", _ts)
    _require(cfg, "hold_capacity_per_hour", _nonneg)
    _require(cfg, "gap_timeout_ms", _nonneg)
    _require(cfg, "accounts", lambda v: isinstance(v, list) and all(_account(a) for a in v))
    _require(cfg, "rules", lambda v: isinstance(v, dict))


TYPE_CHECKS = {
    "TRANSFER": _v_transfer, "CARD_TXN": _v_card, "BILL_PAY": _v_bill,
    "MFS_CASHOUT": _v_mfs, "REMITTANCE_IN": _v_remit, "SALARY_CREDIT": _v_salary,
    "LOGIN": _v_login, "DEVICE_CHANGE": _v_device_change, "PASSWORD_RESET": _v_reset,
    "BENEFICIARY_ADD": _v_benef, "SIM_SWAP": _customer, "ANALYST_VERDICT": _v_verdict,
    "RULES_UPDATE": _v_rules, "SESSION_START": _v_start, "SESSION_END": lambda ev: None,
}


def validate_envelope(ev):
    """Checks that don't need the session. Raises Invalid."""
    if not isinstance(ev, dict):
        raise Invalid("MALFORMED_JSON")
    for name in ("session_id", "seq", "type", "ts", "received_at"):
        if name not in ev or ev[name] is None:
            raise Invalid("MISSING_FIELD")
    if not _str(ev["session_id"]):
        raise Invalid("INVALID_FIELD")
    if not _posint(ev["seq"]):
        raise Invalid("INVALID_FIELD")
    if not _str(ev["type"]):
        raise Invalid("INVALID_FIELD")
    if ev["type"] not in EVENT_TYPES:
        raise Invalid("UNKNOWN_TYPE")
    if not _ts(ev["ts"]) or not _ts(ev["received_at"]):
        raise Invalid("INVALID_FIELD")
    if parse_ts(ev["received_at"]) < parse_ts(ev["ts"]):
        raise Invalid("INVALID_FIELD")


def validate_body(ev):
    TYPE_CHECKS[ev["type"]](ev)


def check_accounts(ev, accounts):
    t = ev["type"]
    if t in MONEY:
        if ev["account_id"] not in accounts:
            raise Invalid("UNKNOWN_ACCOUNT")
        if t == "TRANSFER" and ev["rail"] == "INTERNAL":
            if ev["counterparty"]["account_id"] not in accounts:
                raise Invalid("UNKNOWN_ACCOUNT")
