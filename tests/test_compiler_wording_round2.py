"""Round 2: different phrasing styles + traps that must become MISSING (unknown), never a wrong real keyword."""

from __future__ import annotations

import pytest

from app.rule_compiler import compile_rule_text

TAIL = ", then hold it for the analysts as mule activity, and keep checking the rest."


def leaf(text: str):
    return compile_rule_text("R", 1, f"If {text}{TAIL}").when


STYLE_CASES = [
    ("the customer has failed to log in 3 or more times in the 30 minutes before this event", {"fact": "f.failed_logins_30m", "op": "gte", "value": 3}),
    ("the customer's SIM was swapped 90 minutes ago or less", {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 90}),
    ("the customer's password was reset 15 minutes ago or less", {"fact": "f.mins_since_reset", "op": "lte", "value": 15}),
    ("it's a transfer to a payee this customer has never paid before", {"fact": "counterparty.is_new", "op": "eq", "value": True}),
    ("it's a transfer to a payee this customer has paid before", {"fact": "counterparty.is_new", "op": "eq", "value": False}),
    ("it's a transfer sent by RTGS", None),
    ("the customer is aged 60 or more", {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}),
    ("the card payment was made online", {"fact": "event.entry_mode", "op": "eq", "value": "ONLINE"}),
    ("the card payment was made at a point of sale", {"fact": "event.entry_mode", "op": "eq", "value": "POS"}),
    ("this account already made at least 2 outgoing payments (a transfer, MFS cash-out, card payment or bill payment) in the 20 minutes before this one", {"fact": "f.out_count_20m", "op": "gte", "value": 2}),
    ("the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one", {"fact": "f.out_count_10m", "op": "gte", "value": 1}),
    ("the payee has been confirmed as a fraudster by the analysts", {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True}),
    ("the payee has not been confirmed as a fraudster by the analysts", {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": False}),
    ("the money is being sent to the same payee account that the customer added as a beneficiary 5 minutes ago or less", None),
]


@pytest.mark.parametrize("sentence,expected", [c for c in STYLE_CASES if c[1] is not None])
def test_style(sentence, expected):
    got = leaf(sentence)
    assert got == expected, f"\n  sentence: {sentence}\n  got:      {got}"


# Things the keyword table does NOT define. Must compile (no 422) and read a MISSING fact,
# never silently turn into a real keyword.
TRAP_CASES = [
    "the customer's risk score is 80 or more",
    "the number of outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 40 minutes before this one is 3 or more",
    "the number of earlier failed logins of the same customer in the 40 minutes before this event is 2 or more",
    "the sum of earlier outgoing payments (transfers, MFS cash-outs, card payments or bill payments) from the same account in the 45 minutes before this event is 20000 or more",
    "the number of earlier card payments with the same card in the 7 minutes before this event is 4 or more",
    "the number of earlier bill payments from the same account in the 30 minutes before this event is 2 or more",
    "the number of earlier MFS cash-outs from the same account in the 20 minutes before this event is 3 or more",
]


@pytest.mark.parametrize("sentence", TRAP_CASES)
def test_undefined_things_are_missing_not_remapped(sentence):
    got = leaf(sentence)
    assert got["fact"].startswith("__unknown__."), f"\n  sentence: {sentence}\n  wrongly mapped to: {got}"
