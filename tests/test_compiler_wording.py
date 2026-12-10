"""Wording-variation probe for the English rule compiler (independent phrasing per keyword)."""

from __future__ import annotations

import pytest

from app.rule_compiler import compile_rule_text

TAIL = ", then decline it as mule activity, and don't check any further rules."


def leaf(text: str):
    return compile_rule_text("R", 1, f"If {text}{TAIL}").when


# (sentence, fact, op, value)
KEYWORD_CASES = [
    # ---- built-in facts
    ("the account's available balance is less than 5000", "account.balance", "lt", 5000),
    ("what the customer could still spend is 100 or less", "account.balance", "lte", 100),
    ("the hour of the day in Dhaka is 23 or more", "txn.hour", "gte", 23),
    ("the hour a clock in Dhaka showed when it happened is 2 or less", "txn.hour", "lte", 2),
    ("the amount as a percentage of the customer's average monthly outgoing amount is 500 or more", "txn.amount_pct_of_monthly_avg", "gte", 500),
    ("the number of days since the customer first paid this payee is 3 or less", "counterparty.first_seen_days", "lte", 3),
    ("the minutes since the customer added this payee as a beneficiary is 10 or less", "counterparty.mins_since_beneficiary_add", "lte", 10),
    # ---- features: counts
    ("the number of earlier bill payments from the same account in the 20 minutes before this event is 2 or more", "f.bills_20m", "gte", 2),
    ("the number of earlier card payments with the same card in the 30 minutes before this event is 4 or more", "f.card_30m", "gte", 4),
    ("the number of earlier card payments with the same card in the 5 minutes before this event is 4 or more", "f.card_cnt_5m", "gte", 4),
    ("the number of earlier card payments with the same card in the 10 minutes before this event is 4 or more", "f.card_count_10m", "gte", 4),
    ("the number of earlier card payments with the same card in the 15 minutes before this event is 4 or more", "f.card_txn_15m", "gte", 4),
    ("the number of earlier MFS cash-outs by the same customer in the 60 minutes before this event is 3 or more", "f.cash_count_60m", "gte", 3),
    ("the number of earlier MFS cash-outs from the same account in the 10 minutes before this event is 3 or more", "f.cashouts_10m", "gte", 3),
    ("the number of earlier failed logins of the same customer in the 25 minutes before this event is 2 or more", "f.failed_25m", "gte", 2),
    ("the number of earlier failed logins of the same customer in the 20 minutes before this event is 2 or more", "f.failed_logins_20m", "gte", 2),
    ("the number of earlier failed logins of the same customer in the 30 minutes before this event is 2 or more", "f.failed_logins_30m", "gte", 2),
    ("the number of earlier failed logins of the same customer in the 45 minutes before this event is 2 or more", "f.failed_logins_45m", "gte", 2),
    ("the number of earlier failed logins of the same customer in the 60 minutes before this event is 2 or more", "f.failed_logins_60m", "gte", 2),
    ("the number of earlier failed logins from the same device in the 30 minutes before this event is 2 or more", "f.dev_fail_30m", "gte", 2),
    ("the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 10 minutes before this one is 1 or more", "f.out_count_10m", "gte", 1),
    ("the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 15 minutes before this one is 1 or more", "f.out_count_15m", "gte", 1),
    ("the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 20 minutes before this one is 1 or more", "f.out_count_20m", "gte", 1),
    ("the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 25 minutes before this one is 1 or more", "f.out_count_25m", "gte", 1),
    ("the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this one is 1 or more", "f.out_count_30m", "gte", 1),
    ("the number of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this one is 5 or more", "f.out_cnt_60m", "gte", 5),
    ("the number of earlier transfers or MFS cash-outs of 10000 or more from the same device in the 60 minutes before this event is 2 or more", "f.dev_big_60m", "gte", 2),
    ("the number of different customers who made earlier logins or transfers on the same device in the 60 minutes before this event is 2 or more", "f.dev_people_60m", "gte", 2),
    ("the number of different devices used in earlier logins of the same customer in the 60 minutes before this event is 3 or more", "f.devices_60m", "gte", 3),
    ("the number of earlier card payments of 100 or less with the same card in the 10 minutes before this event is 3 or more", "f.small_card_10m", "gte", 3),
    # ---- features: distinct counts
    ("the number of different MFS agents in the cash-outs from the same account in the 90 minutes before this event, this one included, is 3 or more", "f.agents_90m", "gte", 3),
    ("the number of different sender accounts of transfers to the same payee account in the 15 minutes before this event, this one included, is 3 or more", "f.senders_15m", "gte", 3),
    ("the number of different sender accounts of transfers to the same payee account in the 30 minutes before this event, this one included, is 3 or more", "f.cp_senders_30m", "gte", 3),
    ("the number of different sender accounts of transfers to the same payee account in the 60 minutes before this event, this one included, is 3 or more", "f.senders_to_cp_60m", "gte", 3),
    ("the number of different sender accounts of earlier transfers to the same payee account in the 60 minutes before this event, not counting this one, is 3 or more", "f.payers_60m", "gte", 3),
    # ---- features: sums and maxima
    ("the sum of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 15 minutes before this event is 20000 or more", "f.out_sum_15m", "gte", 20000),
    ("the sum of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this event is 20000 or more", "f.out_sum_30m", "gte", 20000),
    ("the sum of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 60 minutes before this event is 20000 or more", "f.out_sum_60m", "gte", 20000),
    ("the sum of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 90 minutes before this event is 20000 or more", "f.out_sum_90m", "gte", 20000),
    ("the sum of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 30 minutes before this event, this one included, is 20000 or more", "f.out_sum_30m_inc", "gte", 20000),
    ("the sum of earlier transfers to new payees from the same account in the 90 minutes before this event is 20000 or more", "f.out_new_sum_90m", "gte", 20000),
    ("the sum of amounts of earlier transfers or logins of the same customer in the 60 minutes before this event is 20000 or more", "f.cust_amt_60m", "gte", 20000),
    ("the largest earlier transfer from the same account in the 60 minutes before this event is 50000 or more", "f.tr_max_60m", "gte", 50000),
    ("the largest earlier MFS cash-out from the same account in the 45 minutes before this event is 50000 or more", "f.cash_max_45m", "gte", 50000),
    ("the largest earlier card payment with the same card in the 30 minutes before this event is 50000 or more", "f.card_max_30m", "gte", 50000),
    ("the largest card payment with the same card in the 120 minutes before this event, this one included, is 50000 or more", "f.card_max_120m", "gte", 50000),
    # ---- features: minutes since
    ("the minutes since the customer's latest SIM swap is 60 or less", "f.mins_since_sim_swap", "lte", 60),
    ("the minutes since the customer's latest device change is 60 or less", "f.mins_since_device_change", "lte", 60),
    ("the minutes since the customer's latest password reset is 60 or less", "f.mins_since_reset", "lte", 60),
    ("the minutes since the customer's latest failed login is 30 or less", "f.mins_since_fail", "lte", 30),
    ("the minutes since the customer's latest successful login is 30 or less", "f.mins_since_login", "lte", 30),
    ("the minutes since the latest outgoing payment (transfer, MFS cash-out, card payment or bill payment) from the same account is 5 or less", "f.mins_since_out", "lte", 5),
    # ---- event fields
    ("the amount is 50000 or more", "event.amount", "gte", 50000),
    ("the amount is more than 5000000000", "event.amount", "gt", 5000000000),
    ("the customer's segment is elderly", "event.customer.segment", "eq", "ELDERLY"),
    ("the merchant's country is not equal to \"BD\"", "event.merchant.country", "neq", "BD"),
    ("the merchant's category is \"GROCERY\"", "event.merchant.category", "eq", "GROCERY"),
    ("the biller category is \"ELECTRICITY\"", "event.biller_category", "eq", "ELECTRICITY"),
    ("the transfer rail is RTGS", "event.rail", "eq", "RTGS"),
    ("the entry mode is ONLINE", "event.entry_mode", "eq", "ONLINE"),
    ("the payee's bank is \"Eastern Bank\"", "event.counterparty.bank", "eq", "Eastern Bank"),
    ("the customer's account age is 30 days or less", "event.customer.account_age_days", "lte", 30),
    ("the customer was last active 90 days ago or more", "event.customer.last_active_days", "gte", 90),
    ("the customer's average monthly outgoing amount is 0", "event.customer.avg_monthly_out", "eq", 0),
    ("the place where this event was made is \"Dhaka\"", "event.geo", "eq", "Dhaka"),
    ("the password reset method is \"CALL_CENTER\"", "event.method", "eq", "CALL_CENTER"),
    ("the method of the latest earlier password reset by this customer is \"CALL_CENTER\"", "f.last_reset_method", "eq", "CALL_CENTER"),
    ("the memo of the latest earlier transfer from the same account is \"Cash\"", "f.last_memo", "eq", "Cash"),
]


@pytest.mark.parametrize("sentence,fact,op,value", KEYWORD_CASES)
def test_keyword_wording(sentence, fact, op, value):
    got = leaf(sentence)
    assert got == {"fact": fact, "op": op, "value": value}, f"\n  sentence: {sentence}\n  got:      {got}"


OPERATOR_CASES = [
    ('the memo contains any of these, ignoring case: "Cash", "বিকাশ"', {"fact": "event.memo", "op": "contains_any", "value": ["Cash", "বিকাশ"]}),
    ("the memo is missing or null", {"fact": "event.memo", "op": "is_missing", "value": None}),
    ('the merchant\'s country is none of these: "BD"', {"fact": "event.merchant.country", "op": "not_in", "value": ["BD"]}),
    ('the merchant\'s country is one of these: "US", "GB"', {"fact": "event.merchant.country", "op": "in", "value": ["US", "GB"]}),
    ('the merchant\'s category is something other than "GROCERY"', {"fact": "event.merchant.category", "op": "neq", "value": "GROCERY"}),
    ('the memo is equal to the string "7000"', {"fact": "event.memo", "op": "eq", "value": "7000"}),
    ("the amount is equal to the number 7000", {"fact": "event.amount", "op": "eq", "value": 7000}),
    ("the amount is at least 100", {"fact": "event.amount", "op": "gte", "value": 100}),
    ("the amount is no more than 100", {"fact": "event.amount", "op": "lte", "value": 100}),
    ("the amount is less than -5", {"fact": "event.amount", "op": "lt", "value": -5}),
    ("the merchant's country is one of an empty list of values, which is never true", {"fact": "event.merchant.country", "op": "in", "value": []}),
]


@pytest.mark.parametrize("sentence,expected", OPERATOR_CASES)
def test_operator_wording(sentence, expected):
    got = leaf(sentence)
    assert got == expected, f"\n  sentence: {sentence}\n  got:      {got}"


A = {"fact": "event.amount", "op": "gte", "value": 5000}
B = {"fact": "event.rail", "op": "eq", "value": "RTGS"}
C = {"fact": "counterparty.is_new", "op": "eq", "value": True}
SA, SB, SC = "the amount is 5000 or more", "the transfer rail is RTGS", "it's a transfer to a payee they have never paid before"

GROUP_CASES = [
    (f"both {SA} and {SB}", {"all": [A, B]}),
    (f"either {SA} or {SB}", {"any": [A, B]}),
    (f"all of these: {SA}; {SB}; {SC}", {"all": [A, B, C]}),
    (f"any one of these: {SA}; {SB}; {SC}", {"any": [A, B, C]}),
    (f"three things: {SA}, {SB}, and {SC}", {"all": [A, B, C]}),
    (f"it is not the case that {SA}", {"not": A}),
    (f"it is not the case that both {SA} and {SB}", {"not": {"all": [A, B]}}),
    (f"it is not the case that either {SA} or {SB}", {"not": {"any": [A, B]}}),
    (f"{SA}, and {SB}", {"all": [A, B]}),
    (f"{SA}, or {SB}", {"any": [A, B]}),
    (f"either both {SA} and {SB}, or {SC}", {"any": [{"all": [A, B]}, C]}),
    (f"both {SA} and either {SB} or {SC}", {"all": [A, {"any": [B, C]}]}),
    (f"{SA}, and on top of that either {SB} or {SC}", {"all": [A, {"any": [B, C]}]}),
    ("all of an empty list of conditions are met, which is always true", {"all": []}),
]


@pytest.mark.parametrize("sentence,expected", GROUP_CASES)
def test_grouping_wording(sentence, expected):
    got = leaf(sentence)
    assert got == expected, f"\n  sentence: {sentence}\n  got:      {got}"


OUTCOME_CASES = [
    ("If the amount is 1 or more, approve it with no fraud reason, and keep checking the rest.", ("APPROVE", "NONE", False, False)),
    ("If the amount is 1 or more, hold it for the analysts as a social engineering scam, and keep checking the rest.", ("HOLD", "SOCIAL_ENGINEERING_SCAM", False, False)),
    ("If the amount is 1 or more, decline it as card testing, and don't check any further rules.", ("DECLINE", "CARD_TESTING", False, True)),
    ("If the amount is 1 or more, decline it as a dormant reactivation, freeze the account, and don't check any further rules.", ("DECLINE", "DORMANT_REACTIVATION", True, True)),
    ("Hold it as mule activity when the amount is 1 or more. Keep checking the rest.", ("HOLD", "MULE_ACTIVITY", False, False)),
    ("Decline it as an account takeover and freeze the account if the amount is 1 or more, and don't check any further rules.", ("DECLINE", "ACCOUNT_TAKEOVER", True, True)),
    ("Approve it with no fraud reason and don't check any further rules when the amount is 1 or more.", ("APPROVE", "NONE", False, True)),
]


@pytest.mark.parametrize("text,expected", OUTCOME_CASES)
def test_outcome_wording(text, expected):
    r = compile_rule_text("R", 1, text)
    assert (r.decision, r.reason, r.freeze, r.stop) == expected, text
    assert r.when == {"fact": "event.amount", "op": "gte", "value": 1}
