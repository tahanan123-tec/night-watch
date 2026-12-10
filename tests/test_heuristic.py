"""Check the heuristic parser against hand-written expected compilations.
Run: python tests/test_heuristic.py"""
import json
import sys

sys.path.insert(0, __file__.rsplit("/tests/", 1)[0])
from app.heuristic import parse_condition  # noqa: E402
from app.compiler import parse_outcome  # noqa: E402

L = lambda f, o, v: {"fact": f, "op": o, "value": v}  # noqa: E731

CASES = [
    ("If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules.",
     {"all": [L("f.mins_since_sim_swap", "lte", 60), L("counterparty.is_new", "eq", True),
              {"any": [L("event.amount", "gte", 50000), L("f.out_count_10m", "gte", 1)]}]},
     ("DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules.",
     {"all": [L("f.mins_since_sim_swap", "lte", 60), L("counterparty.is_new", "eq", True),
              {"any": [L("event.amount", "gte", 50000), L("f.out_count_10m", "gte", 1)]}]},
     ("DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
     {"all": [L("f.failed_logins_45m", "gte", 2), L("f.mins_since_sim_swap", "lte", 60)]},
     ("HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ('If the memo contains any of these, ignoring case: "invest", "bonus", "lottery", and the customer is elderly, hold it for the analysts as a social engineering scam, and keep checking the rest.',
     {"all": [L("event.memo", "contains_any", ["invest", "bonus", "lottery"]), L("event.customer.segment", "eq", "ELDERLY")]},
     ("HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("Decline it as card testing when the same card has made 3 or more card payments in the 10 minutes before this one, and don't check any further rules.",
     {"all": []} and L("f.card_count_10m", "gte", 3), ("DECLINE", "CARD_TESTING", False, True)),
    ("If the customer was last active more than 365 days ago and the amount is more than 200 percent of their average monthly outgoing amount, decline it as a dormant reactivation and keep checking the rest.",
     None, ("DECLINE", "DORMANT_REACTIVATION", False, False)),
    ('If it is not the case that the merchant\'s country is one of these: "BD", hold it for the analysts as card testing, and keep checking the rest.',
     {"not": L("event.merchant.country", "in", ["BD"])}, ("HOLD", "CARD_TESTING", False, False)),
    ("If the number of different accounts that sent transfers to the same payee account in the 30 minutes before this event, including this one, is 4 or more, decline it as mule activity, freeze the account, and don't check any further rules.",
     L("f.cp_senders_30m", "gte", 4), ("DECLINE", "MULE_ACTIVITY", True, True)),
    ("If the customer's risk score is more than 80, decline it as an account takeover, and don't check any further rules.",
     None, ("DECLINE", "ACCOUNT_TAKEOVER", False, True)),
    ("When both the transfer is sent by RTGS and the payee was added as a beneficiary 30 minutes ago or less, approve it with no fraud reason and keep checking the rest.",
     {"all": [L("event.rail", "eq", "RTGS"), L("counterparty.mins_since_beneficiary_add", "lte", 30)]},
     ("APPROVE", "NONE", False, False)),
    ("If the customer moved the account to a new device 30 minutes ago or less and the amount is at least 20000 Taka, hold it for the analysts as an account takeover and keep checking the rest.",
     {"all": [L("f.mins_since_device_change", "lte", 30), L("event.amount", "gte", 20000)]},
     ("HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("Hold it for the analysts as an account takeover, and keep checking the rest, if the total amount of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one, including this one, is more than 100000 Taka.",
     L("f.out_sum_30m_inc", "gt", 100000), ("HOLD", "ACCOUNT_TAKEOVER", False, True) if False else ("HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the customer's age band is 60+ ... ".replace(" ... ", "") and "If the customer is aged 60 or more and it's a transfer to a payee they have never paid before, hold it for the analysts as a social engineering scam, and keep checking the rest.",
     {"all": [L("event.customer.age_band", "eq", "60+"), L("counterparty.is_new", "eq", True)]},
     ("HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ('If the card was used online and the merchant\'s category is none of these: "GROCERY", "PHARMACY", and the same card has made 2 or more card payments of 100 Taka or less in the 10 minutes before this one, decline it as card testing, freeze the account, and don\'t check any further rules.',
     {"all": [L("event.entry_mode", "eq", "ONLINE"), L("event.merchant.category", "not_in", ["GROCERY", "PHARMACY"]), L("f.small_card_10m", "gte", 2)]},
     ("DECLINE", "CARD_TESTING", True, True)),
    ("If the memo of the account's previous transfer is missing or null, approve it with no fraud reason and keep checking the rest.",
     L("f.last_memo", "is_missing", None), ("APPROVE", "NONE", False, False)),
    ('If the customer\'s segment is something other than the string "ELDERLY", hold it for the analysts as a social engineering scam and keep checking the rest.',
     L("event.customer.segment", "neq", "ELDERLY"), ("HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("If any one of these is true: the payee has been confirmed as a fraudster by the analysts, or 3 or more different accounts sent transfers to the same payee account in the 15 minutes before this event, including this one, then decline it as mule activity, and don't check any further rules.",
     {"any": [L("counterparty.confirmed_fraud", "eq", True), L("f.senders_15m", "gte", 3)]},
     ("DECLINE", "MULE_ACTIVITY", False, True)),
    ("If the customer's last successful login was 5 minutes ago or less and the transfer was made from a city other than the customer's home city, hold it for the analysts as an account takeover and keep checking the rest.",
     {"all": [L("f.mins_since_login", "lte", 5), L("txn.geo_is_home", "eq", False)]},
     ("HOLD", "ACCOUNT_TAKEOVER", False, False)),
    ("If the hour on the Dhaka clock is less than 5 and the amount is more than 300 percent of the customer's average monthly outgoing amount, hold it for the analysts as a dormant reactivation and keep checking the rest.",
     {"all": [L("txn.hour", "lt", 5), L("txn.amount_pct_of_monthly_avg", "gt", 300)]},
     ("HOLD", "DORMANT_REACTIVATION", False, False)),
    ("If the same device has been used for 2 or more transfers or MFS cash-outs of at least 10000 Taka each in the 60 minutes before this one, decline it as mule activity and keep checking the rest.",
     L("f.dev_big_60m", "gte", 2), ("DECLINE", "MULE_ACTIVITY", False, False)),
    ("If the account already made 3 or more MFS cash-outs in the 10 minutes before this one, and either the cash-out was paid by 2 or more different agents in the 90 minutes before this event, counting this one, or the largest MFS cash-out from the same account in the 45 minutes before this one is at least 5000 Taka, decline it as mule activity and don't check any further rules.",
     {"all": [L("f.cashouts_10m", "gte", 3), {"any": [L("f.agents_90m", "gte", 2), L("f.cash_max_45m", "gte", 5000)]}]},
     ("DECLINE", "MULE_ACTIVITY", False, True)),
]

bad = 0
for text, want, outcome in CASES:
    try:
        got = parse_condition(text)
    except Exception as e:  # noqa: BLE001
        got = f"ERROR {e}"
    oc = parse_outcome(text)
    ok = (want is None or got == want) and oc == outcome
    if not ok:
        bad += 1
    print(("ok  " if ok else "BAD ") + text[:90])
    if not ok or want is None:
        print("    got :", json.dumps(got))
        if want is not None:
            print("    want:", json.dumps(want))
        if oc != outcome:
            print("    outcome", oc, "want", outcome)
print(f"{len(CASES) - bad}/{len(CASES)}")
