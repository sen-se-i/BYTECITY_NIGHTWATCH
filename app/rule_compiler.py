"""Natural-English rule compiler for Night Watch (§1.7 + §2 Keyword Table)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from .models import NightWatchError

_EVENT_TYPE_PHRASES: dict[str, str] = {
    "login": "LOGIN",
    "device change": "DEVICE_CHANGE",
    "sim swap": "SIM_SWAP",
    "password reset": "PASSWORD_RESET",
    "beneficiary add": "BENEFICIARY_ADD",
    "transfer": "TRANSFER",
    "mfs cash-out": "MFS_CASHOUT",
    "mfs cashout": "MFS_CASHOUT",
    "mfs cash out": "MFS_CASHOUT",
    "card payment": "CARD_TXN",
    "bill payment": "BILL_PAY",
    "salary credit": "SALARY_CREDIT",
    "incoming remittance": "REMITTANCE_IN",
    "analyst verdict": "ANALYST_VERDICT",
}

_ENUM_PHRASES: dict[str, str] = {
    **_EVENT_TYPE_PHRASES,
    "npsb": "NPSB",
    "beftn": "BEFTN",
    "rtgs": "RTGS",
    "internal": "INTERNAL",
    "student": "STUDENT",
    "students": "STUDENT",
    "salaried": "SALARIED",
    "business": "BUSINESS",
    "elderly": "ELDERLY",
    "expat family": "EXPAT_FAMILY",
    "expat_family": "EXPAT_FAMILY",
    "general": "GENERAL",
    "online": "ONLINE",
    "pos": "POS",
    "point of sale": "POS",
    "fraud": "FRAUD",
    "legit": "LEGIT",
    "18-25": "18-25",
    "18 to 25": "18-25",
    "26-35": "26-35",
    "26 to 35": "26-35",
    "36-45": "36-45",
    "36 to 45": "36-45",
    "46-59": "46-59",
    "46 to 59": "46-59",
    "60+": "60+",
    "60 or more": "60+",
    "60 and above": "60+",
    "aged 60 or more": "60+",
}

_NUMBER_WORDS: dict[str, int] = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
}


@dataclass
class CompiledRule:
    id: str
    priority: int
    when: dict[str, Any]
    decision: str
    reason: str
    freeze: bool
    stop: bool


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule]


def _extract_quotes(text: str) -> tuple[str, list[str]]:
    """Replace double-quoted strings with __STR_i__ placeholders preserving exact content."""
    quotes: list[str] = []
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] in ('"', "\u201c"):
            open_q = text[i]
            j = i + 1
            buf: list[str] = []
            while j < n:
                if text[j] == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                elif text[j] == '"' or (open_q == "\u201c" and text[j] == "\u201d"):
                    break
                else:
                    buf.append(text[j])
                    j += 1
            if j >= n:
                raise NightWatchError(422, "COMPILATION_FAILED")
            idx = len(quotes)
            quotes.append("".join(buf))
            out.append(f" __STR_{idx}__ ")
            i = j + 1
        else:
            out.append(text[i])
            i += 1
    normalized = "".join(out)
    normalized = normalized.replace("\u2019", "'").replace("\u2018", "'")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    return normalized, quotes


def _parse_outcome_clause(outcome_raw: str) -> tuple[str, str, bool]:
    lower = outcome_raw.lower()
    if re.search(r"\bdecline\b", lower):
        decision = "DECLINE"
    elif re.search(r"\bhold\b", lower):
        decision = "HOLD"
    elif re.search(r"\bapprove\b", lower):
        decision = "APPROVE"
    else:
        raise NightWatchError(422, "COMPILATION_FAILED")

    if "account takeover" in lower:
        reason = "ACCOUNT_TAKEOVER"
    elif "mule activity" in lower:
        reason = "MULE_ACTIVITY"
    elif "social engineering scam" in lower:
        reason = "SOCIAL_ENGINEERING_SCAM"
    elif "card testing" in lower:
        reason = "CARD_TESTING"
    elif "dormant reactivation" in lower:
        reason = "DORMANT_REACTIVATION"
    elif "no fraud reason" in lower:
        reason = "NONE"
    else:
        raise NightWatchError(422, "COMPILATION_FAILED")

    freeze = decision == "DECLINE" and bool(re.search(r"\bfreeze\b", lower))
    return decision, reason, freeze


def _extract_stop_flag(full_norm: str) -> tuple[str, bool]:
    """Locate and strip the mandatory stop/continue phrase."""
    lead = (
        r"(?:(?:once|if|when|even if|after)\s+(?:that|it|this)\s+matches,?\s*"
        r"|after matching,?\s*|after that,?\s*)?(?:and\s+|then\s+)?"
    )
    stop_patterns = [
        lead + r"don'?t check any (?:further|more) rules\.?",
        lead + r"do not check any (?:further|more) rules\.?",
        lead + r"stop checking(?: any (?:further|more) rules)?\.?",
    ]
    cont_patterns = [
        lead + r"keep checking(?: the)? (?:rest|remaining rules)(?: of the rules)?\.?",
        lead + r"keep checking any (?:further|more) rules\.?",
        lead + r"keep checking further rules\.?",
        lead + r"continue checking(?: the rest| remaining rules)?\.?",
    ]

    for pat in stop_patterns:
        m = re.search(pat, full_norm, flags=re.IGNORECASE)
        if m:
            cleaned = (full_norm[: m.start()] + " " + full_norm[m.end() :]).strip()
            return cleaned, True

    for pat in cont_patterns:
        m = re.search(pat, full_norm, flags=re.IGNORECASE)
        if m:
            cleaned = (full_norm[: m.start()] + " " + full_norm[m.end() :]).strip()
            return cleaned, False

    raise NightWatchError(422, "COMPILATION_FAILED")


def _split_condition_and_outcome(text_no_stop: str) -> tuple[str, str]:
    """Split normalized rule text into condition text and outcome text."""
    s = text_no_stop.strip().rstrip(". ,;")
    lower = s.lower()

    # Case 1: Condition first ("If/When/Whenever ..., [then] <approve|hold|decline> ...")
    if lower.startswith("if ") or lower.startswith("when ") or lower.startswith("whenever "):
        if lower.startswith("if "):
            start_idx = 3
        elif lower.startswith("when "):
            start_idx = 5
        else:
            start_idx = 9
        # Try explicit ", then " or " then " before an outcome verb (or freeze-first outcome)
        m_then = re.search(
            r",?\s*\bthen\s+(?=(?:approve|hold|decline|freeze\s+the\s+account\s+and\s+(?:approve|hold|decline))\b)",
            s[start_idx:],
            flags=re.IGNORECASE,
        )
        if m_then:
            cond = s[start_idx : start_idx + m_then.start()].strip(" ,.;:")
            out = s[start_idx + m_then.end() :].strip(" ,.;:")
            return cond, out

        # Try boundary before ", approve/hold/decline" or ". approve/hold/decline" or ": approve/hold/decline"
        m_verb = re.search(
            r"(?:,\s*|\.\s*|:\s*)(?=(?:(?:approve|hold|decline)\s+(?:it|the\b)|freeze\s+the\s+account\s+and\s+(?:approve|hold|decline)\b))",
            s[start_idx:],
            flags=re.IGNORECASE,
        )
        if m_verb:
            cond = s[start_idx : start_idx + m_verb.start()].strip(" ,.;:")
            out = s[start_idx + m_verb.end() :].strip(" ,.;:")
            return cond, out

    # Case 2: Outcome first ("Decline it as ... when/whenever/if ...")
    m_first_out = re.match(
        r"^(?:approve|hold|decline|freeze\s+the\s+account\s+and\s+decline)\b",
        lower,
    )
    if m_first_out:
        m_sep = re.search(r"(?:,\s*|\s+)(?:whenever|when|if)\s+", s, flags=re.IGNORECASE)
        if m_sep:
            out = s[: m_sep.start()].strip(" ,.;:")
            cond = s[m_sep.end() :].strip(" ,.;:")
            return cond, out

    raise NightWatchError(422, "COMPILATION_FAILED")


def _mask_parens(s: str) -> tuple[str, dict[str, str]]:
    """Mask balanced parentheses so internal 'or'/'and' in explanations don't break splits."""
    groups: dict[str, str] = {}
    out: list[str] = []
    depth = 0
    start = -1
    for i, ch in enumerate(s):
        if ch == "(":
            if depth == 0:
                start = i
            depth += 1
        elif ch == ")" and depth > 0:
            depth -= 1
            if depth == 0:
                key = f"__PAREN_{len(groups)}__"
                groups[key] = s[start : i + 1]
                out.append(key)
        elif depth == 0:
            out.append(ch)
    if depth != 0:
        out.append(s[start:])
    return "".join(out), groups


def _unmask_parens(s: str, groups: dict[str, str]) -> str:
    for k, v in groups.items():
        s = s.replace(k, v)
    return s


_LIST_OP_PREFIX = re.compile(
    r"\b(?:is one of these|is none of these|is one of|is none of|is not one of|contains any of these[^:]*:|contains any of|contain any of)\b",
    flags=re.IGNORECASE,
)

_OR_NON_CONJ_FOLLOW = re.compile(
    r"^(?:more|less|fewer|lower|smaller|higher|greater|older|null|missing|above|equal)\b",
    flags=re.IGNORECASE,
)

_AND_NON_CONJ_FOLLOW = re.compile(r"^(?:above)\b", flags=re.IGNORECASE)

_NEW_CLAUSE_LOOKAHEAD = re.compile(
    r"^(?:on top of|also|it is not|it's not|both\b|either\b|all of\b|any (?:one )?of\b|at least one of\b|"
    r"whether\b|what\b|customer(?:'s|s)?\b|the\b|it(?:'s| is)\b|this\b|their\b|"
    r"an?\s+(?:transfer|login|mfs|card|bill|sim|device|password|beneficiary|outgoing|elderly|student|salaried|business)\b|"
    r"counterparty\.|event\.|account\.|txn\.|f\.|"
    r"(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:things|conditions|facts|criteria|checks)\b)",
    flags=re.IGNORECASE,
)


def _inside_open_list_clause(prefix_lower: str, trailing_lower: str) -> bool:
    """Return True if separator sits between inline list items rather than starting a new clause."""
    matches = list(_LIST_OP_PREFIX.finditer(prefix_lower))
    if not matches:
        return False
    after_last_list = prefix_lower[matches[-1].end() :]
    if re.search(
        r"\b(?:equals|is equal to|is missing|is null|or more|or less|at least|no more than|at most|more than|less than|contains any|is one of|is none of)\b",
        after_last_list,
    ):
        return False
    t_strip = trailing_lower.lstrip()
    if re.match(r"^(?:the string|the number|the boolean)\b", t_strip):
        return True
    return not bool(_NEW_CLAUSE_LOOKAHEAD.match(t_strip))


def _split_top_level(s: str, mode: str) -> list[str]:
    """Split condition text at top level avoiding splits inside list clauses or nested pairs."""
    masked, groups = _mask_parens(s)
    lower = masked.lower()

    if mode in ("AND", "COMMA_AND"):
        pat = (
            r"\s*,?\s*\band on top of both of those\b\s*|\s*;\s*|\s*,\s*(?:and\s+|also\s+)?|\s+\band\b\s+"
            if mode == "COMMA_AND"
            else r"\s*,?\s*\band on top of both of those\b\s*|\s*,\s*(?:and|also)\s+|\s+\band\b\s+"
        )
    else:
        pat = (
            r"\s*;\s*|\s*,\s*or\s+|\s+\bor\b\s+|\s*,\s*"
            if mode == "COMMA_OR"
            else r"\s*;\s*|\s*,\s*or\s+|\s+\bor\b\s+"
        )

    matches = list(re.finditer(pat, lower, flags=re.IGNORECASE))
    if not matches:
        return [s]

    word_re = re.compile(r"\bboth\b|\beither\b|\band\b|\bor\b", flags=re.IGNORECASE)
    events: list[tuple[int, str]] = []
    for wm in word_re.finditer(lower):
        w = wm.group(0).lower()
        tail = lower[wm.end() :].lstrip()
        head = lower[: wm.start()]
        if w == "or" and (_OR_NON_CONJ_FOLLOW.match(tail) or "both of" in head[-15:]):
            continue
        if w == "and" and (_AND_NON_CONJ_FOLLOW.match(tail) or tail.startswith("on top of both of those")):
            continue
        if w == "both" and "on top of" in head[-15:]:
            continue
        if w == "both" and mode == "AND" and "case that" not in head[-15:]:
            continue
        if w == "either" and mode == "OR" and "case that" not in head[-15:]:
            continue
        events.append((wm.start(), w))

    nested_colon_spans: list[tuple[int, int]] = []
    if mode in ("COMMA_AND", "COMMA_OR"):
        colon_re = re.compile(
            r"\b(?:all of these|all of the following|any (?:one )?of these|any of the following|at least one of these|one of these|"
            r"(?:all\s+)?(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:things|conditions|facts|criteria|checks)(?:\s+(?:come together|hold|are true|are met))?)\s*:",
            flags=re.IGNORECASE,
        )
        for cm in colon_re.finditer(lower):
            if cm.start() == 0 or re.search(r"\b(?:is|are|contains?)\s+$", lower[: cm.start()]):
                continue
            semi_pos = lower.find(";", cm.end())
            nested_colon_spans.append((cm.end(), semi_pos if semi_pos != -1 else len(lower)))

    split_spans: list[tuple[int, int]] = []
    for m in matches:
        sep_raw = m.group(0)
        sep_text = sep_raw.strip(" ,;").lower()
        tail = lower[m.end() :].lstrip()
        prefix = lower[: m.start()]

        if re.match(r"^which\s+is\s+(?:never|always)\s+true\b", tail):
            continue
        if sep_text in ("or", ", or") and _OR_NON_CONJ_FOLLOW.match(tail):
            continue
        if sep_text in ("or", "and", "") and _NOUN_TAIL.search(prefix.rstrip()) and _NOUN_HEAD.match(tail):
            continue
        if sep_text == "and" and _AND_NON_CONJ_FOLLOW.match(tail):
            continue
        if _inside_open_list_clause(prefix, tail):
            continue
        if ";" not in sep_raw and any(ns <= m.start() < ne for ns, ne in nested_colon_spans):
            continue

        both_open = 0
        either_open = 0
        for pos, tok in events:
            if pos >= m.start():
                break
            if tok == "both":
                both_open += 1
            elif tok == "either":
                either_open += 1
            elif tok == "and" and both_open > 0:
                both_open -= 1
            elif tok == "or" and either_open > 0:
                either_open -= 1

        if mode in ("AND", "COMMA_AND"):
            if either_open > 0 or both_open > 0:
                continue
        else:
            if both_open > 0 or either_open > 0:
                continue

        split_spans.append((m.start(), m.end()))

    if not split_spans:
        return [s]

    parts: list[str] = []
    prev = 0
    for st, en in split_spans:
        chunk = masked[prev:st].strip(" ,;")
        if chunk:
            parts.append(_unmask_parens(chunk, groups))
        prev = en
    tail_chunk = masked[prev:].strip(" ,;")
    if tail_chunk:
        parts.append(_unmask_parens(tail_chunk, groups))
    return parts


def _parse_value_token(tok: str, quotes: list[str], expect_text: bool = False) -> Any:
    t = tok.strip(" ,.;")
    low = t.lower()

    # Check typed prefixes first (§1.7 Types)
    m_num = re.match(r"^the number\s+(-?\d+)$", low)
    if m_num:
        return int(m_num.group(1))

    m_str = re.match(r"^the string\s+(__STR_\d+__)$", t, flags=re.IGNORECASE)
    if m_str:
        idx = int(m_str.group(1)[6:-2])
        return quotes[idx]

    m_bool = re.match(r"^the boolean\s+(true|false)$", low)
    if m_bool:
        return m_bool.group(1) == "true"

    m_q = re.match(r"^__STR_(\d+)__$", t)
    if m_q:
        return quotes[int(m_q.group(1))]

    if low == "true":
        return True
    if low == "false":
        return False
    if low == "null":
        return None

    m_int = re.match(
        r"^(-?\d+)(?:\s*(?:taka|bdt|minutes?|mins?|days?|times?|percent|%)(?:\s+ago)?)?$",
        low,
    )
    if m_int:
        return int(m_int.group(1))

    # Enum phrase lookup
    clean_enum = re.sub(r"^(?:the|an?)\s+", "", low).strip()
    if clean_enum in _ENUM_PHRASES:
        return _ENUM_PHRASES[clean_enum]
    # Check uppercase identifier like RTGS, GROCERY, ELECTRICITY
    if t.upper() in {
        "LOGIN", "DEVICE_CHANGE", "SIM_SWAP", "PASSWORD_RESET", "BENEFICIARY_ADD",
        "TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY", "SALARY_CREDIT",
        "REMITTANCE_IN", "ANALYST_VERDICT", "NPSB", "BEFTN", "RTGS", "INTERNAL",
        "STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL",
        "ONLINE", "POS", "FRAUD", "LEGIT", "18-25", "26-35", "36-45", "46-59", "60+",
    }:
        return t.upper()

    if expect_text:
        return t
    raise NightWatchError(422, "COMPILATION_FAILED")


def _parse_value_list(raw: str, quotes: list[str]) -> list[Any]:
    s = raw.strip(" ,.;:")
    if re.search(r"\bempty list of values\b", s.lower()):
        return []
    # Shield age-band phrases containing "or"/"and" before splitting list items
    s = re.sub(r"\b60 or more\b", "__AGE60_OR__", s, flags=re.IGNORECASE)
    s = re.sub(r"\b60 and above\b", "__AGE60_AND__", s, flags=re.IGNORECASE)
    # Split on ', or ', ', and ', ',', ' or ', ' and '
    raw_items = re.split(r"\s*,\s*(?:or|and)\s+|\s*,\s*|\s+(?:or|and)\s+", s)
    values: list[Any] = []
    for item in raw_items:
        item = item.replace("__AGE60_OR__", "60 or more").replace("__AGE60_AND__", "60 and above")
        item = item.strip(" ,.;:")
        if not item:
            continue
        values.append(_parse_value_token(item, quotes, expect_text=True))
    return values


_EVENT_NOUNS = (
    r"(?:transfers?|logins?|mfs cash-?outs?|mfs cash outs?|card payments?|bill payments?|"
    r"password resets?|device changes?|sim swaps?|salary credits?|incoming remittances?|beneficiary adds?)"
)
_NOUN_TAIL = re.compile(r"\b" + _EVENT_NOUNS + r"\s*$")
_NOUN_HEAD = re.compile(r"^" + _EVENT_NOUNS + r"\b")

_EXCLUDES_CURRENT = re.compile(
    r"\b(?:not counting|does not count|do not count|doesn't count|excluding|without|not including|not counted|isn't counted)\b"
)
_INCLUDES_CURRENT = re.compile(
    r"\b(?:including (?:this|the current|the present|it)|"
    r"(?:this|the current) (?:one|event|transfer|payment|cash-?out)(?: also)? (?:is )?(?:included|counts?|counted)|"
    r"(?:with )?(?:this|the current) (?:one|event|transfer|payment|cash-?out) included|"
    r"also counts?|counts? too|counting (?:this|the current)|"
    r"current (?:one|event|transfer|payment|cash-?out) (?:is )?included|"
    r"as well as (?:this|the current) (?:one|event|transfer|payment|cash-?out))\b"
)


def _includes_current(low: str) -> bool:
    if _EXCLUDES_CURRENT.search(low):
        return False
    return bool(_INCLUDES_CURRENT.search(low))


def _map_phrase_to_keyword(
    subj_raw: str, full_low: str = "", raw_ctx: str = ""
) -> tuple[str, bool | None]:
    """Map an English fact/feature subject phrase to exact §2 keyword.

    Returns (keyword, optional_implied_bool_value).
    """
    # Strip parenthetical notes like "(transfers, MFS cash-outs, card payments or bill payments)"
    s_no_paren = re.sub(r"\([^)]*\)", " ", subj_raw)
    low = re.sub(r"\s+", " ", s_no_paren).strip().lower()
    raw_low = re.sub(r"\s+", " ", subj_raw).strip().lower()
    ctx = full_low or low
    inc_ctx = raw_ctx or full_low or raw_low
    paren_low = raw_ctx or raw_low

    # 1. Explicit code-name safety check (just in case a phrase already holds keyword)
    m_code = re.search(r"\b(f\.[a-z0-9_]+|event\.[a-z0-9_.]+|account\.balance|txn\.[a-z0-9_]+|counterparty\.[a-z0-9_]+)\b", low)
    if m_code:
        return m_code.group(1), None

    # 2. Built-in facts (check specific before generic!)
    if ("available balance" in low or "account balance" in low or "still spend" in low or "left to spend" in low or low.endswith("balance")):
        return "account.balance", None

    if ("dhaka" in low and "hour" in low) or "hour of the day" in low or "transaction hour" in low or low == "the hour" or "clock in dhaka" in low:
        return "txn.hour", None

    if ("home geo" in low or "home city" in low or "home district" in low or "usual city" in low or "usual district" in low or "home location" in low) and ("same" in low or "match" in low or "whether" in low or "made from" in low or "in the customer" in low or "at the customer" in low):
        if "not " in low or "outside" in low or "away from" in low or "different" in low:
            return "txn.geo_is_home", False
        return "txn.geo_is_home", True
    if "geo_is_home" in low:
        return "txn.geo_is_home", None

    if ("percentage" in low or "percent" in low or "% of" in low) and "monthly" in low:
        return "txn.amount_pct_of_monthly_avg", None

    if "confirmed" in low and ("fraud" in low or "fraudster" in low):
        if "not " in low:
            return "counterparty.confirmed_fraud", False
        return "counterparty.confirmed_fraud", True

    if ("never paid before" in low or "new payee" in low or "first time paying" in low or "never sent money to" in low or "payee is new" in low or "payee is not new" in low) and not re.search(r"\b(?:sum|total|number of|largest|how many|maximum)\b", low):
        if "not " in low:
            return "counterparty.is_new", False
        return "counterparty.is_new", True

    if ("first paid this payee" in low or "first_seen" in low or "days ago" in low and "payee" in low):
        if "date" in low and "days" not in low:
            return "event.counterparty.first_seen", None
        return "counterparty.first_seen_days", None

    if ("minutes" in ctx or "mins" in ctx) and ("beneficiary" in low or "saved this payee" in low or "added this payee" in low):
        return "counterparty.mins_since_beneficiary_add", None

    # 3. Features f.* (match exact window & type carefully!)
    win_match = re.search(r"\b(\d+)\s*(?:minutes?|mins?)\b", low)
    win = int(win_match.group(1)) if win_match else None

    out_kinds = sum(
        1
        for pat in (
            r"\btransfers?\b",
            r"\bmfs\b|\bcash-?outs?\b",
            r"\bcard payments?\b",
            r"\bbill payments?\b",
        )
        if re.search(pat, paren_low)
    )
    is_four_outgoing = ("outgoing" in paren_low) or (out_kinds >= 3)
    is_failed_login = (
        "failed" in low
        or "unsuccessful" in low
        or "did not work" in low
        or "didn't work" in low
        or "did not succeed" in low
        or "didn't succeed" in low
        or "success equals false" in low
        or "success is false" in low
    )

    # Minutes since features
    if (
        "minutes ago" in ctx
        or "mins ago" in ctx
        or "minutes since" in ctx
        or "minutes have passed" in ctx
        or "minutes had passed" in ctx
        or "mins since" in ctx
    ):
        if "sim swap" in low or "sim was swapped" in low or "sim card was replaced" in low:
            return "f.mins_since_sim_swap", None
        if "device change" in low or "changed device" in low or "moved the account from an old device" in low or "switched device" in low:
            return "f.mins_since_device_change", None
        if "password reset" in low or "reset password" in low or "password was reset" in low:
            return "f.mins_since_reset", None
        if is_failed_login and "log" in low:
            return "f.mins_since_fail", None
        if ("successful" in low or "succeeded" in low or "worked" in low) and "log" in low:
            return "f.mins_since_login", None
        if "log" in low:
            return "f.mins_since_login", None
        if is_four_outgoing or "out payment" in low or "last payment" in low:
            return "f.mins_since_out", None

    # Latest earlier value features
    if "latest" in low or "last" in low or "previous" in low or "most recent" in low or "prior" in low:
        if "memo" in low or "note" in low:
            if "mfs" in low or "cash-out" in low or "cashout" in low:
                return "f.last_out_memo", None
            if "transfer" in low:
                return "f.last_memo", None
            return "f.last_out_memo", None
        if "reset" in low and ("method" in low or "way" in low or "how" in low):
            return "f.last_reset_method", None
        if ("new device" in low or "device id" in low or "moved to" in low) and "change" in low:
            return "f.new_device", None

    # Failed logins
    if (is_failed_login and ("log in" in low or "login" in low)) or "failed_logins" in low or "failed_25m" in low:
        if "same device" in low or "this device" in low or "from the device" in low:
            if win in (None, 30):
                return "f.dev_fail_30m", None
        elif win == 25:
            return "f.failed_25m", None
        elif win in (20, 30, 45, 60):
            return f"f.failed_logins_{win}m", None

    # Device-keyed features
    if ("same device" in low or "this device" in low or "on that device" in low) and ("customers" in low or "people" in low or "different customer" in low):
        if win in (None, 60):
            return "f.dev_people_60m", None
    if ("same device" in low or "this device" in low) and ("10000" in low or "big" in low or "large" in low):
        if win in (None, 60):
            return "f.dev_big_60m", None
    if ("different devices" in low or "distinct devices" in low or "how many devices" in low or "number of devices" in low):
        if win in (None, 60):
            return "f.devices_60m", None

    # Payee / counterparty sender count features
    if ("payee" in low or "same payee" in low or "recipient" in low) and ("senders" in low or "payers" in low or "different account" in low or "distinct account" in low or "accounts" in low):
        if _includes_current(inc_ctx):
            if win == 15:
                return "f.senders_15m", None
            if win == 30:
                return "f.cp_senders_30m", None
            if win == 60:
                return "f.senders_to_cp_60m", None
        else:
            if win == 15:
                return "f.senders_15m", None
            if win == 30:
                return "f.cp_senders_30m", None
            if win == 60:
                return "f.payers_60m", None

    # Outgoing new payee sum 90m (check BEFORE general outgoing sum & individual transfer checks)
    if ("sum" in low or "total" in low) and ("new payee" in low or "never paid" in low or "first_seen" in low or "first seen" in low or "first-seen" in low):
        if win in (None, 90):
            return "f.out_new_sum_90m", None

    # Outgoing 4-type sum & count features (MUST run BEFORE individual card/MFS/bill checks!)
    is_sum_phrase = (
        "sum" in low
        or "total amount" in low
        or "total outgoing" in low
        or "spent" in low
        or ("total" in low and "number" not in low and "count" not in low and ("amount" in low or is_four_outgoing))
    )
    if is_sum_phrase and (is_four_outgoing or ("outgoing" in low and "amount" in low)):
        if _includes_current(inc_ctx):
            if win in (None, 30):
                return "f.out_sum_30m_inc", None
        elif win in (15, 30, 60, 90):
            return f"f.out_sum_{win}m", None

    is_non_count_agg = (
        "sum" in low
        or "total amount" in low
        or "largest" in low
        or "maximum" in low
        or "max" in low
        or "average" in low
        or "distinct" in low
        or "different" in low
    )
    if is_four_outgoing and not is_non_count_agg and win in (10, 15, 20, 25, 30, 60):
        if win == 60:
            return "f.out_cnt_60m", None
        return f"f.out_count_{win}m", None

    # Card features
    if "card payment" in low or "same card" in low or "this card" in low:
        if "largest" in low or "maximum" in low or "biggest" in low or "max" in low:
            if win == 120:
                return "f.card_max_120m", None
            if win == 30:
                return "f.card_max_30m", None
        elif "100" in low or "small" in low:
            if win in (None, 10):
                return "f.small_card_10m", None
        elif not is_non_count_agg:
            if win == 5:
                return "f.card_cnt_5m", None
            if win == 10:
                return "f.card_count_10m", None
            if win == 15:
                return "f.card_txn_15m", None
            if win == 30:
                return "f.card_30m", None

    # MFS cash-out features
    if "agent" in low and ("different" in low or "distinct" in low or "number of" in low or "how many" in low):
        if win in (None, 90):
            return "f.agents_90m", None
    if "mfs cash-out" in low or "mfs cashout" in low or "cash-out" in low or "cashout" in low:
        if "largest" in low or "maximum" in low or "max" in low:
            if win in (None, 45):
                return "f.cash_max_45m", None
        elif not is_non_count_agg:
            if win == 60 or (win is None and "customer" in low):
                return "f.cash_count_60m", None
            if win == 10 or (win is None and "account" in low):
                return "f.cashouts_10m", None

    # Bill pay feature
    if "bill payment" in low or "bill payments" in low:
        if not is_non_count_agg and (win == 20 or (win is None and ("number of" in low or "how many" in low or "earlier" in low))):
            return "f.bills_20m", None

    # Transfer max 60m
    if ("largest" in low or "maximum" in low or "max" in low) and "transfer" in low:
        if win in (None, 60):
            return "f.tr_max_60m", None

    # Customer amount sum 60m (transfers or logins)
    if ("sum" in low or "total amount" in low) and "customer" in low and ("login" in low or win == 60):
        if "outgoing" not in low and win in (None, 60):
            return "f.cust_amt_60m", None

    # Strict guard (§1.6 item 5): any windowed, aggregated, or undefined-metric phrase MUST NOT fall through to event.*
    if win is not None or re.search(
        r"\b(?:minutes?\s+(?:since|ago|before)|mins?\s+(?:since|ago|before)|"
        r"number of|how many|count of|sum of|total amount|largest|maximum|distinct|"
        r"different\s+(?:devices|agents|customers|accounts|senders|payers)|"
        r"risk score|credit score|score|ratio|velocity|success rate|failure rate|"
        r"earlier\s+(?:transfers?|logins?|card|bill|mfs|cash-?out|outgoing|payments?))\b",
        raw_low,
    ):
        slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_") or "unknown"
        return f"__unknown__.{slug}", None

    # 4. Event fields (event.*)
    if "event type" in low or "kind of event" in low or low in {"it", "this event", "the event", "the transaction"}:
        return "event.type", None
    if "amount" in low and "monthly" not in low:
        return "event.amount", None

    # Customer fields (check even if "customer" is phrased as "their ...")
    if "home geo" in low or "usual city" in low or "home city" in low or "usual district" in low or "home district" in low:
        return "event.customer.home_geo", None
    if "account age" in low or "account was opened" in low or "days since the customer's account" in low or "days since the account was opened" in low:
        return "event.customer.account_age_days", None
    if "last active" in low or "last activity" in low:
        return "event.customer.last_active_days", None
    if "average monthly" in low or "avg monthly" in low or "monthly outgoing" in low:
        return "event.customer.avg_monthly_out", None
    if "segment" in low:
        return "event.customer.segment", None
    if "age band" in low or "age group" in low or "aged" in low:
        return "event.customer.age_band", None
    if "customer" in low:
        if "customer id" in low or "customer's id" in low or low == "the customer":
            return "event.customer.id", None

    if "counterparty" in low or "payee" in low or "recipient" in low:
        if "bank" in low:
            return "event.counterparty.bank", None
        if "name" in low:
            return "event.counterparty.name", None
        if "first_seen" in low or "first seen" in low or "date" in low:
            return "event.counterparty.first_seen", None
        if "account" in low or low.endswith("payee"):
            return "event.counterparty.account_id", None

    if "beneficiary" in low or "saved payee" in low:
        if "bank" in low:
            return "event.beneficiary.bank", None
        if "name" in low:
            return "event.beneficiary.name", None
        if "account" in low:
            return "event.beneficiary.account_id", None

    if "merchant" in low:
        if "category" in low or "sells" in low:
            return "event.merchant.category", None
        if "country" in low:
            return "event.merchant.country", None
        return "event.merchant.id", None

    if "biller" in low:
        return "event.biller_category", None
    if "entry mode" in low or "how the card was used" in low or "card was used" in low:
        return "event.entry_mode", None
    if "card id" in low or low.endswith("card"):
        return "event.card_id", None
    if "agent id" in low or "mfs agent" in low or low.endswith("agent"):
        return "event.agent_id", None
    if "rail" in low or "sent by" in low or "sent over" in low:
        return "event.rail", None
    if "memo" in low or "note" in low:
        return "event.memo", None
    if "old device" in low or "previous device" in low:
        return "event.old_device_id", None
    if "new device" in low:
        return "event.new_device_id", None
    if "device" in low:
        return "event.device_id", None
    if "source country" in low or "remittance came from" in low:
        return "event.source_country", None
    if "salary source" in low or "paid the salary" in low or low == "the source":
        return "event.source", None
    if "reset method" in low or "how the password was reset" in low or low == "the method":
        return "event.method", None
    if "login worked" in low or "login succeeded" in low or "success" in low:
        return "event.success", None
    if "geo" in low or "location" in low or "city" in low or "district" in low or "where this event" in low:
        return "event.geo", None
    if "account id" in low or low == "the account" or "customer's own account" in low:
        return "event.account_id", None
    if "ref_seq" in low or "referenced seq" in low:
        return "event.ref_seq", None
    if "verdict" in low:
        return "event.verdict", None

    # Unrecognized keyword (§1.6 item 5: treated as missing fact, do NOT fail compilation!)
    slug = re.sub(r"[^a-z0-9]+", "_", low).strip("_") or "unknown"
    return f"__unknown__.{slug}", None


def _parse_leaf(clause: str, quotes: list[str]) -> dict[str, Any]:
    s = clause.strip(" ,.;:")
    if not s:
        raise NightWatchError(422, "COMPILATION_FAILED")

    s_no_paren = re.sub(r"\([^)]*\)", " ", s)
    low = re.sub(r"\s+", " ", s_no_paren).strip().lower()

    has_explicit_op = bool(
        re.search(
            r"\b(?:equals|is equal to|is not equal to|does not equal|is something other than|something other than|is other than|is one of|is none of|is not one of|is missing|is null|contains any|or more|or less|or fewer|or lower|or smaller|or higher|or greater|or older|at least|at most|no more than|more than|less than|fewer than|greater than)\b",
            low,
        )
    )

    # Special shorthand boolean facts without explicit comparison operator
    if re.search(r"\b(?:payee|counterparty)\s+is\s+not\s+new\b", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": False}
    if re.search(r"\b(?:payee|counterparty)\s+is\s+new\b", low):
        return {"fact": "counterparty.is_new", "op": "eq", "value": True}

    if not has_explicit_op:
        if re.search(r"\bpaid before\b", low) and not re.search(r"\bnever\b", low):
            return {"fact": "counterparty.is_new", "op": "eq", "value": False}
        if re.search(r"\b(?:never paid before|never sent money to before|payee is new)\b", low):
            neg = "not " in low.split("payee")[0] if "payee" in low else False
            return {"fact": "counterparty.is_new", "op": "eq", "value": not neg}

        if re.search(r"\bconfirmed(?:\s+this\s+payee)?\s+as\s+(?:a\s+)?fraud", low) or "confirmed fraud" in low:
            neg = "not " in low
            return {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": not neg}

        if re.search(r"\bnot from (?:the )?(?:customer's )?(?:home|usual)\b", low):
            return {"fact": "txn.geo_is_home", "op": "eq", "value": False}
        if re.search(r"\b(?:from|at) (?:the )?(?:customer's )?(?:home|usual) (?:geo|city|district|location)\b", low):
            return {"fact": "txn.geo_is_home", "op": "eq", "value": True}

    # Natural English phrasing for event.type ("it's a transfer", "this event is a card payment")
    m_ev_short = re.match(
        r"^(?:it(?:'s| is) (?:a|an) |this (?:event )?is (?:a|an) |the event is (?:a|an) )(.+)$",
        low,
    )
    if m_ev_short:
        cand = m_ev_short.group(1).strip()
        if cand in _EVENT_TYPE_PHRASES:
            return {"fact": "event.type", "op": "eq", "value": _EVENT_TYPE_PHRASES[cand]}

    # Natural English phrasing for enum shortcuts without "is" or age_band "aged ..."
    m_rail = re.match(
        r"^(?:it(?:'s| is) (?:a transfer )?|this (?:event |transfer )?is (?:a transfer )?|the transfer is )?(?:sent (?:by|over|via)|on) (npsb|beftn|rtgs|internal)$",
        low,
    )
    if m_rail:
        return {"fact": "event.rail", "op": "eq", "value": m_rail.group(1).upper()}
    m_age = re.match(
        r"^(?:the customer(?: is|'s age band is|'s age group is)?\s+)?aged\s+(18-25|18 to 25|26-35|26 to 35|36-45|36 to 45|46-59|46 to 59|60\+|60 or more|60 and above)$",
        low,
    )
    if m_age:
        return {"fact": "event.customer.age_band", "op": "eq", "value": _ENUM_PHRASES[m_age.group(1)]}
    m_seg = re.match(
        r"^(?:the customer is |customer is |they are |an? )?(not )?(?:an? )?(student|students|salaried|business|elderly|expat family|general)(?: customer| customers)?$",
        low,
    )
    if m_seg:
        return {
            "fact": "event.customer.segment",
            "op": "neq" if m_seg.group(1) else "eq",
            "value": _ENUM_PHRASES[m_seg.group(2)],
        }
    if re.match(r"^(?:the )?(?:card payment |card )?(?:entry mode |was )?(?:used |made )?(online|at pos|pos|at a point of sale)$", low):
        val = "ONLINE" if "online" in low else "POS"
        return {"fact": "event.entry_mode", "op": "eq", "value": val}

    # Explicit operator pattern matching (ordered most-specific -> least-specific!)
    # 1. is_missing
    m = re.match(r"^(.+?)\s+(?:is missing or null|is null or missing|is missing|is null|are missing or null)$", s_no_paren, flags=re.IGNORECASE)
    if m:
        kw, _ = _map_phrase_to_keyword(m.group(1), raw_ctx=s.lower())
        return {"fact": kw, "op": "is_missing", "value": None}

    # 2. contains_any
    m = re.match(
        r"^(.+?)\s+(?:contains any of these(?:,?\s*ignoring case)?|contains any of|contain any of)\s*:?\s*(.+)$",
        s_no_paren,
        flags=re.IGNORECASE,
    )
    if m:
        kw, _ = _map_phrase_to_keyword(m.group(1), raw_ctx=s.lower())
        vals = _parse_value_list(m.group(2), quotes)
        return {"fact": kw, "op": "contains_any", "value": [str(v) for v in vals]}

    # 3. not_in
    m = re.match(
        r"^(.+?)\s+(?:is none of these|are none of these|is none of|is not one of)\s*:?\s*(.+)$",
        s_no_paren,
        flags=re.IGNORECASE,
    )
    if m:
        kw, _ = _map_phrase_to_keyword(m.group(1), raw_ctx=s.lower())
        vals = _parse_value_list(m.group(2), quotes)
        return {"fact": kw, "op": "not_in", "value": vals}

    # 4. in
    m = re.match(
        r"^(.+?)\s+(?:is one of these|is one of|is in|matches)\s*:?\s*(.+)$",
        s_no_paren,
        flags=re.IGNORECASE,
    )
    if m:
        kw, _ = _map_phrase_to_keyword(m.group(1), raw_ctx=s.lower())
        vals = _parse_value_list(m.group(2), quotes)
        return {"fact": kw, "op": "in", "value": vals}

    # 5. Embedded numeric boundary inside phrasing ("... was swapped 60 minutes ago or less",
    # "... has failed to log in 2 or more times in the 45 minutes before this event",
    # "... has already sent 1 or more outgoing payments ... in the 10 minutes before this one")
    num_boundary_patterns: list[tuple[str, str]] = [
        (r"(?:the number\s+)?(-?\d+)\s*(?:taka|bdt|minutes?|mins?|days?|times?|percent|%)?(?:\s+ago)?\s+(?:or more|or higher|or greater|or older)", "gte"),
        (r"at least\s+(?:the number\s+)?(-?\d+)\s*(?:taka|bdt|minutes?|mins?|days?|times?|percent|%)?(?:\s+ago)?", "gte"),
        (r"(?:is\s+)?(?:>=|greater than or equal to)\s+(?:the number\s+)?(-?\d+)\s*(?:taka|bdt|minutes?|mins?|days?|times?|percent|%)?", "gte"),
        (r"(?:the number\s+)?(-?\d+)\s*(?:taka|bdt|minutes?|mins?|days?|times?|percent|%)?(?:\s+ago)?\s+(?:or less|or fewer|or lower|or smaller)", "lte"),
        (r"(?:no more than|at most|<=|less than or equal to)\s+(?:the number\s+)?(-?\d+)\s*(?:taka|bdt|minutes?|mins?|days?|times?|percent|%)?(?:\s+ago)?", "lte"),
        (r"(?:more than|greater than|exceeds|exceed|higher than|older than|>)\s+(?:the number\s+)?(-?\d+)\s*(?:taka|bdt|minutes?|mins?|days?|times?|percent|%)?(?:\s+ago)?", "gt"),
        (r"(?:less than|fewer than|smaller than|<)\s+(?:the number\s+)?(-?\d+)\s*(?:taka|bdt|minutes?|mins?|days?|times?|percent|%)?(?:\s+ago)?", "lt"),
    ]
    intrinsic_patterns = [
        r"(?:with(?:\s+(?:an?|the))?(?:\s+event\.)?\s+amount(?:\s+(?:of|is))?|whose(?:\s+event\.)?\s+amount\s+(?:is|was))\s+(?:at\s+least\s+10000(?:\s*(?:taka|bdt))?|10000(?:\s*(?:taka|bdt))?\s+or\s+more)",
        r"(?:with(?:\s+(?:an?|the))?(?:\s+event\.)?\s+amount(?:\s+(?:of|is))?|whose(?:\s+event\.)?\s+amount\s+(?:is|was))\s+(?:at\s+most\s+100(?:\s*(?:taka|bdt))?|no\s+more\s+than\s+100(?:\s*(?:taka|bdt))?|100(?:\s*(?:taka|bdt))?\s+or\s+less)",
    ]
    intr_masks: dict[str, str] = {}
    s_masked = s_no_paren
    for ipat in intrinsic_patterns:
        def _repl_intr(im: re.Match[str]) -> str:
            key = f"__INTR_{len(intr_masks)}__"
            intr_masks[key] = im.group(0)
            return key
        s_masked = re.sub(ipat, _repl_intr, s_masked, flags=re.IGNORECASE)

    best = None
    for pat, op in num_boundary_patterns:
        for cand in re.finditer(pat, s_masked, flags=re.IGNORECASE):
            key = (cand.end(), -cand.start())
            if best is None or key > best[0]:
                best = (key, op, cand)
    used_src = s_masked
    if best is None and intr_masks:
        used_src = s_no_paren
        for pat, op in num_boundary_patterns:
            for cand in re.finditer(pat, s_no_paren, flags=re.IGNORECASE):
                key = (cand.end(), -cand.start())
                if best is None or key > best[0]:
                    best = (key, op, cand)
    if best is not None:
        op, mb = best[1], best[2]
        if mb:
            val = int(mb.group(1))
            subj_part = (used_src[: mb.start()] + " " + used_src[mb.end() :]).strip()
            for ik, iv in intr_masks.items():
                subj_part = subj_part.replace(ik, iv)
            # Clean leftover connecting verbs like "is" or "was" at end
            subj_part = re.sub(r"\b(?:is|are|was|were)\s*$", "", subj_part, flags=re.IGNORECASE).strip()
            kw, _ = _map_phrase_to_keyword(subj_part, full_low=low, raw_ctx=s.lower())
            return {"fact": kw, "op": op, "value": val}

    # 6. neq
    m = re.match(
        r"^(.+?)\s+(?:is not equal to|does not equal|is something other than|something other than|is other than|isn't equal to)\s+(.+)$",
        s_no_paren,
        flags=re.IGNORECASE,
    )
    if m:
        kw, _ = _map_phrase_to_keyword(m.group(1), raw_ctx=s.lower())
        val = _parse_value_token(m.group(2), quotes, expect_text=True)
        return {"fact": kw, "op": "neq", "value": val}

    # 7. eq ("... is equal to ..." / "... equals ..." takes priority over bare "... is ...")
    m = re.match(
        r"^(.+?)\s+(?:is equal to|equals)\s+(.+)$",
        s_no_paren,
        flags=re.IGNORECASE,
    )
    if not m:
        m = re.match(
            r"^(.+)\s+(?:is|=)\s+(.+)$",
            s_no_paren,
            flags=re.IGNORECASE,
        )
    if m:
        kw, implied = _map_phrase_to_keyword(m.group(1), raw_ctx=s.lower())
        val = _parse_value_token(m.group(2), quotes, expect_text=True)
        if implied is False and isinstance(val, bool):
            val = not val
        return {"fact": kw, "op": "eq", "value": val}

    # Fallback: implied boolean fact like "the customer's SIM was swapped" or similar? No, valid rules always have comparison.
    raise NightWatchError(422, "COMPILATION_FAILED")


def _parse_condition(text: str, quotes: list[str]) -> dict[str, Any]:
    s = text.strip(" ,.;")
    s = re.sub(
        r"^(?:on top of (?:that|both of those|all of that)|also)\s*,?\s*",
        "",
        s,
        flags=re.IGNORECASE,
    ).strip(" ,.;")
    if not s:
        raise NightWatchError(422, "COMPILATION_FAILED")

    low = s.lower()

    # Top-level explicit "all of these:" / "any one of these:" / "N things ...:"
    m_all_colon = re.match(
        r"^(?:all of these|all of the following|all of these conditions)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_all_colon:
        items = _split_top_level(m_all_colon.group(1), "COMMA_AND")
        return {"all": [_parse_condition(it, quotes) for it in items]}

    m_any_colon = re.match(
        r"^(?:any one of these|any of these|any of the following|at least one of these|one of these)\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_any_colon:
        items = _split_top_level(m_any_colon.group(1), "COMMA_OR")
        return {"any": [_parse_condition(it, quotes) for it in items]}

    m_n_things = re.match(
        r"^(?:all\s+)?(two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:things|conditions|facts|criteria|checks)(?:\s+(?:come together|hold|are true|are met))?\s*:\s*(.+)$",
        s,
        flags=re.IGNORECASE,
    )
    if m_n_things:
        items = _split_top_level(m_n_things.group(2), "COMMA_AND")
        return {"all": [_parse_condition(it, quotes) for it in items]}

    # Negation wrapping a whole compound group ("it is not the case that both ...") must run before AND/OR split
    m_not = re.match(r"^(?:it is not the case that|it's not the case that)\s+(.+)$", s, flags=re.IGNORECASE)
    if m_not:
        after_not = m_not.group(1).strip()
        if re.match(
            r"^(?:both\b|either\b|all of\b|any (?:one )?of\b|at least one of\b|(?:all\s+)?(?:two|three|four|five|six|seven|eight|nine|ten|\d+)\s+(?:things|conditions|facts|criteria|checks)\b)",
            after_not,
            flags=re.IGNORECASE,
        ):
            return {"not": _parse_condition(after_not, quotes)}

    # Top-level explicit conjunctions joining clauses
    and_parts = _split_top_level(s, "AND")
    if len(and_parts) > 1:
        first_low = and_parts[0].lower().lstrip()
        if first_low.startswith("both "):
            and_parts[0] = re.sub(r"^both\s+", "", and_parts[0], count=1, flags=re.IGNORECASE).strip()
        return {"all": [_parse_condition(p, quotes) for p in and_parts]}

    or_parts = _split_top_level(s, "OR")
    if len(or_parts) > 1:
        first_low = or_parts[0].lower().lstrip()
        if first_low.startswith("either "):
            or_parts[0] = re.sub(r"^either\s+", "", or_parts[0], count=1, flags=re.IGNORECASE).strip()
        return {"any": [_parse_condition(p, quotes) for p in or_parts]}

    # Negation prefix over a single leaf (§1.7 Not: "it is not the case that <leaf>")
    if m_not:
        return {"not": _parse_condition(m_not.group(1), quotes)}

    # Strip leftover "both ..." / "either ..."
    if low.startswith("both "):
        inner = re.sub(r"^both\s+", "", s, count=1, flags=re.IGNORECASE)
        sub_parts = _split_top_level(inner, "AND")
        if len(sub_parts) > 1:
            return {"all": [_parse_condition(p, quotes) for p in sub_parts]}
    if low.startswith("either "):
        inner = re.sub(r"^either\s+", "", s, count=1, flags=re.IGNORECASE)
        sub_parts = _split_top_level(inner, "OR")
        if len(sub_parts) > 1:
            return {"any": [_parse_condition(p, quotes) for p in sub_parts]}

    # Empty lists (§1.7 Lists)
    if "empty list of conditions" in low:
        if "never true" in low or "any of" in low or "any one of" in low:
            return {"any": []}
        return {"all": []}

    return _parse_leaf(s, quotes)


def compile_rule_text(rule_id: str, priority: int, text: str) -> CompiledRule:
    """Compile a single English rule string into a CompiledRule AST."""
    if not isinstance(text, str) or not text.strip():
        raise NightWatchError(422, "COMPILATION_FAILED")

    norm, quotes = _extract_quotes(text)
    no_stop, stop_flag = _extract_stop_flag(norm)
    cond_text, out_text = _split_condition_and_outcome(no_stop)
    decision, reason, freeze = _parse_outcome_clause(out_text)
    when_ast = _parse_condition(cond_text, quotes)

    return CompiledRule(
        id=rule_id,
        priority=priority,
        when=when_ast,
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop_flag,
    )


def compile_ruleset(rules_obj: dict[str, Any]) -> CompiledRuleset:
    """Compile an entire ruleset JSON object, raising 422 on any failure."""
    default_obj = rules_obj["default"]
    compiled_rules: list[CompiledRule] = []
    for item in rules_obj["rules"]:
        if not item["enabled"]:
            continue
        compiled = compile_rule_text(item["id"], item["priority"], item["text"])
        compiled_rules.append(compiled)

    # Sort enabled rules strictly by (priority ASC, id code-point ASC)
    compiled_rules.sort(key=lambda r: (r.priority, r.id))

    return CompiledRuleset(
        version=rules_obj["version"],
        default_decision=default_obj["decision"],
        default_reason=default_obj["reason"],
        rules=compiled_rules,
    )
